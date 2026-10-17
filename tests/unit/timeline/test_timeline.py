"""Phase 7 step 4: the timeline tool and timeline questions (plan 7.5)."""
from datetime import timedelta

import pytest

from kb import timeutil
from kb.ids import uuid7
from kb.retrieve import answers
from kb.retrieve import retrieve as rmod
from kb.schema.models import Series
from kb.services import context
from kb.store.commit import commit
from kb.timeline.timeline import timeline
from tests.conftest import NOW, cs, ent, event

TODAY = timeutil.local_date(timeutil.now_utc())
iso = lambda days: (TODAY + timedelta(days=days)).isoformat()


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "dev": ent("person", "Dev"),
         "claire": ent("person", "Claire"), "club": ent("group", "Book club")}
    evs = [event(iso(-20), e["me"], e["dev"], kind="encounter", title="basketball"),
           event(iso(-6), e["me"], e["dev"], kind="meal", title="lunch"),
           event(iso(-3), e["me"], e["claire"], kind="visit", status="planned", title="weekend visit"),   # passed
           event(iso(30), e["me"], e["claire"], kind="visit", status="planned", title="Thanksgiving"),
           event(iso(10), e["me"], e["dev"], kind="call", status="cancelled")]
    sr = Series(id=uuid7(), title="Book club", kind="meeting", rule="monthly: 2nd thu 19:00",
                participants=[e["me"].id], context_id=e["club"].id, created_at=NOW)
    commit(cs(entities_upsert=list(e.values()), events_append=evs, series_upsert=[sr]), embedder=emb)
    return e


def test_timeline_for_a_person(user, world):
    t = timeline(user, entity="Dev")
    assert [(x.kind, x.status) for x in t.items] == [("encounter", "happened"), ("meal", "happened"),
                                                     ("call", "cancelled")]
    assert t.counts == {"encounter": 1, "meal": 1} and t.last_happened == iso(-6)
    meals = timeline(user, entity="Dev", kinds=["lunch"])                  # synonym
    assert [x.title for x in meals.items] == ["lunch"]


def test_plans_past_plans_and_schedules(user, world):
    t = timeline(user, entity="Claire")
    [past, ahead] = t.items
    assert past.past_plan and not ahead.past_plan and t.next_planned == iso(30)
    club = timeline(user, entity="Book club", since=TODAY.isoformat(), until=iso(70))
    assert club.items and all(x.status == "scheduled" and x.at == "19:00" for x in club.items)
    assert all(timeutil.sort_key(x.date) >= timeutil.sort_key(TODAY.isoformat()) for x in club.items)


def test_questions_get_events_and_schedules(user, world):
    m = rmod.retrieve(user, {"question": "What's coming up with Claire?", "mentions": [{"text": "Claire"}]})
    by_title = {x.title: x for x in m.encounters}
    assert by_title["weekend visit"].past_plan and by_title["Thanksgiving"].status == "planned"
    out = answers.record_answer(user, m.material_id, "Thanksgiving visit (planned).",
                                [by_title["Thanksgiving"].id, by_title["weekend visit"].id], 0.9)
    assert any("not happened yet" in c for c in out.caveats) and any("not confirmed" in c for c in out.caveats)
    club = rmod.retrieve(user, {"question": "When is the next book club?", "mentions": [{"text": "Book club"}]})
    [s] = club.schedules
    assert s.rule == "monthly: 2nd thu 19:00" and s.next_dates and s.id in club.citable()
    meals = rmod.retrieve(user, {"question": "How often did I have lunch with Dev?",
                                 "mentions": [{"text": "me"}, {"text": "Dev"}], "constraints": {"event_kinds": ["lunch"]}})
    assert [x.kind for x in meals.encounters] == ["meal"]
