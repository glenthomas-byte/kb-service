"""Phase 5 step 3: gather facts, each kept or excluded with a reason (plan 5.4)."""
from datetime import datetime, timezone

import pytest

from kb.retrieve import query_plan as qp
from kb.retrieve.gather import gather
from kb.retrieve.resolve import resolve
from kb.schema.models import Status
from kb.services import context
from kb.store.commit import commit
from tests.conftest import cs, ent, event, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "dev": ent("person", "Dev"),
         "freight": ent("organization", "Freight Co"), "rail": ent("organization", "Rail Co"),
         "league": ent("group", "Tuesday league"), "acme": ent("organization", "Acme"),
         "maya": ent("person", "Maya"), "priya": ent("person", "Priya")}
    ls = [link(e["dev"], "works_at", e["freight"], valid_from="2024-01", valid_to="2026-07"),
          link(e["dev"], "works_at", e["rail"], valid_from="2026-07"),
          link(e["dev"], "member_of", e["league"]),
          link(e["dev"], "works_at", e["acme"], status=Status.retracted,
               expired_at=datetime(2026, 9, 1, tzinfo=timezone.utc)),
          link(e["dev"], "related_to", e["maya"], status=Status.proposed, attributes={"relation": "daughter"}),
          link(e["me"], "member_of", e["league"]), link(e["me"], "works_at", e["acme"]),
          link(e["priya"], "works_at", e["acme"])]
    evs = [event("2026-08-11", e["me"], e["dev"], context_id=e["league"].id),
           event("2026-08-20", e["me"], e["priya"]), event("2025-03-02", e["me"], e["dev"])]
    commit(cs(entities_upsert=list(e.values()), links_upsert=ls, events_append=evs), embedder=emb)
    return e


def run(user, **raw):
    p, _ = qp.normalize({"question": "q", **raw}, context.ctx(user).schema)
    return gather(user, p, resolve(user, p))


DEV = [{"text": "Dev", "type": "person"}]
JOB = {"what": "employer", "relation": "works_at"}


def texts(g):
    return [f.text.split(" (")[0].split(" 20")[0] for f in g.facts]


def test_period_counts_what_could_have_been_true(user, world):
    june = run(user, mentions=DEV, ask=JOB, constraints={"time": {"from": "2026-06", "to": "2026-06"}})
    assert texts(june) == ["Dev works_at Freight Co"]
    assert june.excluded_facts == {"outside the period": 1, "not works_at": 2, "never true (retracted)": 1}
    july = run(user, mentions=DEV, ask=JOB, constraints={"time": {"from": "2026-07", "to": "2026-07"}})
    assert sorted(texts(july)) == ["Dev works_at Freight Co", "Dev works_at Rail Co"]   # the month of the change


def test_status_and_as_of(user, world):
    now = run(user, mentions=DEV, ask=JOB, constraints={"status": "current"})
    assert texts(now) == ["Dev works_at Rail Co"] and now.excluded_facts["ended (asked for current)"] == 1
    before = run(user, mentions=DEV, ask=JOB, constraints={"as_of": "2025-06-01"})   # what memory knew then
    assert before.facts == [] and before.excluded_facts["not yet known on 2025-06-01"] == 4   # fallback too
    later = run(user, mentions=DEV, ask=JOB, constraints={"as_of": "2026-12-01"})
    assert texts(later) == ["Dev works_at Rail Co"] and later.excluded_facts["not true on 2026-12-01"] == 1
    ended = run(user, mentions=DEV, ask=JOB, constraints={"status": "ended"})
    assert [f.ended for f in ended.facts] == [True]


def test_claims_are_kept_and_marked_and_relation_falls_back(user, world):
    g = run(user, mentions=DEV, ask={"what": "his kids", "relation": "related_to"})
    [f] = g.facts
    assert f.status == "unconfirmed" and f.text.endswith("[unconfirmed]")
    none = run(user, mentions=DEV, ask={"what": "x", "relation": "lives_in"})
    assert "no 'lives_in' facts" in none.notes[0] and len(none.facts) == 4    # any relation instead


def test_me_only_where_it_meets_the_question_and_encounters(user, world):
    g = run(user, mentions=[{"text": "me"}, *DEV])
    assert "Glen Thomas works_at Acme" not in texts(g)                  # my job is not about Dev
    assert [e.occurred_on for e in g.encounters] == ["2025-03-02", "2026-08-11"]   # not the one with Priya
    alone = run(user, mentions=[{"text": "me"}], ask=JOB)
    assert texts(alone) == ["Glen Thomas works_at Acme"]


def test_context_things_only_touch_the_subject(user, world):
    g = run(user, mentions=[{"text": "Acme", "type": "organization", "role": "subject"}],
            ask={"what": "who works there", "relation": "works_at", "target_type": "person"})
    assert sorted(texts(g)) == ["Glen Thomas works_at Acme", "Priya works_at Acme"]
    assert {t.name for t in g.things} >= {"Acme", "Priya", "Glen Thomas"}
    wide = gather(user, qp.normalize({"question": "q", "mentions": DEV, "ask": JOB,
                                      "constraints": {"status": "current"}}, context.ctx(user).schema)[0],
                  resolve(user, qp.normalize({"question": "q", "mentions": DEV}, context.ctx(user).schema)[0]),
                  wide=True)
    assert len(wide.facts) == 4                                         # no filters except retracted
