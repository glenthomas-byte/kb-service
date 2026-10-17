"""Phase 7 step 1: events of every kind, planned / cancelled, event kinds with approval, ended_by (D-033)."""
import pytest

from kb.ids import uuid7
from kb.retrieve import query_plan as qp
from kb.retrieve.gather import gather
from kb.retrieve.resolve import resolve
from kb.schema import registry
from kb.schema.models import Event
from kb.services import context, misc, review
from kb.store import events as events_mod
from kb.store import links as links_mod
from kb.store import nodes
from kb.store.commit import CommitValidationError, commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent, event, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "claire": ent("person", "Claire"),
         "north": ent("organization", "Northwind"), "dana": ent("person", "Dana")}
    commit(cs(entities_upsert=list(e.values()),
              links_upsert=[link(e["me"], "works_at", e["north"], ended_by="2026-08"),
                            link(e["dana"], "works_at", e["north"])]), embedder=emb)
    return e


def test_old_events_still_load():
    old = {"id": str(uuid7()), "kind": "encounter", "occurred_on": "2026-08-11", "participants": [],
           "provenance": {"source_id": str(uuid7()), "recorded_at": "2026-08-11T00:00:00Z", "recorded_by": "extract"}}
    ev = Event.model_validate(old)
    assert ev.status == "happened" and ev.title is None and ev.series_id is None


def test_event_kinds_need_the_schema(user, world, emb):
    e = world
    ok = event("2026-11-26", e["me"], e["claire"], kind="visit", status="planned", title="Thanksgiving visit")
    commit(cs(events_append=[ok]), embedder=emb)
    with pytest.raises(CommitValidationError, match="unknown kind 'concert'"):
        commit(cs(events_append=[event("2026-10-01", e["me"], kind="concert")]), embedder=emb)
    s = context.ctx(user).schema
    assert registry.event_kind("Dinner", s) == "meal" and registry.event_kind("concert", s) is None
    sp = review.schema_propose(user, {"add_event_kind": {"name": "concert", "description": "live music"}})
    review.confirm(user, sp.proposal_id)
    commit(cs(events_append=[event("2026-10-01", e["me"], kind="concert")]), embedder=emb)
    assert "concert" in misc.query_schema(user)["event_kinds"]
    assert "run" not in misc.query_schema(user)["event_kinds"]                 # the system kind is hidden


def test_plans_are_not_encounters_in_summaries(user, world, emb):
    e = world
    commit(cs(events_append=[event("2026-09-02", e["me"], e["claire"]),
                             event("2026-11-26", e["me"], e["claire"], kind="visit", status="planned"),
                             event("2026-09-20", e["me"], e["claire"], status="cancelled")]), embedder=emb)
    s = events_mod.build_summary(KnowledgePaths.for_user(user), "2026")
    [line] = [x for x in s[e["me"].id] if x.with_id == e["claire"].id]
    assert line.count == 1


def test_ended_by_is_not_current(user, world):
    e = world
    kp = KnowledgePaths.for_user(user)
    me = nodes.load_node(kp, e["me"].id)
    job = next(l for l in me.links if l.type == "works_at")
    assert not links_mod.is_current(job) and job.ended_by == "2026-08"
    p, _ = qp.normalize({"question": "Where do I work?", "mentions": [{"text": "me"}],
                         "ask": {"what": "employer", "relation": "works_at"}, "constraints": {"status": "current"}},
                        context.ctx(user).schema)
    g = gather(user, p, resolve(user, p))
    assert g.facts == [] and g.excluded_facts.get("ended (asked for current)") == 1
    p2, _ = qp.normalize({"question": "Where did I work in 2025?", "mentions": [{"text": "me"}],
                          "ask": {"what": "employer", "relation": "works_at"},
                          "constraints": {"time": {"from": "2025", "to": "2025"}}}, context.ctx(user).schema)
    [f] = gather(user, p2, resolve(user, p2)).facts
    assert f.ended and "ended by 2026-08" in f.text
    assert "Northwind" not in me.summary or "until" not in me.summary
