"""Phase 6 step 4: the classify_correction task (plan 6.5)."""
import pytest

from kb.retrieve import answers
from kb.retrieve import retrieve as rmod
from kb.schema.models import Status
from kb.services import context, review
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"priya": ent("person", "Priya"), "acme": ent("organization", "Acme"), "maya": ent("person", "Maya")}
    ls = {"acme": link(e["priya"], "works_at", e["acme"]),
          "maya": link(e["priya"], "related_to", e["maya"], status=Status.proposed, attributes={"relation": "daughter"})}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    m = rmod.retrieve(user, {"question": "Where does Priya work?", "mentions": [{"text": "Priya", "type": "person"}],
                             "ask": {"what": "employer", "relation": "works_at"}})
    rec = answers.record_answer(user, m.material_id, "Acme.", [next(f.id for f in m.facts if "Acme" in f.text)], 0.9)
    return e, ls, rec.answer_id


def test_free_words_become_a_task_and_are_applied(user, world):
    e, ls, aid = world
    out = review.correct(user, "She left Acme in November and joined Globex.", answer_id=aid)
    [t] = out.tasks
    assert t.kind == "classify_correction" and t.status == "claimed" and t.input["answer"]["answer"] == "Acme."
    facts = {f["link_id"] for card in t.input["entries"] for f in card["facts"]}
    assert ls["acme"].id in facts and ls["maya"].id in facts                     # claims are listed too
    r = task_svc.submit_task(user, t.id, {"operations": [
        {"op": "end_fact", "link_id": ls["acme"].id, "ended": "2026-11"},
        {"op": "add_fact", "from": e["priya"].id, "type": "works_at", "to": {"name": "Globex", "type": "organization"},
         "valid_from": "2026-11"}]})
    assert r.refs["correction"]["status"] == "applied" and r.refs["proposal_id"]
    p = nodes.load_node(KnowledgePaths.for_user(user), e["priya"].id)
    assert any(l.valid_to == "2026-11" for l in p.links) and "Globex" in p.summary


def test_bad_operations_are_rejected_and_the_task_stays(user, world):
    e, ls, aid = world
    [t] = review.correct(user, "Priya never worked there.", answer_id=aid).tasks
    with pytest.raises(KbError, match="not a fact of the entries involved|do not fit"):
        task_svc.submit_task(user, t.id, {"operations": [{"op": "retract_fact",
                                                          "link_id": "01a14648-da2e-7255-9722-de4f676ef53f"}]})
    with pytest.raises(KbError):
        task_svc.submit_task(user, t.id, {"operations": [{"op": "teleport"}]})
    r = task_svc.submit_task(user, t.id, {"operations": [{"op": "ask_owner",
                                                          "question": "Did Priya leave Acme, or never work there?"}]})
    assert r.refs["correction"]["status"] == "ask_owner" and "leave Acme" in r.refs["correction"]["question"]
