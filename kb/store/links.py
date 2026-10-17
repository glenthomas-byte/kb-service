"""Link helpers (plan 1.1.3). Partial dates compare through kb.timeutil (D-009)."""
from datetime import date, datetime

from kb import timeutil
from kb.schema.models import Link, Provenance, Status


def is_current(link: Link, at: date | datetime | None = None) -> bool:
    """True if the link was valid at `at` (default today) and has not been retracted or expired."""
    if link.status == Status.retracted or link.expired_at is not None:
        return False
    day = timeutil.as_date(at) or timeutil.now_utc().date()
    if link.valid_from and timeutil.period_start(link.valid_from) > day:
        return False
    if link.valid_to and timeutil.period_end(link.valid_to) < day:
        return False
    if link.ended_by and timeutil.period_start(link.ended_by) <= day:      # ended at the latest by then
        return False
    return True


def is_believed(link: Link, as_of: datetime) -> bool:
    """What the system believed at `as_of`: recorded by then and not yet expired."""
    as_of = timeutil.to_utc(as_of)
    if timeutil.to_utc(link.recorded_at) > as_of:
        return False
    return link.expired_at is None or as_of < timeutil.to_utc(link.expired_at)


def close(link: Link, valid_to: str, by: Provenance) -> Link:
    return link.model_copy(update={"valid_to": valid_to, "provenance": [*link.provenance, by]})


def retract(link: Link, expired_at: datetime, by: Provenance) -> Link:
    return link.model_copy(update={"status": Status.retracted, "expired_at": expired_at,
                                   "provenance": [*link.provenance, by]})


def dispute(link: Link, by: Provenance) -> Link:
    return link.model_copy(update={"status": Status.disputed, "provenance": [*link.provenance, by]})
