"""Phase 7 step 2: extraction learns the timeline — kinds, planned by date, plans settled, ended_by (D-033)."""
from datetime import date

import pytest

from kb.extract import checks, review_split
from kb.ids import uuid7
from kb.schema.models import Proposal, ProposedEntity, ProposedEvent, ProposedLink, Resolution
from kb.services import context, review
from kb.store import events as events_mod
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "claire": ent("person", "Claire"),
         "dev": ent("person", "Dev"), "north": ent("organization", "Northwind")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def m(eid, name, type_="person"):
    return ProposedEntity(ref=eid, type=type_, name=name, resolution=Resolution(decision="match", matched_id=eid))


def run(user, **kw):
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[uuid7()], created_at=NOW, **kw)
    return review_split.store(user, p)


def evs(user):
    kp = KnowledgePaths.for_user(user)
    return sorted((ev for y in events_mod.years(kp) for ev in events_mod.read_year(kp, y)),
                  key=lambda ev: (ev.occurred_on, ev.id))


def checked(user, ev=None, link=None, ref="2026-10-17", text="x", cands=()):
    inp = {"source": {"id": "s", "channel": "chat", "author": None, "text": text,
                      "reference_date": {"date": ref, "weekday": date.fromisoformat(ref).strftime("%A")}},
           "me": None, "candidates": [{"id": x.id, "type": x.type, "name": x.name, "aliases": [], "facts": []}
                                      for x in cands]}
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[], created_at=NOW,
                 proposed_events=[ev] if ev else [], links=[link] if link else [])
    return checks.run(p, inp, context.ctx(user).schema)


def test_checks_kinds_future_plans_and_ended_by(user, world):
    e = world
    p = checked(user, ProposedEvent(kind="Dinner", occurred_on="2026-11-26", participants=["a"]))
    assert (p.proposed_events[0].kind, p.proposed_events[0].status) == ("meal", "planned")
    q = checked(user, ProposedEvent(kind="concert", occurred_on="2026-10-01", participants=["a"]))
    assert (q.proposed_events[0].kind, q.proposed_events[0].suggested_kind) == ("other", "concert")
    assert "new_event_kind:concert" in q.flags
    lk = ProposedLink(from_ref=e["me"].id, type="works_at", to_ref=e["north"].id, evidence="my old job at Northwind",
                      confidence=0.95, ended_unknown=True)
    r = checked(user, link=lk, text="Dana from my old job at Northwind", ref="2026-08-22",
                cands=[e["me"], e["north"]])
    assert r.links[0].ended_by == "2026-08-22"


def test_a_plan_is_settled_by_a_later_message(user, world):
    e = world
    run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["claire"].id, "Claire")], proposed_events=[
        ProposedEvent(kind="visit", title="Thanksgiving visit", occurred_on="2026-11-26", status="planned",
                      participants=[e["me"].id, e["claire"].id])])
    [plan] = evs(user)
    assert plan.status == "planned"
    out = run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["claire"].id, "Claire")], proposed_events=[
        ProposedEvent(kind="meal", title="Thanksgiving dinner", occurred_on="2026-11-27",
                      participants=[e["me"].id, e["claire"].id])])
    [done] = evs(user)
    assert done.id == plan.id and done.status == "happened" and done.occurred_on == "2026-11-27"
    assert done.title == "Thanksgiving visit"
    # undo: the plan is back
    review.undo_proposal(user, out["proposal_id"])
    [back] = evs(user)
    assert back.status == "planned" and back.occurred_on == "2026-11-26"


def test_unrelated_or_distant_events_do_not_settle_a_plan(user, world):
    e = world
    run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["claire"].id, "Claire")], proposed_events=[
        ProposedEvent(kind="visit", occurred_on="2026-11-26", status="planned",
                      participants=[e["me"].id, e["claire"].id])])
    run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["dev"].id, "Dev")], proposed_events=[
        ProposedEvent(kind="encounter", occurred_on="2026-11-26", participants=[e["me"].id, e["dev"].id]),
        ProposedEvent(kind="encounter", occurred_on="2026-12-10", participants=[e["me"].id, e["dev"].id])])
    run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["claire"].id, "Claire")], proposed_events=[
        ProposedEvent(kind="visit", occurred_on="2026-12-20", participants=[e["me"].id, e["claire"].id])])
    assert [ev.status for ev in evs(user)] == ["planned", "happened", "happened", "happened"]
    cancel = run(user, entities=[m(e["me"].id, "Glen Thomas"), m(e["claire"].id, "Claire")], proposed_events=[
        ProposedEvent(kind="visit", occurred_on="2026-11-26", status="cancelled",
                      participants=[e["me"].id, e["claire"].id])])
    assert evs(user)[0].status == "cancelled" and len(evs(user)) == 4


def test_new_event_kinds_wait_for_approval(user, world):
    e = world
    run(user, entities=[m(e["me"].id, "Glen Thomas")], proposed_events=[
        ProposedEvent(kind="other", suggested_kind="concert", occurred_on="2026-10-01", participants=[e["me"].id])],
        flags=["new_event_kind:concert"])
    [sp] = [x for x in review.pending(user).proposals if x.kind == "schema"]
    assert "new_event_kind" in sp.flags
    r = review.confirm(user, sp.id)
    [ev] = evs(user)
    assert ev.kind == "concert" and "suggested_kind" not in ev.attributes and any("other → concert" in w for w in r.warnings)
