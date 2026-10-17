"""Phase 3 step 1: the ingest path — dedupe, who is involved, one write (plan 3.1, 3.2)."""
import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.ingest import triage
from kb.ingest.raw import RawItem
from kb.schema.models import Participant
from kb.services import context
from kb.services.errors import KbError
from kb.services.ingest import MAX_BATCH, ingest
from kb.store import names, nodes
from kb.store.commit import commit
from tests.conftest import cs, ent


@pytest.fixture
def people(user, emb):
    context.set_embedder(emb)
    e = {"dana": ent("person", "Dana Whitfield", aliases=["Dana", "dana@acme.com", "dana"]),
         "league": ent("group", "Tuesday night basketball league"),
         "priya": ent("person", "Priya Raman"), "sam1": ent("person", "Sam"), "sam2": ent("person", "Sam"),
         "me": ent("person", "Glen Thomas", aliases=["me", "I"]),
         "acme": ent("organization", "Acme Corp", aliases=["Acme"]),
         "tbl": ent("table", "main.revenue.agg_reward_metrics_cpid_v1")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _src(user, sid):
    return src_mod.load(ContentPaths.for_user(user), sid)


def test_dedupe_by_external_id_hash_and_within_batch(user, people):
    a = RawItem(channel="slack", text="hello there", external_id="C1/123.4")
    first = ingest(user, [a, a.model_copy(update={"text": "hello there (edited)"})])   # same external id in batch
    assert first.stored == 1 and first.duplicates == 1
    again = ingest(user, [a.model_copy(update={"text": "different text"}),              # same external id later
                          RawItem(channel="chat", text="hello there")])                  # same text, other channel
    assert [i.duplicate for i in again.items] == [True, True] and again.items[0].source_id == first.items[0].source_id
    other = ingest(user, [RawItem(channel="email", text="new", external_id="C1/123.4")])  # same id, other channel
    assert other.stored == 1
    assert _src(user, first.items[0].source_id).external_id == "C1/123.4"


def test_mentions_from_metadata(user, people):
    r = ingest(user, [RawItem(channel="email", text="Quarterly numbers attached.",
                              author=Participant(email="dana@acme.com"),
                              participants=[Participant(name="Priya Raman"), Participant(name="Sam"),
                                            Participant(handle="@nobody")])])
    m = {(x.entity_id, x.how) for x in _src(user, r.items[0].source_id).mentions}
    assert (people["dana"].id, "author") in m and (people["priya"].id, "participant") in m
    assert not any(eid in (people["sam1"].id, people["sam2"].id) for eid, _ in m)      # ambiguous: not recorded


def test_mentions_from_text(user, people):
    r = ingest(user, [RawItem(text="Met Priya Raman at the Acme summit; ping @dana. "
                                   "Numbers come from agg_reward_metrics_cpid_v1. I think me too. "
                                   "See you at the Tuesday night basketball league.")])
    m = {x.entity_id: x.how for x in _src(user, r.items[0].source_id).mentions}
    for k in ("priya", "acme", "dana", "tbl", "league"):
        assert m.get(people[k].id) == "text", k
    assert people["me"].id not in m                       # "I" and "me" are too short to be looked up


def test_no_scans_of_stored_entities(user, people, monkeypatch):
    """Lookups only: reading every entity file, or every name bucket, would fail this test."""
    def boom(*a, **k):
        raise AssertionError("scanned the entity store")
    monkeypatch.setattr(nodes, "iter_node_paths", boom)
    reads = []
    real = names._read_bucket
    monkeypatch.setattr(names, "_read_bucket", lambda p: reads.append(p.name) or real(p))
    monkeypatch.setattr(triage, "_me", lambda c: None)   # triage's own lookup of "me" is a separate step
    ingest(user, [RawItem(text="Priya Raman met Dana at Acme.")])
    assert len(reads) == len(set(reads))                  # each bucket file read at most once per item


def test_batch_limits_and_validation(user, people):
    with pytest.raises(KbError):
        ingest(user, [])
    with pytest.raises(KbError):
        ingest(user, [RawItem(text=f"x{i}") for i in range(MAX_BATCH + 1)])
    with pytest.raises(ValueError):
        Participant()                                      # needs a name, email or handle


def test_ingest_batch_endpoint_and_capture(api, people):
    r = api.post("/api/ingest/batch", json={"items": [
        {"channel": "slack", "text": "Dana shared the deck", "external_id": "C9/1", "author": {"name": "Dana Whitfield"}},
        {"channel": "slack", "text": "Dana shared the deck", "external_id": "C9/1"}]})
    j = r.json()
    assert r.status_code == 200 and j["stored"] == 1 and j["duplicates"] == 1 and j["items"][0]["mentions"] >= 1
    assert api.post("/api/ingest/batch", json={"items": []}).status_code == 422
    c = api.post("/api/capture", json={"text": "Lunch with Priya Raman"}).json()
    assert c["tier"] == "inbox" and not c["duplicate"]
    assert api.post("/api/capture", json={"text": "Lunch with Priya Raman"}).json()["duplicate"]


def test_external_id_dedupe_survives_rebuild(user, people, emb):
    from kb.store.rebuild import rebuild
    ingest(user, [RawItem(channel="slack", text="a", external_id="X/1")])
    rebuild(user, embedder=emb)
    src_mod.forget_cache(ContentPaths.for_user(user))
    assert ingest(user, [RawItem(channel="slack", text="b", external_id="X/1")]).duplicates == 1


def test_possessives_are_found(user, people):
    r = ingest(user, [RawItem(text="I think Priya Raman's daughter met Dana's team at Acme's office.")])
    found = {x.entity_id for x in _src(user, r.items[0].source_id).mentions}
    assert {people["priya"].id, people["dana"].id, people["acme"].id} <= found
