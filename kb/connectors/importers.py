"""File importers (Phase 8, plan A.8): exports dropped in imports/<user>/ — the same shapes as the push tools
(kb.connectors.structured), so both paths store the same messages.

  mbox         an email export (Gmail Takeout, Apple Mail, Thunderbird): one message per email
  ics          a calendar export: one message + timeline event per event; recurring events are expanded from two
               years back to 90 days ahead (moved and cancelled instances honoured)
  transcript   a call transcript (.vtt / .srt from Zoom, or .txt "Name: text" lines): one call; its date from the
               file name (2026-10-30 or 2026-10-30 14.05) or else the file's time
  vcard        contacts (.vcf): an import proposal per contact

scope = a file in the user's import folder; cursor = "<done>/<total>" records, so a backfill continues where it
stopped (each run takes PAGE records; the sweep runs them on the schedule in content/connectors.json)."""
import email
import email.policy
import email.utils
import hashlib
import mailbox
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kb import timeutil
from kb.connectors import base, structured
from kb.connectors.file import folder
from kb.schema.models import Participant
from kb.services.errors import KbError

PAGE = 200
EXPAND_BACK = timedelta(days=730)
EXPAND_AHEAD = timedelta(days=90)
INSTANCES_MAX = 400                         # per recurring event


def _file(user_id: str, scope: str, suffixes: tuple[str, ...]) -> Path:
    d = folder(user_id)
    p = (d / scope).resolve()
    if p.parent != d or not p.is_file():
        raise KbError("validation", f"{scope!r} is not a file in your import folder", f"put the file in {d}")
    if p.suffix.lower() not in suffixes:
        raise KbError("validation", f"{scope}: expected {' or '.join(suffixes)}")
    return p


def _start(cursor: str | None) -> int:
    return int((cursor or "0").split("/")[0])


class _Importer:
    name = ""
    kind = ""
    suffixes: tuple[str, ...] = ()

    def records(self, p: Path) -> list:
        raise NotImplementedError

    def pull(self, user_id: str, scope: str, cursor: str | None):
        recs = self.records(_file(user_id, scope, self.suffixes))
        start = _start(cursor)
        page = recs[start:start + PAGE]
        groups = [self.items(r) for r in page]
        items = [it for g in groups for it in g]
        nxt = f"{start + len(page)}/{len(recs)}"
        return items, nxt, (lambda stored: structured.after(user_id, self.kind, page, groups, stored))

    def items(self, r) -> list:
        return {"email": structured.email_items, "calendar": structured.calendar_items,
                "transcript": structured.transcript_items, "contacts": structured.contact_items}[self.kind](r)


# ---------------------------------------------------------------- email
def _addr(values) -> list[Participant]:
    return [Participant(name=n or None, email=a or None) for n, a in email.utils.getaddresses(values or [])
            if n or a]


def _text_of(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, UnicodeError):
        text = part.get_payload(decode=True).decode("utf-8", "ignore") if part.get_payload(decode=True) else ""
    if part.get_content_type() == "text/html":
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_email(raw: bytes) -> structured.EmailMessage | None:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    senders = _addr(msg.get_all("From"))
    if not senders:
        return None
    try:
        when = email.utils.parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
    except (TypeError, ValueError):
        when = None
    when = (when if when and when.tzinfo else (when or datetime.now(timezone.utc)).replace(tzinfo=timezone.utc))
    mid = (msg["Message-ID"] or "").strip() or "sha256:" + hashlib.sha256(raw).hexdigest()[:32]
    refs = (msg["References"] or "").split()
    thread = (msg["X-GM-THRID"] or "").strip() or (refs[0] if refs else (msg["In-Reply-To"] or "").strip() or mid)
    atts = []
    for a in msg.iter_attachments():
        data = a.get_payload(decode=True) or b""
        atts.append(structured.Attachment(name=(a.get_filename() or "attachment")[:300],
                                          mime_type=a.get_content_type(), size=len(data),
                                          hash=hashlib.sha256(data).hexdigest()))
    return structured.EmailMessage(message_id=mid[:300], thread_id=thread and thread[:300],
                                   subject=str(msg["Subject"] or "")[:1000], sender=senders[0],
                                   to=_addr(msg.get_all("To"))[:200], cc=_addr(msg.get_all("Cc"))[:200], date=when,
                                   text=_text_of(msg)[:200_000], attachments=atts[:100])


class MboxImporter(_Importer):
    name, kind, suffixes = "mbox", "email", (".mbox", ".mbx")

    def records(self, p: Path) -> list:
        box = mailbox.mbox(str(p), create=False)
        try:
            out = [m for m in (parse_email(box.get_bytes(k)) for k in box.keys()) if m]
        finally:
            box.close()
        return sorted(out, key=lambda m: m.date)


