"""Phase 10 step 2: the monthly close-out (plan 10.1, D-034 item 5) — rolled up and archived, nothing lost."""
from datetime import datetime, timezone

import pytest

from kb.jobs.close_month import close_months
from kb.retrieve import retrieve as rmod
from kb.services import context
from kb.store import events as events_mod
from kb.store import manifest as manifest_mod
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.timeline.timeline import timeline
from tests.conftest import cs, ent, event

NOW = datetime(2026, 10, 17, 12, tzinfo=timezone.utc)          # hot window: October and September


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    me, dev = ent("person", "Glen Thomas", aliases=["me"]), ent("person", "Dev")
    evs = [event("2026-07-14", me, dev, title="hoops"), event("2026-07-21", me, dev, title="hoops"),
           event("2026-08-11", me, dev, title="hoops"), event("2026-09-15", me, dev, title="hoops"),
           event("2026-10-06", me, dev, title="hoops"), event("2025", me, dev, kind="trip", title="trip")]
    commit(cs(entities_upsert=[me, dev], events_append=evs), embedder=emb)
    return me, dev


def everything(user):
    kp = KnowledgePaths.for_user(user)
    return sorted((ev.occurred_on, ev.title, ev.status) for y in events_mod.years(kp) for ev in events_mod.read_year(kp, y))


def test_old_months_are_archived_with_nothing_lost(user, world):
    me, dev = world
    kp = KnowledgePaths.for_user(user)
    before = everything(user)
    plan = {"question": "How do I know Dev?", "mentions": [{"text": "me"}, {"text": "Dev"}],
            "constraints": {"time": {"from": "2025", "to": "2026"}}}
    material_before = [x.occurred_on for x in rmod.retrieve(user, plan).encounters]
    out = close_months(user, NOW)
    assert out.startswith("closed 2025-00, 2026-07, 2026-08")
    root = kp.events_root("encounter")
    assert not (root / "2026" / "07.jsonl").exists() and (root / "2026" / "archive" / "07.jsonl.zst").exists()
    assert (root / "2026" / "09.jsonl").exists() and (root / "2026" / "10.jsonl").exists()      # hot window
    assert everything(user) == before                                                       # nothing lost
    assert [x.occurred_on for x in rmod.retrieve(user, plan).encounters] == material_before  # answers unchanged
    assert manifest_mod.load(kp).closed_months == ["2025-00", "2026-07", "2026-08"]
    d = nodes.load_node(kp, dev.id)
    [s26] = [s for s in d.encounter_summary if s.year == 2026 and s.with_id == me.id]
    assert (s26.count, s26.first, s26.last) == (5, "2026-07-14", "2026-10-06")
    assert close_months(user, NOW) == "nothing to close"                                    # idempotent


def test_late_events_and_new_versions_fold_into_the_archive(user, world, emb):
    me, dev = world
    close_months(user, NOW)
    plan = event("2026-08-20", me, dev, kind="visit", status="planned", title="late plan")
    commit(cs(events_append=[plan]), embedder=emb)                    # lands in the closed month's file again
    commit(cs(events_append=[plan.model_copy(update={"status": "happened"})]), embedder=emb)
    assert close_months(user, NOW).startswith("closed 2026-08")
    rows = [x for x in everything(user) if x[1] == "late plan"]
    assert rows == [("2026-08-20", "late plan", "happened")]                                # latest version wins
    t = timeline(user, "2026-07", "2026-08", entity="Dev")
    assert [x.date for x in t.items] == ["2026-07-14", "2026-07-21", "2026-08-11", "2026-08-20"]


def test_summaries_follow_merges(user, world, emb):
    from kb.services import review
    me, dev = world
    devin = ent("person", "Devin")
    commit(cs(entities_upsert=[devin], events_append=[event("2026-07-28", me, devin, title="hoops")]), embedder=emb)
    review.merge(user, dev.id, devin.id, "same person")
    close_months(user, NOW)
    d = nodes.load_node(KnowledgePaths.for_user(user), dev.id)
    [s] = [s for s in d.encounter_summary if s.year == 2026 and s.with_id == me.id]
    assert s.count == 6                                                  # Devin's game counts for Dev
