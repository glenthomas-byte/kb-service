"""Phase 3 step 5: the sweep and the scheduler (plan 3.6)."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from kb import config, timeutil, trace
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content
from kb.ids import uuid7
from kb.ingest import triage
from kb.ingest.raw import RawItem
from kb.jobs import scheduler
from kb.jobs.sweep import sweep
from kb.schema.models import Source, SourceMention
from kb.services import context, review
from kb.services import tasks as task_svc
from kb.services.ingest import ingest
from kb.store import files
from kb.store.commit import commit
from kb.tasks import queue
from tests.conftest import cs, ent


@pytest.fixture
def setup(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel"), "devin": ent("person", "Devin")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _old_message(user, emb, text, **kw):
    """A message stored without a triage task (as before step 3), arrived an hour ago."""
    now = timeutil.now_utc()
    s = Source(id=uuid7(), tier="inbox", channel="email", received_at=now - timedelta(hours=1),
               ingested_at=now - timedelta(hours=1), text=text, hash=src_mod.source_hash(text), **kw)
    commit_content(ContentCommitSet(user_id=user, reason="t", by="import", sources_put=[s]), embedder=emb)
    return s.id


def _set_policy(monkeypatch, value):
    real = config.get
    monkeypatch.setattr(config, "get", lambda *k, default=None, **kw: value if k == ("tiers", "untriaged_policy")
                        else real(*k, default=default, **kw))


def test_messages_without_a_triage_task_get_one_once(user, emb, setup):
    a, b = _old_message(user, emb, "first"), _old_message(user, emb, "second")
    ingest(user, [RawItem(text="new one")])                          # has its own task already
    r = sweep(user)
    assert r.messages_given_triage == 2 and r.triage_tasks_created == 1 and not r.errors
    assert queue.open_parent_ids(user, "triage", "source_ids") >= {a, b}
    assert sweep(user).triage_tasks_created == 0                     # idempotent


def test_new_messages_get_a_grace_period(user, emb, setup):
    now = timeutil.now_utc()
    s = Source(id=uuid7(), tier="inbox", channel="chat", received_at=now, ingested_at=now, text="just now",
               hash=src_mod.source_hash("just now"))
    commit_content(ContentCommitSet(user_id=user, reason="t", by="user", sources_put=[s]), embedder=emb)
    assert sweep(user, now=now).messages_given_triage == 0           # ingest is about to create its task


def test_a_failed_triage_task_is_replaced(user, emb, setup, monkeypatch):
    sid = _old_message(user, emb, "stuck")
    sweep(user)
    [t] = task_svc.next_tasks(user, ["triage"]).tasks
    monkeypatch.setattr(queue, "_max_attempts", lambda: 1)
    tp = queue.TaskPaths.for_user(user)
    stale = files.read_json(tp.open_path(t.id), queue.LLMTask)
    stale.lease_until = timeutil.now_utc() - timedelta(minutes=1)     # the caller went away
    files.write_json(tp.open_path(t.id), stale)
    r = sweep(user)
    assert r.leases_expired == 1 and queue.get(user, t.id).status == "failed"
    assert r.messages_given_triage == 1 and sid in queue.open_parent_ids(user, "triage", "source_ids")


def test_sweep_follows_merges_in_the_mentions_index(user, emb, setup):
    e = setup
    _old_message(user, emb, "Devin called", mentions=[SourceMention(entity_id=e["devin"].id, how="text")])
    review.merge(user, e["dev"].id, e["devin"].id, "same person")
    cp = ContentPaths.for_user(user)
    assert mentions_mod.sources(cp, e["dev"].id) == []                # not followed yet
    r = sweep(user)
    assert r.mentions_merged == 1 and len(mentions_mod.sources(cp, e["dev"].id)) == 1
    assert sweep(user).mentions_merged == 0                           # cursor: applied once


def test_untriaged_policy_through_the_sweep(user, emb, setup, monkeypatch):
    sid = _old_message(user, emb, "nobody sorts this")
    later = timeutil.now_utc() + timedelta(hours=3)
    assert sweep(user, now=later).moved_on_unsorted == 0               # default: wait
    _set_policy(monkeypatch, "stage")
    assert sweep(user, now=later).moved_on_unsorted == 1
    assert src_mod.load(ContentPaths.for_user(user), sid).tier == "staged"


def test_sweep_is_recorded_and_traced(user, emb, setup):
    _old_message(user, emb, "x")
    now = timeutil.now_utc()
    sweep(user, now=now)
    m = content_store.load_manifest(ContentPaths.for_user(user))
    assert m.last_sweep == now and m.jobs[-1].name == "sweep" and m.jobs[-1].outcome == "ok"
    assert "new triage tasks 1" in m.jobs[-1].detail
    t = trace.recent(user, kind="sweep")[0]
    assert t["channel"] == "scheduler" and t["status"] == "ok"


def test_one_failing_part_does_not_stop_the_rest(user, emb, setup, monkeypatch):
    _old_message(user, emb, "y")
    monkeypatch.setattr(triage, "stage_overdue", lambda *a, **k: 1 / 0)
    r = sweep(user)
    assert len(r.errors) == 1 and r.errors[0].startswith("untriaged policy: ZeroDivisionError")
    assert r.triage_tasks_created == 1                                 # the other parts ran
    assert content_store.load_manifest(ContentPaths.for_user(user)).jobs[-1].outcome == "partial"


def test_scheduler_sweeps_every_user_and_starts_with_the_server(user, emb, setup, monkeypatch):
    from kb.store.users import init_user
    init_user("u2", embedder=emb)
    assert scheduler.users() == ["u1", "u2"]
    assert scheduler.sweep_all() == {"u1": "ok", "u2": "ok"}

    started = []

    class Fake:
        def shutdown(self, wait=False):
            started.append("stopped")
    monkeypatch.setattr(scheduler, "start", lambda: started.append("started") or Fake())
    from kb.api.app import create_app
    monkeypatch.delenv("KB_SCHEDULER", raising=False)
    with TestClient(create_app()):
        pass
    assert started == []                                              # off unless kb serve turns it on
    monkeypatch.setenv("KB_SCHEDULER", "1")
    with TestClient(create_app()):
        assert started == ["started"]
    assert started == ["started", "stopped"]
