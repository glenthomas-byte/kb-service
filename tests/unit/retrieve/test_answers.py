"""Phase 5 step 6: record_answer — citations checked, caveats, saved, learned from (plan 5.8, 5.9, D-021, D-031)."""
import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content
from kb.ingest.raw import RawItem
from kb.retrieve import answers
from kb.retrieve import retrieve as rmod
from kb.schema.models import Status
from kb.services import context
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import cs, ent, link

ASK = {"question": "Who works at Loomwork?", "mentions": [{"text": "Loomwork", "type": "organization"}],
       "ask": {"what": "people who work there", "relation": "works_at", "target_type": "person"}}


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"theo": ent("person", "Theo"), "loom": ent("organization", "Loomwork"), "raj": ent("person", "Ana")}
    ls = [link(e["theo"], "works_at", e["loom"]),
          link(e["raj"], "works_at", e["loom"], status=Status.proposed)]
    commit(cs(entities_upsert=list(e.values()), links_upsert=ls), embedder=emb)
    r = ingest(user, [RawItem(text="Met Raj Mehta at Theo's barbecue, Theo's cofounder at Loomwork."),
                      RawItem(text="Loomwork is hiring again, says Theo.")])
    ids = [i.source_id for i in r.items]
    cp = ContentPaths.for_user(user)                               # the first message has been processed
    s = src_mod.load(cp, ids[0]).model_copy(update={"tier": "archive"})
    commit_content(ContentCommitSet(user_id=user, reason="t", by="job", sources_put=[s]), embedder=emb)
    return e, ids


def ids_of(m, kind):
    return [x.id for x in getattr(m, kind)]


def test_citations_are_checked(user, world):
    m = rmod.retrieve(user, ASK)
    with pytest.raises(KbError, match="not in the material"):
        answers.record_answer(user, m.material_id, "Theo and Raj.", ["made-up-id"], 0.9)
    with pytest.raises(KbError, match="cites nothing"):
        answers.record_answer(user, m.material_id, "Theo and Raj.", [], 0.9)
    ok = answers.record_answer(user, m.material_id, "", [], 0.2, needs_clarification="Which Loomwork?")
    a = answers.get_answer(user, ok.answer_id)
    assert a.needs_clarification == "Which Loomwork?" and a.material_id == m.material_id


def test_caveats_and_the_saved_record(user, world):
    e, ids = world
    m = rmod.retrieve(user, ASK)
    claim = next(f.id for f in m.facts if f.status == "unconfirmed")
    raw = next(p.id for p in m.passages if p.unprocessed)
    out = answers.record_answer(user, m.material_id, "Theo; Ana maybe.", [*ids_of(m, "facts"), raw], 0.6,
                                model="test")
    assert any(c.startswith("unconfirmed: Ana works_at Loomwork") for c in out.caveats)
    assert any(c.startswith("from a message not processed yet") for c in out.caveats)
    a = answers.get_answer(user, out.answer_id)
    assert set(a.link_ids) == set(ids_of(m, "facts")) and a.chunk_ids == [raw] and a.model == "test"
    assert a.unprocessed_source_ids == [ids[1]] and a.path == "retrieve" and a.confidence == 0.6
    assert out.learn_tasks == []                                       # 0.6 < 0.7: no learning


def test_answers_from_messages_are_learned_from_once(user, world):
    e, ids = world
    m = rmod.retrieve(user, ASK)
    raj = next(p for p in m.passages if p.source_id == ids[0])
    out = answers.record_answer(user, m.material_id, "Theo, and Raj Mehta (his cofounder).",
                                [ids_of(m, "facts")[0], raj.id], 0.9)
    [t] = out.learn_tasks
    assert t.kind == "learn" and t.status == "claimed" and t.input["question"] == ASK["question"]
    assert t.input["candidates"][0]["id"] == e["loom"].id
    task_svc.submit_task(user, t.id, {"entities": [{
        "ref": "n1", "existing_id": None, "type": "person", "name": "Raj Mehta", "aliases": ["Raj"], "attributes": [],
        "possible_same_as": [], "same_as_reason": None}], "links": [{
        "from_ref": "n1", "type": "works_at", "to_ref": e["loom"].id, "attributes": [{"key": "role", "value": "cofounder"}],
        "valid_from": None, "valid_to": None, "when_text": None, "evidence": "Theo's cofounder at Loomwork",
        "confidence": 0.95}], "invalidations": [], "events": [], "no_facts_reason": None})
    again = rmod.retrieve(user, ASK)
    assert any("Raj Mehta works_at Loomwork" in f.text for f in again.facts)        # now a stored fact
    raj2 = next(p for p in again.passages if p.source_id == ids[0])
    second = answers.record_answer(user, again.material_id, "Theo and Raj.", [raj2.id], 0.9)
    assert second.learn_tasks == []                                    # each passage is learned from once


def test_record_answer_over_rest(api, world):
    m = api.post("/api/retrieve", json={"plan": ASK}).json()
    r = api.post("/api/answers", json={"material_id": m["material_id"], "answer": "Theo.",
                                       "cited": [m["facts"][0]["id"]], "confidence": 0.8})
    assert r.status_code == 200, r.text
    got = api.get(f"/api/answers/{r.json()['answer_id']}").json()
    assert got["text"] == "Theo."
    # the path taken: the retrieve request and the record request, each a trace that can be opened (Phase 11)
    assert len(got["trace_ids"]) == 2 and all(api.get(f"/api/traces/{t}").status_code == 200 for t in got["trace_ids"])
    [cite] = got["citations"]                                       # each citation in words
    assert cite["kind"] == "fact" and cite["text"] == m["facts"][0]["text"] and cite["entry_ids"]
    bad = api.post("/api/answers", json={"material_id": m["material_id"], "answer": "x", "cited": ["nope"],
                                         "confidence": 0.8})
    assert bad.status_code == 422 and "not in the material" in bad.json()["error"]["message"]
    from kb.retrieve import retrieve as rmod                        # once the material is gone: from memory now
    (rmod._dir(world_user(api)) / f"{m['material_id']}.json").unlink()
    later = api.get(f"/api/answers/{r.json()['answer_id']}").json()["citations"][0]
    assert later["kind"] == "fact" and later["entry_ids"] == cite["entry_ids"]


def test_bad_input_gets_a_clear_error_and_same_names_are_told_apart(user, world, emb):
    m = rmod.retrieve(user, ASK)
    for conf, clar, why in [("high", None, "number from 0 to 1"), (1.5, None, "from 0 to 1"),
                            (0.9, True, "question \\(text\\) or null")]:
        with pytest.raises(KbError, match=why):
            answers.record_answer(user, m.material_id, "Theo.", [m.facts[0].id], conf, clar)
    commit(cs(entities_upsert=[ent("person", "Theo", summary="Person. software engineer at Loomwork."),
                               ent("person", "Theo", summary="Person. member of the Tuesday league.")]),
           embedder=emb)
    two = rmod.retrieve(user, {"question": "Who is Theo?", "mentions": [{"text": "Theo", "type": "person"}]})
    out = answers.record_answer(user, two.material_id, "Which Theo?", [], 0.3, needs_clarification="Which Theo?")
    [cav] = [c for c in out.caveats if c.startswith("'Theo' may mean")]
    assert "software engineer at Loomwork" in cav and "Tuesday league" in cav


def world_user(api):
    return api.get("/api/overview").json()["user"]