# ---------------------------------------------------------------- calendar (.ics)
def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _prop(line: str) -> tuple[str, dict, str]:
    head, _, value = line.partition(":")
    name, *params = re.split(r";(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", head)
    ps = {}
    for x in params:
        k, _, v = x.partition("=")
        ps[k.upper()] = v.strip('"')
    return name.upper(), ps, value


def _unescape(v: str) -> str:
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _when(value: str, params: dict) -> datetime | date:
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        return date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    dt = datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.replace(tzinfo=ZoneInfo(params["TZID"])) if params.get("TZID") else dt.astimezone()
    except (ZoneInfoNotFoundError, KeyError):
        return dt.astimezone()


def _person(value: str, params: dict) -> structured.Attendee:
    mail = re.sub(r"^mailto:", "", value.strip(), flags=re.I) or None
    return structured.Attendee(name=params.get("CN") or None, email=mail if mail and "@" in mail else None,
                               handle=None if (params.get("CN") or (mail and "@" in mail)) else (mail or "unknown"),
                               response=(params.get("PARTSTAT") or "").lower() or None)


def parse_ics(text: str, now: datetime | None = None) -> list[structured.CalendarEvent]:
    from dateutil.rrule import rrulestr
    now = now or timeutil.now_utc()
    raw: list[dict] = []
    cur = None
    for line in _unfold(text):
        name, params, value = _prop(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            cur = {"attendees": [], "exdates": []}
        elif name == "END" and value.upper() == "VEVENT" and cur is not None:
            raw.append(cur)
            cur = None
        elif cur is not None:
            if name == "ATTENDEE":
                cur["attendees"].append(_person(value, params))
            elif name == "ORGANIZER":
                cur["organizer"] = _person(value, params)
            elif name == "EXDATE":
                cur["exdates"] += [_when(v, params) for v in value.split(",")]
            elif name in ("DTSTART", "DTEND", "RECURRENCE-ID"):
                cur[name] = _when(value, params)
            else:
                cur[name] = _unescape(value)
    overrides = {(r["UID"], _key(r["RECURRENCE-ID"])) for r in raw if "RECURRENCE-ID" in r and "UID" in r}
    out = []
    for r in raw:
        if "UID" not in r or "DTSTART" not in r:
            continue
        start, end = r["DTSTART"], r.get("DTEND")
        span = (end - start) if end is not None else None
        base_ev = dict(title=r.get("SUMMARY", "")[:500], all_day=not isinstance(start, datetime),
                       location=(r.get("LOCATION") or None) and r["LOCATION"][:500],
                       organizer=Participant(name=r["organizer"].name, email=r["organizer"].email,
                                             handle=r["organizer"].handle) if r.get("organizer") else None,
                       attendees=r["attendees"][:500], description=(r.get("DESCRIPTION") or None) and
                       r["DESCRIPTION"][:20_000], status=(r.get("STATUS") or "confirmed").lower())
        if "RECURRENCE-ID" in r:                                    # one moved / changed instance
            out.append(structured.CalendarEvent(uid=f"{r['UID']}/{_key(r['RECURRENCE-ID'])}", start=start, end=end,
                                                **base_ev))
        elif "RRULE" in r:
            lo, hi = now - EXPAND_BACK, now + EXPAND_AHEAD
            dts = start if isinstance(start, datetime) else datetime(start.year, start.month, start.day)
            rule = rrulestr(r["RRULE"], dtstart=dts)
            ex = {_key(x) for x in r["exdates"]}
            n = 0
            for occ in rule:
                cmp = occ if occ.tzinfo else occ.replace(tzinfo=timezone.utc)
                if cmp > hi or n >= INSTANCES_MAX:
                    break
                if cmp < lo:
                    continue
                inst = occ if isinstance(start, datetime) else occ.date()
                k = _key(inst)
                if k in ex or (r["UID"], k) in overrides:
                    continue
                out.append(structured.CalendarEvent(uid=f"{r['UID']}/{k}", start=inst,
                                                    end=inst + span if span is not None else None, **base_ev))
                n += 1
        else:
            out.append(structured.CalendarEvent(uid=r["UID"], start=start, end=end, **base_ev))
    return sorted(out, key=lambda e: structured._day(e.start))


def _key(v) -> str:
    return v.strftime("%Y%m%dT%H%M%S") if isinstance(v, datetime) else v.strftime("%Y%m%d")


class IcsImporter(_Importer):
    name, kind, suffixes = "ics", "calendar", (".ics",)

    def records(self, p: Path) -> list:
        return parse_ics(p.read_text(encoding="utf-8", errors="replace"))


# ---------------------------------------------------------------- call transcripts
_CUE_TIME = re.compile(r"^(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s+-->\s+")
_SPEAKER = re.compile(r"^([^:\n]{1,80}):\s+(.+)$")
_FILE_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[ _T](\d{2})[.:h]?(\d{2}))?")


