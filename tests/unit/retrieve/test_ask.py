"""Phase 5 step 7: the task loop — ask (decompose → compose), ask_structured, second pass (plan 5.1, 5.7, 5.8)."""
import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content
from kb.ingest.raw import RawItem
from kb.retrieve import answers, ask
from kb.retrieve import retrieve as rmod
from kb.services import context
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import cs, ent, link

PLAN = {"question": "Where does Dev work?", "mentions": [{"text": "Dev", "type": "person", "role": "subject"}],
        "ask": {"what": "employer", "relation": "works_at", "attribute": None, "target_type": None},
        "constraints": {"time": None, "message_time": None, "as_of": None, "status": "current", "sources": [],
                        "domain": None, "context": None}, "answer_shape": "value", "expansions": ["job"]}


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    dev, rail = ent("person", "Dev Patel", aliases=["Dev"]), ent("organization", "Rail Co")
    commit(cs(entities_upsert=[dev, rail], links_upsert=[link(dev, "works_at", rail, valid_from="2026-07")]),
           embedder=emb)
    r = ingest(user, [RawItem(text="Dev Patel says the Rail Co commute is long; he cycles there.")])
    cp = ContentPaths.for_user(user)
    s = src_mod.load(cp, r.items[0].source_id).model_copy(update={"tier": "archive"})
    commit_content(ContentCommitSet(user_id=user, reason="t", by="job", sources_put=[s]), embedder=emb)
    return dev, rail


def compose_answer(t, **over):
    fact = t.input["material"]["facts"][0]["id"]
    return {"answer": "Rail Co, since July 2026.", "cited": [fact], "confidence": 0.9, "needs_clarification": None,
            **over}


def test_ask_runs_decompose_then_compose(user, world):
    out = ask.ask(user, "Where does Dev work?")
    [d] = out.tasks
    assert d.kind == "decompose" and d.status == "claimed" and "works_at" in d.input["vocabulary"]["link_types"]
    assert d.input["examples"] and set(d.input["today"]) == {"date", "weekday"} and "Do not answer" in d.instructions
    r = task_svc.submit_task(user, d.id, PLAN)
    [c] = r.follow_up_tasks
    assert c.kind == "compose" and c.input["material"]["facts"] and "status: current" in c.input["reading"]
    done = task_svc.submit_task(user, c.id, compose_answer(c), model="test")
    a = answers.get_answer(user, done.refs["answer_id"])
    assert a.path == "ask" and a.text.startswith("Rail Co") and a.model == "test"


def test_compose_citations_are_checked(user, world):
    [c] = ask.ask_structured(user, PLAN).tasks
    assert c.kind == "compose"
    with pytest.raises(KbError, match="not in the material"):
        task_svc.submit_task(user, c.id, compose_answer(c, cited=["invented"]))
    assert task_svc.submit_task(user, c.id, compose_answer(c)).refs["answer_id"]


def test_one_second_pass_when_unsure(user, world):
    [c] = ask.ask_structured(user, PLAN).tasks
    r = task_svc.submit_task(user, c.id, compose_answer(c, confidence=0.3))
    [c2] = r.follow_up_tasks
    assert c2.kind == "compose" and c2.parent_ref["second_pass"] and c2.input["material"]["wide"]
    assert "answer_id" not in r.refs
    done = task_svc.submit_task(user, c2.id, compose_answer(c2, confidence=0.3))   # no third pass
    assert done.refs["answer_id"] and done.follow_up_tasks == []


def test_compose_learns_from_cited_passages(user, world):
    [c] = ask.ask_structured(user, {**PLAN, "question": "How does Dev get to work?",
                                    "ask": {"what": "commute"}, "constraints": {}}).tasks
    p = c.input["material"]["passages"][0]["id"]
    r = task_svc.submit_task(user, c.id, compose_answer(c, answer="He cycles.", cited=[p]))
    assert [t.kind for t in r.follow_up_tasks] == ["learn"] and r.follow_up_tasks[0].status == "claimed"
