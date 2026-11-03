"""Time helpers. All partial-date comparisons go through period_start / period_end (D-009)."""
import calendar
import re
from datetime import date, datetime, timezone

PARTIAL_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")


_shift = None                                   # set by shifted(): quality replays run "as of" a set's date


def now_utc() -> datetime:
    real = datetime.now(timezone.utc)
    return real + _shift if _shift is not None else real


class shifted:
    """`with shifted(moment):` the clock reads `moment` on entry and keeps running from there (Phase 9 replays:
    relative dates, "today" and leases behave as they did on the day the set was written)."""

    def __init__(self, moment: datetime):
        self.moment = to_utc(moment)

    def __enter__(self):
        global _shift
        self.before = _shift
        _shift = self.moment - datetime.now(timezone.utc)
        return self

    def __exit__(self, *exc):
        global _shift
        _shift = self.before


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return dt.astimezone(timezone.utc)


def local_date(dt: datetime, tz_name: str | None = None) -> date:
    """The calendar day `dt` falls on where the user is (config time.timezone, IANA name; default: this computer's
    timezone). "Today" in a note written at 7 pm in Denver is that day, not the next day in UTC."""
    if dt.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    if tz_name is None:
        from kb import config
        tz_name = config.get("time", "timezone", default=None)
    if tz_name:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo(tz_name)).date()
    return dt.astimezone().date()                  # the computer's local timezone


def iso(dt: datetime) -> str:
    return to_utc(dt).isoformat().replace("+00:00", "Z")


def parse(value: str) -> datetime:
    """An ISO timestamp as written by `iso` (or with an offset), timezone-aware."""
    return to_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _parts(value: str) -> tuple[int, int | None, int | None]:
    m = PARTIAL_DATE.match(value)
    if not m:
        raise ValueError(f"not a partial date: {value!r}")
    y, mo, d = m.groups()
    return int(y), int(mo) if mo else None, int(d) if d else None


def precision(value: str) -> int:
    """1 = year, 2 = year-month, 3 = full date."""
    _, mo, d = _parts(value)
    return 3 if d else 2 if mo else 1


def period_start(value: str) -> date:
    """'2026' → 2026-01-01; '2026-06' → 2026-06-01; '2026-06-03' → itself."""
    y, mo, d = _parts(value)
    return date(y, mo or 1, d or 1)


def period_end(value: str) -> date:
    """'2026' → 2026-12-31; '2026-06' → 2026-06-30; '2026-06-03' → itself."""
    y, mo, d = _parts(value)
    if d:
        return date(y, mo, d)
    if mo:
        return date(y, mo, calendar.monthrange(y, mo)[1])
    return date(y, 12, 31)


def sort_key(value: str) -> tuple[date, int]:
    """Order partial dates by start, less precise first."""
    return period_start(value), precision(value)


def as_date(value: date | datetime | str | None) -> date | None:
    if value is None or isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return to_utc(value).date()
    return period_start(value)
