"""Phase 10 step 1: background jobs — registry, due times, reminders, detail suggestions (plan 10.1, D-034)."""
from datetime import timedelta

import pytest

from kb import timeutil
from kb.ids import uuid7
from kb.jobs import registry
from kb.jobs.sweep import sweep
from kb.schema.models import IdentityLink, Proposal
from kb.services import context, review
from kb.store.commit import commit
from tests.conftest import NOW, cs, ent

NOW_ = timeutil.now_utc()


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    kids = [ent("person", f"Kid {i}", free_attributes={"allergy": "peanuts"}) for i in range(5)]
    few = [ent("organization", f"Org {i}", free_attributes={"motto": "x"}) for i in range(4)]
    a, b = ent("person", "Theo"), ent("person", "Theo B")
    il = IdentityLink(id=uuid7(), a_id=a.id, b_id=b.id, relation="same_as", confidence=0.6, status="suspected",
                      reason="same name", created_at=NOW_ - timedelta(days=20))
    q = Proposal(id=uuid7(), kind="merge", source_ids=[], created_at=NOW_ - timedelta(days=20), flags=["merge_candidate"],
                 target={"keep_id": a.id, "drop_id": b.id})
    newer = Proposal(id=uuid7(), kind="schema", source_ids=[], created_at=NOW_, flags=["new_entity_type"],
                     schema_change={"add_entity_type": {"name": "pet", "attributes": {}}})
    commit(cs(entities_upsert=[*kids, *few, a, b], identity_links_upsert=[il], proposals_update=[q, newer]),
           embedder=emb)
    return q


def test_jobs_run_when_due_and_are_recorded(user, world):
    first = registry.run_due(user, NOW_)
    assert set(first) == {"backup", "close_month", "compact", "identity_reminders", "owner_checks", "promote_details",
                          "purge_removed", "restore_check"}
    assert set(registry.run_due(user, NOW_ + timedelta(days=1))) == {"backup", "close_month", "compact", "purge_removed"}   # daily ones
    assert set(registry.run_due(user, NOW_ + timedelta(days=8))) == set(first)    # weekly
    st = registry.status(user)
    assert st["promote_details"]["outcome"] == "ok" and st["promote_details"]["last_run"]


def test_reminders_come_first_once_a_month(user, world):
    q = world
    assert registry.run(user, "identity_reminders", NOW_) == "1 possible duplicate(s) raised again"
    first = review.pending(user).proposals[0]
    assert first.id == q.id and "reminder" in first.flags                       # top of the list
    assert registry.run(user, "identity_reminders", NOW_ + timedelta(days=7)).startswith("0 ")
    assert registry.run(user, "identity_reminders", NOW_ + timedelta(days=31)).startswith("1 ")


def test_details_used_five_times_are_suggested_once(user, world):
    out = registry.run(user, "promote_details", NOW_)
    assert out == "1 detail(s) suggested: person.allergy (5)"                   # org.motto only 4
    full = [review.load_proposal(context.ctx(user), p.id) for p in review.pending(user).proposals]
    [s] = [p for p in full if (p.schema_change or {}).get("add_attribute")]
    assert s.schema_change["add_attribute"] == {"type": "person", "name": "allergy", "attr_type": "string"}
    review.reject(user, s.id, "no thanks")
    assert registry.run(user, "promote_details", NOW_).startswith("0 ")         # never asked again


def test_a_failing_job_is_recorded_and_the_sweep_runs_jobs(user, world, monkeypatch):
    job = registry.jobs()["promote_details"]
    monkeypatch.setattr(job, "run", lambda u, n: 1 / 0)
    assert registry.run(user, "promote_details", NOW_).startswith("failed: ZeroDivisionError")
    assert registry.status(user)["promote_details"]["outcome"] == "failed"
    r = sweep(user, now=NOW_ + timedelta(days=8))
    assert {"identity_reminders", "promote_details"} <= set(r.jobs_run)
