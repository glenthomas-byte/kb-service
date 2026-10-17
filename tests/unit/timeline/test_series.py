"""Phase 7 step 3: recurring schedules — the rule language, projected dates, extraction, replacement (D-033)."""
from datetime import date

import pytest

from kb.services import context, misc, review
from kb.services import tasks as task_svc
from kb.store.commit import CommitValidationError, commit
from kb.store.layout import KnowledgePaths
from kb.timeline import rules as R
from kb.timeline import series as S
from tests.conftest import cs, ent

D = date


def test_rules_and_dates():
    assert R.occurrences(R.parse("monthly: 2nd thu"), D(2026, 10, 1), D(2027, 1, 31)) == \
        [D(2026, 10, 8), D(2026, 11, 12), D(2026, 12, 10), D(2027, 1, 14)]
    assert R.occurrences(R.parse("monthly: last fri"), D(2026, 10, 1), D(2026, 11, 30)) == [D(2026, 10, 30),
                                                                                         D(2026, 11, 27)]
    assert R.occurrences(R.parse("monthly: day 31"), D(2027, 2, 1), D(2027, 2, 28)) == [D(2027, 2, 28)]
    assert R.occurrences(R.parse("yearly: 02-29"), D(2027, 1, 1), D(2028, 12, 31)) == [D(2027, 2, 28), D(2028, 2, 29)]
    two = R.parse("every 2 weeks: sat 07:00")
    assert R.occurrences(two, D(2026, 10, 1), D(2026, 10, 31), start=D(2026, 10, 3)) == [D(2026, 10, 3),
                                                                                        D(2026, 10, 17), D(2026, 10, 31)]
    assert R.parse("Weekly: Tue, Thu 7:05").text() == "weekly: tue,thu 07:05"
    assert R.next_after(R.parse("weekly: tue"), D(2026, 10, 17), end=D(2026, 10, 19)) is None   # ended
    for bad in ("monthly: 5th mon", "weekly: funday", "yearly: 02-30", "every 9 weeks: mon", "sometimes", "daily 25:00"):
        with pytest.raises(R.RuleError):
            R.parse(bad)


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "club": ent("group", "Book club"),
         "lena": ent("person", "Lena")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _extract(user, text, series):
    out = misc.capture(user, text)
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "schedule", "domain": "personal",
                      "mentions": [], "priority": "normal", "reason": "x"}]}
    [x] = task_svc.submit_task(user, t.id, tri).follow_up_tasks
    res = {"entities": [], "links": [], "invalidations": [], "events": [], "no_facts_reason": None,
           "series": series(x)}
    task_svc.submit_task(user, x.id, res)
    return x


def test_schedules_from_messages_and_changes(user, world):
    e = world
    kp = KnowledgePaths.for_user(user)
    _extract(user, "Book club meets the first Thursday of the month at Lena's, 7pm.", lambda x: [
        {"title": "Book club", "kind": "meeting", "rule": "Monthly: 1st Thu 19:00", "participants": [e["me"].id],
         "context_ref": e["club"].id, "place_ref": e["lena"].id, "evidence": "first Thursday of the month"}])
    [first] = S.all_series(kp)
    assert first.rule == "monthly: 1st thu 19:00" and first.context_id == e["club"].id
    assert S.next_date(first, D(2026, 10, 17)) == D(2026, 11, 5)
    x = _extract(user, "Book club is moving to the second Thursday from November.", lambda x: [
        {"title": "Book club", "kind": "meeting", "rule": "monthly: 2nd thu 19:00", "participants": [e["me"].id],
         "context_ref": e["club"].id, "when_text": "from November",
         "evidence": "moving to the second Thursday from November",
         "replaces": next(s["series_id"] for c in x.input["candidates"] for s in c.get("schedules", []))}])
    old, new = sorted(S.all_series(kp), key=lambda s: s.rule)
    assert (old.rule, old.valid_to, old.replaced_by) == ("monthly: 1st thu 19:00", "2026-11", new.id)
    assert (new.rule, new.valid_from) == ("monthly: 2nd thu 19:00", "2026-11")
    assert S.dates(new, D(2026, 10, 1), D(2026, 12, 31)) == [D(2026, 11, 12), D(2026, 12, 10)]
    assert S.dates(old, D(2026, 10, 1), D(2026, 12, 31)) == [D(2026, 10, 1), D(2026, 11, 5)]   # history kept
    assert [s.id for s in S.involving(kp, {e["club"].id})] == [new.id]


def test_bad_schedules_are_dropped_and_undo_restores(user, world, emb):
    e = world
    kp = KnowledgePaths.for_user(user)
    _extract(user, "Book club meets the first Thursday.", lambda x: [
        {"title": "Book club", "kind": "meeting", "rule": "monthly: 1st thu", "participants": [e["me"].id],
         "context_ref": e["club"].id, "evidence": "meets the first Thursday"},
        {"title": "Chess", "kind": "game", "rule": "whenever we feel like it", "participants": [e["me"].id],
         "evidence": "meets the first Thursday"}])
    assert [s.title for s in S.all_series(kp)] == ["Book club"]
    p = [x for x in review._all_proposals(context.ctx(user)) if x.status == "auto_applied"][-1]
    assert any(n.rule == "bad_rule" for n in p.notes)
    review.undo_proposal(user, p.id)
    assert [s.status for s in S.all_series(kp)] == ["withdrawn"] and S.involving(kp, {e["club"].id}) == []
    with pytest.raises(CommitValidationError, match="not a schedule rule"):
        from kb.ids import uuid7
        from kb.schema.models import Series
        from tests.conftest import NOW
        commit(cs(series_upsert=[Series(id=uuid7(), title="x", kind="meeting", rule="often", created_at=NOW)]),
               embedder=emb)
