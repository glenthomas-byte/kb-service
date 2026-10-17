"""Schedule rules (plan 7.3, D-033 item 2): one small language, parsed strictly; dates are worked out on demand.

  daily [HH:MM]
  weekly: tue[,thu] [HH:MM]
  every 2 weeks: tue [HH:MM]                 counted from the schedule's start
  monthly: 2nd thu [HH:MM]                   1st … 4th, last
  monthly: day 15 [HH:MM]                    a day past the month's end → its last day
  yearly: 03-14 [HH:MM]                      birthdays, anniversaries (29 Feb → 28 Feb in other years)"""
import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

DAYS = {d[:3].lower(): i for i, d in enumerate(calendar.day_name)}
ORD = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3, "4th": 4, "fourth": 4, "last": -1}
MAX_OCCURRENCES = 500


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    freq: str                        # daily | weekly | monthly_nth | monthly_day | yearly
    weekdays: tuple[int, ...] = ()
    interval: int = 1                # weeks between occurrences (weekly)
    nth: int = 0                     # monthly_nth: 1..4 or -1 (last)
    day: int = 0                     # monthly_day: 1..31
    month: int = 0                   # yearly
    at: str | None = None            # "HH:MM"

    def text(self) -> str:
        wd = lambda: ",".join(calendar.day_abbr[d].lower() for d in self.weekdays)
        if self.freq == "daily":
            t = "daily"
        elif self.freq == "weekly":
            t = ("weekly: " if self.interval == 1 else f"every {self.interval} weeks: ") + wd()
        elif self.freq == "monthly_nth":
            t = f"monthly: {'last' if self.nth == -1 else ['1st', '2nd', '3rd', '4th'][self.nth - 1]} {wd()}"
        elif self.freq == "monthly_day":
            t = f"monthly: day {self.day}"
        else:
            t = f"yearly: {self.month:02d}-{self.day:02d}"
        return t + (f" {self.at}" if self.at else "")


def parse(rule: str) -> Rule:
    s = " ".join(rule.strip().lower().split())
    at = None
    m = re.search(r"\s(\d{1,2}):(\d{2})$", s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            raise RuleError(f"{rule!r}: {m.group(0).strip()} is not a time")
        at, s = f"{h:02d}:{mi:02d}", s[:m.start()].strip()

    def days(txt: str) -> tuple[int, ...]:
        out = []
        for d in re.split(r"[,\s]+", txt.strip()):
            if d[:3] not in DAYS:
                raise RuleError(f"{rule!r}: {d!r} is not a weekday")
            out.append(DAYS[d[:3]])
        return tuple(sorted(set(out)))

    if s == "daily":
        return Rule("daily", at=at)
    m = re.fullmatch(r"weekly:\s*(.+)", s)
    if m:
        return Rule("weekly", weekdays=days(m.group(1)), at=at)
    m = re.fullmatch(r"every (\d+) weeks:\s*(.+)", s)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 8:
            raise RuleError(f"{rule!r}: every 1–8 weeks")
        return Rule("weekly", weekdays=days(m.group(2)), interval=n, at=at)
    m = re.fullmatch(r"monthly:\s*day (\d{1,2})", s)
    if m:
        d = int(m.group(1))
        if not 1 <= d <= 31:
            raise RuleError(f"{rule!r}: day 1–31")
        return Rule("monthly_day", day=d, at=at)
    m = re.fullmatch(r"monthly:\s*(\w+) (\w+)", s)
    if m and m.group(1) in ORD:
        return Rule("monthly_nth", nth=ORD[m.group(1)], weekdays=days(m.group(2))[:1], at=at)
    m = re.fullmatch(r"yearly:\s*(\d{2})-(\d{2})", s)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        try:
            date(2024, mo, d)                                  # a leap year accepts 02-29
        except ValueError:
            raise RuleError(f"{rule!r}: {mo:02d}-{d:02d} is not a date") from None
        return Rule("yearly", month=mo, day=d, at=at)
    raise RuleError(f"{rule!r} is not a schedule rule (daily · weekly: tue 19:00 · every 2 weeks: tue · "
                    "monthly: 2nd thu · monthly: day 15 · yearly: 03-14)")


def _nth_weekday(y: int, m: int, wd: int, nth: int) -> date | None:
    days = [date(y, m, d) for d in range(1, calendar.monthrange(y, m)[1] + 1) if date(y, m, d).weekday() == wd]
    if nth == -1:
        return days[-1]
    return days[nth - 1] if nth <= len(days) else None


def occurrences(r: Rule, since: date, until: date, start: date | None = None, end: date | None = None) -> list[date]:
    """The dates in [since, until] (inclusive), limited to the schedule's [start, end]."""
    lo = max(since, start) if start else since
    hi = min(until, end) if end else until
    out: list[date] = []
    if lo > hi:
        return out
    if r.freq in ("daily", "weekly"):
        anchor = start or lo
        d = lo
        while d <= hi and len(out) < MAX_OCCURRENCES:
            if r.freq == "daily" or (d.weekday() in r.weekdays and
                                     ((d - anchor).days // 7) % r.interval == 0):
                out.append(d)
            d += timedelta(days=1)
        return out
    y, m = lo.year, lo.month
    while (y, m) <= (hi.year, hi.month) and len(out) < MAX_OCCURRENCES:
        if r.freq == "monthly_nth":
            d = _nth_weekday(y, m, r.weekdays[0], r.nth)
        elif r.freq == "monthly_day":
            d = date(y, m, min(r.day, calendar.monthrange(y, m)[1]))
        else:
            d = None
            if m == r.month:
                d = date(y, m, min(r.day, calendar.monthrange(y, m)[1]))
        if d is not None and lo <= d <= hi:
            out.append(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def next_after(r: Rule, day: date, start: date | None = None, end: date | None = None) -> date | None:
    """The first occurrence after `day` (within two years)."""
    found = occurrences(r, day + timedelta(days=1), day + timedelta(days=740), start, end)
    return found[0] if found else None
