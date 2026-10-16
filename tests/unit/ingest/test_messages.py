"""Phase 3 step 4: search_messages, get_source, ingest_status (plan 3.5, 3.9)."""
from datetime import datetime, timezone

import pytest

from kb.ingest.raw import RawItem
from kb.schema.models import Participant
from kb.services import context, messages
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import cs, ent

D = lambda *a: datetime(*a, tzinfo=timezone.utc)
SCHOOL = "Dev mentioned his son Arjun has the school play on Friday."


@pytest.fixture
def setup(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "rail": ent("organization", "Rail Company"),
         "sam1": ent("person", "Sam"), "sam2": ent("person", "Sam")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    r = ingest(user, [
        RawItem(channel="email", text=SCHOOL, received_at=D(2026, 9, 10), context_ref="t1",
                author=Participant(name="Dev Patel")),
        RawItem(channel="zoom", text="Rail Company renewal is due in November; Dev drafts the pricing.",
                received_at=D(2026, 10, 1)),
        RawItem(channel="slack", text="Rail Company invoices go out on the 25th.", received_at=D(2026, 10, 3)),
        RawItem(channel="email", text="Re: the play starts at 6pm.", received_at=D(2026, 9, 11), context_ref="t1"),
    ])
    return e, [i.source_id for i in r.items]


def test_words_and_meaning_are_combined(user, setup):
    _, ids = setup
    out = messages.search_messages(user, "school play")
    top = out.results[0]
    assert top.source_id == ids[0] and set(top.how_matched) == {"words", "meaning"}   # exact text: both ways
    assert "<b>school</b>" in top.snippet and top.channel == "email" and top.tier == "inbox"
    assert top.received_at == D(2026, 9, 10)


def test_filters_apply_to_both_lists(user, setup):
    _, ids = setup
    out = messages.search_messages(user, SCHOOL, channels=["zoom", "slack"])     # meaning would find ids[0]
    assert ids[0] not in {r.source_id for r in out.results}
    assert {r.channel for r in out.results} <= {"zoom", "slack"}
    out = messages.search_messages(user, "Rail Company", since=D(2026, 10, 2))
    assert {r.source_id for r in out.results} == {ids[2]}
    assert messages.search_messages(user, "Rail Company", tiers=["archive"]).results == []


def test_entity_by_name_restricts_to_its_messages(user, setup):
    e, ids = setup
    out = messages.search_messages(user, "pricing OR play", entity="Dev")
    assert [x.name for x in out.entities] == ["Dev Patel"] and out.entities[0].messages == 2
    assert {r.source_id for r in out.results} <= {ids[0], ids[1]} and ids[1] in {r.source_id for r in out.results}
    assert all("entity" in r.how_matched for r in out.results)
    listing = messages.search_messages(user, entity=e["rail"].id)                # no query: newest first
    assert [r.source_id for r in listing.results] == [ids[2], ids[1]] and listing.results[0].how_matched == ["entity"]


def test_unknown_and_ambiguous_entities(user, setup):
    out = messages.search_messages(user, "anything", entity="Nobody")
    assert out.results == [] and "no entry called" in out.notes[0]
    out = messages.search_messages(user, "anything", entity="Sam")
    assert len(out.entities) == 2 and "matches 2 entries" in out.notes[0]
    with pytest.raises(KbError):
        messages.search_messages(user)
    with pytest.raises(KbError, match="timezone"):
        messages.search_messages(user, "x", since=datetime(2026, 1, 1))


def test_get_source(user, setup):
    e, ids = setup
    s = messages.get_source(user, ids[0])
    assert s.text == SCHOOL and s.author.name == "Dev Patel" and s.tier == "inbox" and s.ingested_at
    assert [(m.name, m.how) for m in s.mentions] == [("Dev Patel", "author")]
    assert s.thread == [ids[0], ids[3]]
    with pytest.raises(KbError):
        messages.get_source(user, "01a14648-da2e-7255-9722-de4f676ef53f")


def test_ingest_status(user, setup):
    _, ids = setup
    st = messages.ingest_status(user)
    assert st.tiers == {"inbox": 4} and st.triage_tasks == {"waiting": 1}         # bulk: one task for 4 messages
    assert st.oldest_inbox_minutes is not None and st.oldest_staged_minutes is None
    assert st.untriaged_policy == "wait" and not st.needs_rebuild
    task_svc.next_tasks(user, ["triage"])
    assert messages.ingest_status(user).triage_tasks == {"claimed": 1}


def test_tools_over_rest(api, setup):
    _, ids = setup
    r = api.get("/api/messages/search", params={"query": "renewal", "channels": ["zoom"]}).json()
    assert [x["source_id"] for x in r["results"]] == [ids[1]]
    assert api.get(f"/api/messages/{ids[1]}").json()["channel"] == "zoom"
    assert api.get("/api/messages/01a14648-da2e-7255-9722-de4f676ef53f").status_code == 404
    assert api.get("/api/ingest/status").json()["tiers"] == {"inbox": 4}
