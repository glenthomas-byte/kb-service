"""Phase 13 step 2: removing an entry or a message (plan 13.2, D-038 item 2) — out of every index at once, undone by
undo_proposal, a removed message not imported again, its text cut after 14 days."""
from datetime import timedelta

import pytest

from kb import timeutil
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.schema.models import Proposal, ProposedEntity, ProposedEvent, ProposedLink, Resolution, Status
from kb.services import context, messages, read, review
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.services.remove import remove_entry, remove_source
from kb.store import events as events_mod
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent, link

TEXT = "Dined with Dev Patel at Sala Thai. Dev Patel works at Acme Labs now."


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "acme": ent("organization", "Acme Labs"),
         "theo": ent("person", "Theo Brooks"), "me": ent("person", "Glen Thomas", aliases=["me"])}
    claim = link(e["dev"], "knows", e["theo"], status=Status.proposed)
    commit(cs(user, entities_upsert=list(e.values()), links_upsert=[claim]), embedder=emb)
    return e, claim


def _found(user, query):
    return {r.source_id for r in messages.search_messages(user, query, None, None, None, None, None, None, 10).results}


def _node(user, i):
    return nodes.load_node(KnowledgePaths.for_user(user), i, follow_merges=False)


def _link(user, e, lid):
    return next(l for l in _node(user, e.id).links if l.id == lid)


def _m(e):
    return ProposedEntity(ref=e.id, type=e.type, name=e.name, resolution=Resolution(decision="match", matched_id=e.id))


def _message(user, e, text=TEXT, *, links=(), events=()):
    sid = ingest(user, [RawItem(text=text)]).items[0].source_id
    review_split.store(user, Proposal(id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW,
                                      entities=[_m(x) for x in e], links=list(links), proposed_events=list(events)))
    return sid


def test_remove_an_entry_and_undo(user, world):
    e, claim = world
    dev = e["dev"]
    out = remove_entry(user, dev.id, "made up")
    gone = _node(user, dev.id)
    assert gone.tombstone and gone.free_attributes["_removed"]["reason"] == "made up"
    assert _link(user, e["theo"], claim.id).status == Status.retracted               # withdrawn on both ends
    assert not [m for m in read.find(user, "Dev Patel").matches if m.id == dev.id]
    with pytest.raises(KbError, match="already removed"):
        remove_entry(user, dev.id)
    review.undo_proposal(user, out.proposal_id)
    back = _node(user, dev.id)
    assert not back.tombstone and "_removed" not in back.free_attributes
    assert _link(user, e["theo"], claim.id).status == Status.proposed                # as it was: still a claim
    assert read.find(user, "Dev Patel").matches[0].id == dev.id


def test_remove_a_message_and_undo(user, world, emb):
    e, _ = world
    dev, acme, me = e["dev"], e["acme"], e["me"]
    job = ProposedLink(from_ref=dev.id, type="works_at", to_ref=acme.id, evidence="Dev Patel works at Acme Labs",
                       confidence=0.95)
    sid = _message(user, [dev, acme, me], links=[job], events=[ProposedEvent(
        kind="meal", occurred_on="2026-09-01", participants=[me.id, dev.id], status="happened")])
    knows = ProposedLink(from_ref=me.id, type="knows", to_ref=dev.id, evidence="Dev Patel", confidence=0.95)
    _message(user, [me, dev], links=[knows])                                         # one fact, first source
    other = _message(user, [me, dev], "Saw Dev Patel at the gym. I know Dev Patel well.",
                     links=[knows.model_copy(update={"evidence": "I know Dev Patel"})])  # …and a second
    cp, kp = ContentPaths.for_user(user), KnowledgePaths.for_user(user)
    jobs = lambda: [l for l in _node(user, dev.id).links if l.type == "works_at"]
    assert [l.status for l in jobs()] == [Status.confirmed]
    meals = lambda: [ev for y in events_mod.years(kp) for ev in events_mod.read_year(kp, y) if ev.kind == "meal"]
    assert len(meals()) == 1
    out = remove_source(user, sid, "private")
    # out of every index
    assert sid not in _found(user, "Sala Thai")
    assert sid not in {r.source_id for r in messages.search_messages(user, None, dev.id, None, None, None, None,
                                                                         None, 10).results}
    with pytest.raises(KbError):
        messages.get_source(user, sid)
    assert [l.status for l in jobs()] == [Status.retracted] and meals() == []        # only it said so: withdrawn
    assert out.withdrawn_link_ids == [jobs()[0].id] and len(out.withdrawn_event_ids) == 1
    assert other in _found(user, "gym")
    # not imported again — also after a rebuild
    assert ingest(user, [RawItem(text=TEXT)]).items[0].duplicate
    from kb.store.rebuild import rebuild
    rebuild(user, embedder=emb)
    assert ingest(user, [RawItem(text=TEXT)]).items[0].duplicate
    assert sid not in _found(user, "Sala Thai")
    # undo: back everywhere
    review.undo_proposal(user, out.proposal_id)
    assert sid in _found(user, "Sala Thai")
    assert [l.status for l in jobs()] == [Status.confirmed] and len(meals()) == 1
    assert src_mod.load(cp, sid).removed_at is None


