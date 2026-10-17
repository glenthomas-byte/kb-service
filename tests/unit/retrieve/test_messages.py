"""Phase 5 step 4: searching the original messages for a question (plan 5.5, D-031 item 3)."""
from datetime import datetime, timezone

import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content
from kb.ingest.raw import RawItem
from kb.retrieve import query_plan as qp
from kb.retrieve.messages import search
from kb.retrieve.resolve import resolve
from kb.schema.models import Participant
from kb.services import context
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import cs, ent

D = lambda *a: datetime(*a, tzinfo=timezone.utc)


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "ana": ent("person", "Ana Ruiz")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    r = ingest(user, [
        RawItem(channel="chat", text="Dev Patel told me his daughter Maya plays violin.", received_at=D(2026, 9, 1)),
        RawItem(channel="slack", text="Dev Patel: my son Arjun starts school next week.", received_at=D(2026, 9, 5),
                author=Participant(name="Dev Patel")),
        RawItem(channel="email", text="Dev Patel is out Friday for his kid's school play.", received_at=D(2026, 10, 2)),
        RawItem(channel="chat", text="Ana Ruiz has twin daughters, Lia and Mia.", received_at=D(2026, 9, 3)),
        RawItem(channel="chat", text="Lunch order: noodles for everyone.", received_at=D(2026, 9, 4)),
    ])
    ids = [i.source_id for i in r.items]
    cp = ContentPaths.for_user(user)                               # one message has been processed
    s = src_mod.load(cp, ids[0]).model_copy(update={"tier": "archive"})
    commit_content(ContentCommitSet(user_id=user, reason="t", by="job", sources_put=[s]), embedder=emb)
    return e, ids


def run(user, wide=False, **raw):
    p, _ = qp.normalize({"question": "q", **raw}, context.ctx(user).schema)
    return search(user, p, resolve(user, p), wide=wide)


def test_messages_of_the_person_first(user, world):
    e, ids = world
    f = run(user, question="What are the names of Dev's kids?", mentions=[{"text": "Dev", "type": "person"}],
            expansions=["son", "daughter", "child", "kid"])
    assert not f.widened and {p.source_id for p in f.passages} == set(ids[:3])     # not Ana's daughters
    assert f.passages[0].score >= f.passages[-1].score                              # re-ranked
    assert [p.unprocessed for p in f.passages if p.source_id == ids[0]] == [False]  # processed (archived)
    assert all(p.unprocessed for p in f.passages if p.source_id != ids[0])


def test_widening_when_too_few(user, world):
    e, ids = world
    f = run(user, question="Who has twin daughters?", mentions=[{"text": "Dev", "type": "person"}],
            constraints={"message_time": {"from": "2026-10", "to": "2026-10"}})
    assert f.widened and "searched all messages" in f.notes[0]
    no_one = run(user, question="Who has twin daughters?")                          # nothing named: all messages
    assert not no_one.widened and ids[3] in {p.source_id for p in no_one.passages}


def test_filters_received_time_and_channels(user, world):
    e, ids = world
    f = run(user, wide=True, question="Dev kid school", constraints={"message_time": {"from": "2026-10", "to": "2026-10"}})
    assert {p.source_id for p in f.passages} == {ids[2]}
    g = run(user, wide=True, question="Dev kid school", constraints={"sources": ["Slack"]})
    assert {p.source_id for p in g.passages} == {ids[1]}


def test_reranking_can_be_off(user, world, monkeypatch):
    monkeypatch.setenv("KB_RERANKER", "none")
    f = run(user, question="Dev daughter", mentions=[{"text": "Dev", "type": "person"}])
    assert f.passages and all(p.score < 1 for p in f.passages) and f.notes == []    # fused scores, no complaint
