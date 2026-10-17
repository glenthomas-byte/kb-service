"""Recurring schedules (plan 7.3, D-033 item 2): records in knowledge/records/series/ (git), one per schedule;
dates projected from the rule when asked. A change ends the old schedule (valid_to, replaced_by) and starts a new
one — history is kept."""
from datetime import date

from kb.extract.dates import date_start, valid_partial
from kb.retrieve import query_plan as qp
from kb.schema.models import Series
from kb.store import files
from kb.timeline import rules


def all_series(kp) -> list[Series]:
    d = kp.record_dir("series")
    return sorted((files.read_json(p, Series) for p in d.glob("*.json")), key=lambda s: (s.title, s.id)) \
        if d.exists() else []


def involving(kp, ids: set[str], include_ended: bool = False) -> list[Series]:
    return [s for s in all_series(kp) if s.status == "active" and (include_ended or not s.valid_to)
            and (ids & set(s.participants) or s.context_id in ids or s.place_id in ids)]


def _bounds(s: Series) -> tuple[date | None, date | None]:
    start = date_start(s.valid_from) if valid_partial(s.valid_from) else None
    end = date.fromisoformat(qp.date_bounds(s.valid_to)[1]) if s.valid_to and valid_partial(s.valid_to) else None
    return start, end


def dates(s: Series, since: date, until: date) -> list[date]:
    start, end = _bounds(s)
    return rules.occurrences(rules.parse(s.rule), since, until, start, end)


def next_date(s: Series, after: date) -> date | None:
    start, end = _bounds(s)
    return rules.next_after(rules.parse(s.rule), after, start, end)