def test_a_removed_message_is_cut_after_14_days(user, world):
    e, _ = world
    sid = _message(user, [e["dev"]])
    out = remove_source(user, sid)
    from kb.jobs.purge import purge_removed
    assert purge_removed(user, timeutil.now_utc() + timedelta(days=13)) == 0
    assert purge_removed(user, timeutil.now_utc() + timedelta(days=15)) == 1
    cp = ContentPaths.for_user(user)
    stub = src_mod.load(cp, sid, include_removed=True)
    assert stub.text == "" and stub.hash and stub.removed_at
    assert ingest(user, [RawItem(text=TEXT)]).items[0].duplicate                     # still recognised
    with pytest.raises(KbError, match="no longer kept"):
        review.undo_proposal(user, out.proposal_id)


def test_remove_over_rest(api, world):
    e, _ = world
    r = api.delete(f"/api/nodes/{e['acme'].id}", params={"reason": "not a real company"})
    assert r.status_code == 200 and r.json()["removed"] == "entry" and r.json()["undo_until"]
    assert api.delete(f"/api/nodes/{e['acme'].id}").status_code == 409
    sid = ingest(api.get("/api/overview").json()["user"], [RawItem(text="hello there")]).items[0].source_id
    m = api.delete(f"/api/messages/{sid}")
    assert m.status_code == 200 and m.json()["removed"] == "message"
    assert api.get(f"/api/messages/{sid}").status_code == 404
    assert api.post(f"/api/proposals/{m.json()['proposal_id']}/undo").status_code == 200
    assert api.get(f"/api/messages/{sid}").status_code == 200


def test_a_removed_entry_is_not_found_and_answers_say_removed(api, user, world):
    e, _ = world
    plan = {"question": "Who is Dev?", "mentions": [{"text": "Dev Patel", "type": "person", "role": "subject"}],
            "ask": {"what": "who he is"}, "constraints": {"status": "any"}, "answer_shape": "summary"}
    m = api.post("/api/retrieve", json={"plan": plan}).json()
    fact = m["facts"][0]["id"]
    aid = api.post("/api/answers", json={"material_id": m["material_id"], "answer": "Dev knows Theo.", "cited": [fact],
                                         "confidence": 0.7}).json()["answer_id"]
    out = remove_entry(user, e["dev"].id)
    r = api.get(f"/api/nodes/{e['dev'].id}")
    assert r.status_code == 404 and "removed on" in r.json()["error"]["message"]
    assert out.proposal_id in r.json()["error"]["hint"]
    [cite] = api.get(f"/api/answers/{aid}").json()["citations"]
    assert cite["removed"] and "Dev Patel" in cite["text"] and "since removed" in cite["text"]
