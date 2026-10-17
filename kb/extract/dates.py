"""Relative dates worked out by code (plan 4.4 check 7, D-030 item 3): the AI points at the words ("next Monday"),
code counts days from the message's reference date. Returns a partial date (YYYY, YYYY-MM or YYYY-MM-DD), or None
when the words are not a recognised relative expression (the AI's date is then kept).

  today · tomorrow · yesterday · the day after tomorrow · the day before yesterday
  this / next / last <weekday>          next = first one after the reference date; this = on or after; last = before
  this weekend · next weekend
  next / last week                      the Monday of that week
  this / next / last month · year
  in N days / weeks / months / years    N as digits or one … twelve; "a" = 1
  N days / weeks / months ago
  in <Month>                            the next such month (this month if it is the current one)"""
import calendar
import re
from datetime import date, timedelta

WEEKDAYS = {d.lower(): i for i, d in enumerate(calendar.day_name)}
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def _month(d: date, delta: int) -> str:
    m = d.month - 1 + delta
    return f"{d.year + m // 12:04d}-{m % 12 + 1:02d}"


def _n(word: str) -> int | None:
    return int(word) if word.isdigit() else NUMBERS.get(word)


def resolve(when_text: str | None, ref: date) -> str | None:
    if not when_text:
        return None
    w = " ".join(re.sub(r"[^\w\s]", " ", when_text.lower()).split())
    w = re.sub(r"^(on|from|starting|since|until|by|as of) ", "", w)
    if w in MONTHS:                                   # "from November" = in November
        w = f"in {w}"
    simple = {"today": 0, "tonight": 0, "tomorrow": 1, "yesterday": -1, "the day after tomorrow": 2,
              "day after tomorrow": 2, "the day before yesterday": -2}
    if w in simple:
        return (ref + timedelta(days=simple[w])).isoformat()
    m = re.fullmatch(r"(this|next|last|coming|this coming) (\w+)", w)
    if m and m.group(2) in WEEKDAYS:
        which, wd = m.group(1), WEEKDAYS[m.group(2)]
        ahead = (wd - ref.weekday()) % 7
        if which == "last":
            return (ref - timedelta(days=(ref.weekday() - wd) % 7 or 7)).isoformat()
        if which == "next" or which == "coming" or which == "this coming":
            return (ref + timedelta(days=ahead or 7)).isoformat()
        return (ref + timedelta(days=ahead)).isoformat()                  # this <weekday>: on or after
    if w in ("this weekend", "next weekend"):
        sat = ref + timedelta(days=(5 - ref.weekday()) % 7)
        if ref.weekday() == 6 and w == "this weekend":
            sat = ref
        return (sat + timedelta(days=7 if w == "next weekend" and ref.weekday() >= 5 else 0)).isoformat()
    if w in ("next week", "last week", "this week"):
        monday = ref - timedelta(days=ref.weekday())
        return (monday + timedelta(days={"next week": 7, "last week": -7, "this week": 0}[w])).isoformat()
    if w in ("this month", "next month", "last month"):
        return _month(ref, {"this month": 0, "next month": 1, "last month": -1}[w])
    if w in ("this year", "next year", "last year"):
        return f"{ref.year + {'this year': 0, 'next year': 1, 'last year': -1}[w]:04d}"
    m = re.fullmatch(r"in (\w+) (day|days|week|weeks|month|months|year|years)", w) or \
        re.fullmatch(r"(\w+) (day|days|week|weeks|month|months|year|years) ago", w)
    if m and _n(m.group(1)) is not None:
        n = _n(m.group(1)) * (-1 if w.endswith("ago") else 1)
        unit = m.group(2).rstrip("s")
        if unit == "day":
            return (ref + timedelta(days=n)).isoformat()
        if unit == "week":
            return (ref + timedelta(weeks=n)).isoformat()
        if unit == "month":
            return _month(ref, n)
        return f"{ref.year + n:04d}"
    m = re.fullmatch(r"(in|this|next) (\w+)", w)
    if m and m.group(2) in MONTHS:
        mo = MONTHS[m.group(2)]
        year = ref.year + (1 if mo < ref.month or (m.group(1) == "next" and mo == ref.month) else 0)
        return f"{year:04d}-{mo:02d}"
    return None


def month_only(when_text: str | None) -> bool:
    """'in July', 'this October' — a month whose year depends on tense, which only the reader can tell."""
    w = " ".join(re.sub(r"[^\w\s]", " ", (when_text or "").lower()).split())
    w = re.sub(r"^(on|from|starting|since|until|by|as of) ", "", w)
    m = re.fullmatch(r"(in|this) (\w+)", w)
    return bool(m and m.group(2) in MONTHS) or w in MONTHS


def date_start(value: str | None) -> date | None:
    """The first day of a partial date (2026 → 2026-01-01), or None."""
    if not valid_partial(value):
        return None
    parts = [int(x) for x in value.split("-")] + [1, 1]
    return date(parts[0], parts[1], parts[2])


def valid_partial(value: str | None) -> bool:
    """YYYY, YYYY-MM or YYYY-MM-DD that exists on the calendar."""
    if not value:
        return False
    try:
        parts = [int(x) for x in value.split("-")]
        if len(parts) == 1:
            return 1 <= parts[0] <= 9999
        if len(parts) == 2:
            return 1 <= parts[1] <= 12
        date(*parts)
        return True
    except (ValueError, TypeError):
        return False