def parse_transcript(text: str, name: str, mtime: float) -> structured.CallTranscript:
    utt: list[structured.Utterance] = []
    at = None
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line == "WEBVTT" or line.isdigit() or line.startswith("NOTE"):
            continue
        if _CUE_TIME.match(line):
            at = line.split()[0].split(".")[0].split(",")[0]
            continue
        m = _SPEAKER.match(line)
        if m:
            utt.append(structured.Utterance(speaker=m.group(1).strip(), text=m.group(2).strip()[:20_000], at=at))
        elif utt:
            utt[-1].text = (utt[-1].text + " " + line)[:20_000]
        else:
            utt.append(structured.Utterance(speaker="unknown", text=line[:20_000], at=at))
    if not utt:
        raise KbError("validation", f"{name}: no lines of speech found", "expected .vtt / .srt cues or 'Name: text' lines")
    stem = Path(name).stem
    d = _FILE_DATE.search(stem)
    when = (datetime(int(d.group(1)), int(d.group(2)), int(d.group(3)), int(d.group(4) or 0), int(d.group(5) or 0))
            .astimezone() if d else datetime.fromtimestamp(mtime).astimezone())
    title = re.sub(r"\s+", " ", _FILE_DATE.sub("", stem).replace("_", " ")).strip(" -") or "call"
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    return structured.CallTranscript(call_id=f"{stem[:200]}#{digest}", title=title[:500], started_at=when,
                                     utterances=utt[:20_000])


class TranscriptImporter(_Importer):
    name, kind, suffixes = "transcript", "transcript", (".vtt", ".srt", ".txt")

    def records(self, p: Path) -> list:
        return [parse_transcript(p.read_text(encoding="utf-8", errors="replace"), p.name, p.stat().st_mtime)]


# ---------------------------------------------------------------- contacts (.vcf)
def _vparts(v: str) -> list[str]:
    return [_unescape(x) for x in re.split(r"(?<!\\);", v)]


def _bday(v: str) -> str | None:
    v = v.strip()
    if re.fullmatch(r"--\d{2}-?\d{2}", v):               # no year: --MMDD
        d = v[2:].replace("-", "")
        return f"{d[:2]}-{d[2:]}"
    v = v.replace("-", "")
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if re.fullmatch(r"\d{8}", v[:8]) else None


def parse_vcf(text: str) -> list[structured.Contact]:
    out, cur = [], None
    for line in _unfold(text):
        name, params, value = _prop(line)
        name = name.split(".")[-1]                                  # item1.EMAIL → EMAIL
        if name == "BEGIN" and value.upper() == "VCARD":
            cur = {"emails": [], "phones": [], "nicknames": []}
        elif name == "END" and value.upper() == "VCARD" and cur is not None:
            n = cur.get("FN") or " ".join(x for x in reversed(cur.get("N", [])[:2]) if x)
            if n:
                out.append(structured.Contact(uid=cur.get("UID"), name=n[:300], nicknames=cur["nicknames"][:20],
                                              emails=cur["emails"][:20], phones=cur["phones"][:20],
                                              organization=cur.get("ORG"), title=cur.get("TITLE"),
                                              birthday=cur.get("BDAY"), note=cur.get("NOTE")))
            cur = None
        elif cur is not None:
            if name == "FN":
                cur["FN"] = _unescape(value).strip()
            elif name == "N":
                cur["N"] = _vparts(value)
            elif name == "NICKNAME":
                cur["nicknames"] += [x.strip() for x in _unescape(value).split(",") if x.strip()]
            elif name == "EMAIL" and value.strip():
                cur["emails"].append(value.strip()[:200])
            elif name == "TEL" and value.strip():
                cur["phones"].append(re.sub(r"^tel:", "", value.strip())[:60])
            elif name == "ORG" and value.strip():
                cur["ORG"] = _vparts(value)[0].strip()[:300] or None
            elif name == "TITLE":
                cur["TITLE"] = _unescape(value).strip()[:300] or None
            elif name == "BDAY":
                cur["BDAY"] = _bday(value)
            elif name == "NOTE":
                cur["NOTE"] = _unescape(value).strip()[:5000] or None
            elif name == "UID":
                cur["UID"] = value.strip()[:300]
    return out


class VcardImporter(_Importer):
    name, kind, suffixes = "vcard", "contacts", (".vcf", ".vcard")

    def records(self, p: Path) -> list:
        return parse_vcf(p.read_text(encoding="utf-8", errors="replace"))


for _c in (MboxImporter(), IcsImporter(), TranscriptImporter(), VcardImporter()):
    base.register(_c)
