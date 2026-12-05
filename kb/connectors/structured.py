"""Email, calendar, call transcripts and contacts (Phase 8, plan A.8, D-041). As with Slack (D-028 option B), a
client reads them through its own connection (Gmail, Google Calendar, Zoom, a phone's contacts) and sends them
here; the file importers (kb.connectors.importers: .mbox, .ics, .vtt/.srt, .vcf) produce the same shapes from
exports, so both paths store the same messages.

  email        one message per email: headers → author, recipients and the thread; body → text; attachments →
               content pointers (name, type, size, hash — not their bytes). No timeline entry per email: triage and
               extraction decide what an email says (an email_exchange event when it matters).
  calendar     one message per event version; a timeline event at once (kind meeting unless said, planned or
               happened by date, cancelled when cancelled), with the owner and every attendee who is a known
               person. A moved event withdraws its earlier date (knowledge/indexes/calendar.json: uid → event).
  transcript   one message per call (split over 45k characters, same thread), speakers as participants, a call
               event on its date.
  contacts     an import proposal per contact (kind import): a person with email / phone / birthday and works_at
               their organisation, through review like any proposal (a possible duplicate waits for the owner).

Bulk: everything is stored and indexed (interactive=False: triage waits in the queue); importers go in pages with
their position saved, so a backfill continues where it stopped and ingest_status shows "done/total"."""
import hashlib
import re
import uuid
from datetime import date, datetime, timezone

from pydantic import Field

from kb import timeutil
from kb.connectors.slack import TEXT_MAX
from kb.ingest import scrub
from kb.ingest.raw import RawItem
from kb.schema.models import ContentPointer, Model, PartialDate, Participant, Timestamp
from kb.services.context import ctx, embedder
from kb.store import files

_NS = uuid.UUID("5d6c1a8e-8f21-4f6b-9a63-2f0f3b1c9e10")        # event ids from calendar uids are stable


# ---------------------------------------------------------------- shapes
class Attachment(Model):
    name: str = Field(..., max_length=300)
    mime_type: str | None = Field(None, max_length=120)
    size: int | None = None
    hash: str | None = Field(None, max_length=128, description="sha256 of the bytes, when known")
    uri: str | None = Field(None, max_length=1000, description="where it can be fetched, e.g. gmail:<id>/<n>")


class EmailMessage(Model):
    message_id: str = Field(..., min_length=1, max_length=300, description="the Message-ID header (dedupe)")
    thread_id: str | None = Field(None, max_length=300, description="provider thread id; default: by subject")
    subject: str = Field("", max_length=1000)
    sender: Participant = Field(..., alias="from")
    to: list[Participant] = Field(default_factory=list, max_length=200)
    cc: list[Participant] = Field(default_factory=list, max_length=200)
    date: Timestamp
    text: str = Field("", max_length=200_000, description="the plain-text body (quoted replies may be cut)")
    attachments: list[Attachment] = Field(default_factory=list, max_length=100)
    labels: list[str] = Field(default_factory=list, max_length=50, description="its labels (never-store rules)")

    model_config = {**Model.model_config, "populate_by_name": True}
    context: str | None = Field(None, max_length=40, description="filed under this context (a routing rule)")


class Attendee(Participant):
    response: str | None = Field(None, max_length=40, description="accepted, declined, tentative, needs_action")


class CalendarEvent(Model):
    uid: str = Field(..., min_length=1, max_length=300, description="the event's id in the calendar")
    title: str = Field("", max_length=500)
    start: Timestamp | date
    end: Timestamp | date | None = None
    all_day: bool = False
    location: str | None = Field(None, max_length=500)
    organizer: Participant | None = None
    attendees: list[Attendee] = Field(default_factory=list, max_length=500)
    description: str | None = Field(None, max_length=20_000)
    status: str = Field("confirmed", max_length=40, description="confirmed, tentative or cancelled")
    kind: str | None = Field(None, max_length=40, description="an event kind (meeting, call, meal…); default meeting")


class Utterance(Model):
    speaker: str = Field(..., max_length=200)
    text: str = Field(..., max_length=20_000)
    at: str | None = Field(None, max_length=20, description="offset in the call, e.g. 00:12:31")


class CallTranscript(Model):
    call_id: str = Field(..., min_length=1, max_length=300, description="the meeting / recording id (dedupe)")
    title: str = Field("", max_length=500)
    started_at: Timestamp
    duration_minutes: float | None = None
    participants: list[Participant] = Field(default_factory=list, max_length=500)
    utterances: list[Utterance] = Field(..., min_length=1, max_length=20_000)


class Contact(Model):
    uid: str | None = Field(None, max_length=300)
    name: str = Field(..., min_length=1, max_length=300)
    nicknames: list[str] = Field(default_factory=list, max_length=20)
    emails: list[str] = Field(default_factory=list, max_length=20)
    phones: list[str] = Field(default_factory=list, max_length=20)
    organization: str | None = Field(None, max_length=300)
    title: str | None = Field(None, max_length=300)
    birthday: str | None = Field(None, max_length=40, description="1990-04-12, or 04-12 when the year is unknown")
    note: str | None = Field(None, max_length=5_000)


# ---------------------------------------------------------------- email
def _who(p: Participant) -> str:
    return f"{p.name} <{p.email}>" if p.name and p.email else (p.name or p.email or p.handle or "?")


def _thread_of(subject: str) -> str:
    s = re.sub(r"^\s*((re|fwd?|aw|wg)\s*:\s*)+", "", subject or "", flags=re.I).strip().casefold()
    return "subject:" + hashlib.sha256(s.encode()).hexdigest()[:16]


def email_items(m: EmailMessage) -> list[RawItem]:
    head = [f"[email] {m.subject or '(no subject)'}", f"from: {_who(m.sender)}"]
    if m.to:
        head.append("to: " + ", ".join(_who(p) for p in m.to))
    if m.cc:
        head.append("cc: " + ", ".join(_who(p) for p in m.cc))
    head.append(f"date: {timeutil.iso(m.date)}")
    if m.attachments:
        head.append("attachments: " + ", ".join(a.name for a in m.attachments))
    body = (m.text or "").strip() or "(no text)"
    room = TEXT_MAX - sum(len(x) + 1 for x in head) - 2
    text = "\n".join(head) + "\n\n" + (body if len(body) <= room else body[:room - 20] + "\n[… cut]")
    pointers = [ContentPointer(kind="attachment", uri=a.uri or f"email:{m.message_id}/{a.name}",
                               hash=a.hash or hashlib.sha256(f"{m.message_id}/{a.name}".encode()).hexdigest(),
                               excerpt=f"{a.name} ({a.mime_type or 'file'}{f', {a.size} bytes' if a.size else ''})"[:500])
                for a in m.attachments]
    return [RawItem(channel="email", text=text, received_at=m.date, reference_time=timeutil.to_utc(m.date).date()
                    .isoformat(), external_id=m.message_id, context_ref=m.thread_id or _thread_of(m.subject),
                    author=m.sender, participants=[*m.to, *m.cc][:200], content_pointers=pointers,
                    context=m.context, labels=m.labels)]


# ---------------------------------------------------------------- calendar
def _day(v) -> str:
    return (v if isinstance(v, date) and not isinstance(v, datetime) else timeutil.local_date(
        v if v.tzinfo else v.replace(tzinfo=timezone.utc))).isoformat()


def _time(v) -> str | None:
    if isinstance(v, datetime):
        local = (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone()
        return local.strftime("%H:%M")
    return None


def calendar_items(e: CalendarEvent) -> list[RawItem]:
    when = _day(e.start) + (f" {_time(e.start)}" if not e.all_day and _time(e.start) else "")
    if e.end is not None:
        when += f" – {_day(e.end) if _day(e.end) != _day(e.start) else ''}{' ' + _time(e.end) if _time(e.end) else ''}"
    lines = [f"[calendar] {e.title or '(no title)'}", f"when: {when.strip()}"]
    if e.status != "confirmed":
        lines.append(f"status: {e.status}")
    if e.location:
        lines.append(f"where: {e.location}")
    if e.organizer:
        lines.append(f"organizer: {_who(e.organizer)}")
    if e.attendees:
        lines.append("with: " + ", ".join(_who(a) + (f" ({a.response})" if a.response else "") for a in e.attendees))
    text = "\n".join(lines) + (f"\n\n{e.description.strip()}" if e.description and e.description.strip() else "")
    start = e.start if isinstance(e.start, datetime) else datetime(e.start.year, e.start.month, e.start.day,
                                                                    tzinfo=timezone.utc)
    return [RawItem(channel="calendar", text=text[:TEXT_MAX], received_at=start if start.tzinfo else
                    start.replace(tzinfo=timezone.utc), reference_time=_day(e.start),
                    external_id=f"{e.uid}@{_day(e.start)}{'T' + _time(e.start) if _time(e.start) else ''}:{e.status}",
                    context_ref=f"calendar:{e.uid}", author=e.organizer,
                    participants=[Participant(name=a.name, email=a.email, handle=a.handle) for a in e.attendees
                                  if a.response != "declined"][:200])]


def _calendar_index(c) -> dict:
    p = c.kp.indexes / "calendar.json"
    return files.read_json(p) if p.exists() else {}


def build_calendar_index(kp, events) -> None:
    """Derived (rebuild): calendar uid → [event id, date] of its current version."""
    out = {}
    for ev in events:
        uid = (ev.attributes or {}).get("calendar_uid")
        if uid and ev.status != "withdrawn":
            out[uid] = [ev.id, ev.occurred_on]
    files.write_json(kp.indexes / "calendar.json", dict(sorted(out.items())))


def _people(c, sid: str) -> list[str]:
    """The owner and the known people on the stored message (matched at ingest within its context, D-044)."""
    from kb.content import sources as src_mod
    from kb.retrieve.resolve import _me
    me = _me(c)
    found = [m.entity_id for m in src_mod.load(c.cp, sid).mentions if m.how in ("author", "participant")]
    return list(dict.fromkeys([*([me.id] if me else []), *found]))


def calendar_events(user_id: str, pairs: list[tuple[CalendarEvent, str]]) -> list[str]:
    """Timeline events for stored calendar messages (event, source id): new, moved (the earlier date withdrawn) or
    cancelled. Returns the event ids written."""
    from kb.schema.models import Event, Provenance
    from kb.services.review import _commit
    from kb.store.commit import CommitSet
    from kb.store import events as events_mod
    c = ctx(user_id)
    idx = _calendar_index(c)
    now = timeutil.now_utc()
    out, write = [], []
    for e, sid in pairs:
        e = e.model_copy(update={"title": scrub.text(e.title), "location": scrub.text(e.location)})   # D-058
        kinds = c.schema.event_kinds
        kind = e.kind if e.kind in kinds and e.kind != "run" else "meeting"
        day = _day(e.start)
        eid = str(uuid.uuid5(_NS, f"{user_id}/{e.uid}/{day}"))
        prev = idx.get(e.uid)
        if prev and prev[0] != eid:                                  # moved: the earlier date goes
            for ev in events_mod.read_month(c.kp, int(prev[1][:4]), int(prev[1][5:7] or 0)) if len(prev[1]) >= 7 \
                    else []:
                if ev.id == prev[0]:
                    write.append(ev.model_copy(update={"status": "withdrawn"}))
        start_dt = e.start if isinstance(e.start, datetime) else None
        status = ("cancelled" if e.status == "cancelled" else
                  "planned" if (start_dt or datetime.combine(e.start, datetime.min.time(), timezone.utc))
                  .astimezone(timezone.utc) > now else "happened")
        ev = Event(id=eid, kind=kind, occurred_on=day, title=(e.title or None) and e.title[:200], at=None if e.all_day
                   else _time(e.start), ends_on=_day(e.end) if e.end is not None and _day(e.end) != day else None,
                   participants=_people(c, sid), status=status,
                   attributes={"calendar_uid": e.uid, **({"location": e.location} if e.location else {})},
                   provenance=Provenance(source_id=sid, recorded_at=now, recorded_by="import",
                                         evidence=(e.title or "calendar event")[:300]))
        write.append(ev)
        idx[e.uid] = [eid, day]
        out.append(eid)
    if write:
        _commit(c, CommitSet(user_id=user_id, reason="calendar", by="import", events_append=write))
        files.write_json(c.kp.indexes / "calendar.json", dict(sorted(idx.items())))
    return out


# ---------------------------------------------------------------- transcripts
def transcript_items(t: CallTranscript) -> list[RawItem]:
    lines, last = [], None
    for u in t.utterances:                                          # consecutive lines of one speaker joined
        txt = " ".join(u.text.split())
        if not txt:
            continue
        if lines and u.speaker == last:
            lines[-1] += " " + txt
        else:
            lines.append(f"{u.speaker}: {txt}")
            last = u.speaker
    speakers = list(dict.fromkeys(u.speaker for u in t.utterances))
    known = {(p.name or "").casefold() for p in t.participants}
    people = [*t.participants, *(Participant(name=s) for s in speakers if s.casefold() not in known)][:200]
    head = (f"[call] {t.title or '(untitled call)'} — {timeutil.iso(t.started_at)[:16].replace('T', ' ')}"
            + (f", {round(t.duration_minutes)} min" if t.duration_minutes else "") + "\nspeakers: " + ", ".join(speakers))
    parts, cur = [], []
    for ln in lines:
        if cur and sum(len(x) + 1 for x in cur) + len(ln) > TEXT_MAX - len(head) - 40:
            parts.append(cur)
            cur = []
        cur.append(ln[:TEXT_MAX - len(head) - 40])
    parts.append(cur)
    return [RawItem(channel="zoom", text=head + (f" (part {i + 1} of {len(parts)})" if len(parts) > 1 else "")
                    + "\n\n" + "\n".join(p), received_at=t.started_at,
                    reference_time=timeutil.local_date(t.started_at).isoformat(),
                    external_id=f"{t.call_id}#{i + 1}", context_ref=f"call:{t.call_id}", participants=people)
            for i, p in enumerate(parts)]


def call_event(user_id: str, t: CallTranscript, sid: str) -> str:
    from kb.schema.models import Event, Provenance
    from kb.services.review import _commit
    from kb.store.commit import CommitSet
    c = ctx(user_id)
    t = t.model_copy(update={"title": scrub.text(t.title)})                 # D-058
    eid = str(uuid.uuid5(_NS, f"{user_id}/call/{t.call_id}"))
    ev = Event(id=eid, kind="call", occurred_on=timeutil.local_date(t.started_at).isoformat(),
               at=_time(t.started_at), title=(t.title or None) and t.title[:200],
               participants=_people(c, sid), status="happened",
               attributes={"call_id": t.call_id, **({"minutes": round(t.duration_minutes)} if t.duration_minutes
                                                    else {})},
               provenance=Provenance(source_id=sid, recorded_at=timeutil.now_utc(), recorded_by="import",
                                     evidence=(t.title or "call")[:300]))
    _commit(c, CommitSet(user_id=user_id, reason="call", by="import", events_append=[ev]))
    return eid


# ---------------------------------------------------------------- contacts
def contact_items(k: Contact) -> list[RawItem]:
    lines = [f"[contact] {k.name}"]
    for label, v in (("also known as", ", ".join(k.nicknames)), ("email", ", ".join(k.emails)),
                     ("phone", ", ".join(k.phones)), ("organization", k.organization), ("title", k.title),
                     ("birthday", k.birthday), ("note", k.note)):
        if v:
            lines.append(f"{label}: {v}")
    ext = k.uid or hashlib.sha256("\n".join(lines).encode()).hexdigest()[:24]
    return [RawItem(channel="contacts", text="\n".join(lines), external_id=ext,
                    participants=[Participant(name=k.name, email=k.emails[0] if k.emails else None)])]


def contact_proposal(user_id: str, k: Contact, sid: str):
    """An import proposal: the person (matched when a known person has the same email, else new — review flags a
    name that is taken) and works_at their organisation (matched by name, else new).

    Contexts (D-044 item 2): each email's domain decides its context (acme.com → the Acme job), else the address
    book's; a contact with emails in several contexts becomes one entry in each, linked as the same person. The
    phone, birthday and note go on the entry in the address book's context (or the first); the organisation and
    title on the entry of the first email outside it (a work address), else the same one. Matching stays within
    each context."""
    k = k.model_copy(update={"note": scrub.text(k.note), "title": scrub.text(k.title)})   # D-058
    from kb import contexts
    from kb.content import sources as src_mod
    from kb.ids import uuid7
    from kb.schema.models import Proposal, ProposedEntity, ProposedLink, Resolution
    from kb.store import names as names_mod
    from kb.store import nodes
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    try:
        s_ = src_mod.load(c.cp, sid)
        home = cx.wall(cx.of_message(s_.account, s_.context))
    except KeyError:
        home = cx.default

    def match(text: str, types: set[str], here: str, email: str | None = None) -> str | None:
        allow = contexts.matcher(c.kp, here, c.split)
        hits = {h.id for h in names_mod.lookup(c.kp, text, types, c.split) if allow(h)}
        if email:
            for h in list(hits):
                try:
                    if (nodes.load_node(c.kp, h).attributes or {}).get("email", "").casefold() == email.casefold():
                        return h
                except nodes.NodeNotFound:
                    pass
            return None
        return hits.pop() if len(hits) == 1 else None

    groups: dict[str, list[str]] = {}
    for em in k.emails:
        groups.setdefault(cx.for_email(em) or home, []).append(em)
    order = list(groups) or [home]
    personal = home if home in order else order[0]
    work = next((x for x in order if x != home), personal)
    ents, links = [], []
    for i, here in enumerate(order):
        mine = groups.get(here, [])
        attrs = {k2: v for k2, v in (("email", mine[0] if mine else None),
                                     ("phone", k.phones[0] if k.phones and here == personal else None),
                                     ("birthday", k.birthday if here == personal else None),
                                     ("job", k.title if here == work else None),
                                     ("notes", k.note if here == personal else None)) if v}
        quotes = {"email": f"email: {', '.join(k.emails)}", "phone": f"phone: {', '.join(k.phones)}",
                  "birthday": f"birthday: {k.birthday}", "job": f"title: {k.title}", "notes": f"note: {k.note}"}
        ref = "p" if i == 0 else f"p{i + 1}"
        pid = match(k.name, {"person"}, here, mine[0] if mine else None)
        ents.append(ProposedEntity(
            ref=ref, type="person", name=k.name, aliases=k.nicknames, attributes=attrs,
            attribute_evidence={a: quotes[a] for a in attrs}, context=here,
            same_as_ref="p" if i else None,
            resolution=Resolution(decision="match", matched_id=pid) if pid else Resolution(decision="new")))
    if k.organization:
        pref = ents[order.index(work)].ref
        oid = match(k.organization, {"organization"}, work)
        ents.append(ProposedEntity(ref="o", type="organization", name=k.organization, context=work,
                                   resolution=Resolution(decision="match", matched_id=oid) if oid
                                   else Resolution(decision="new")))
        links.append(ProposedLink(from_ref=pref, type="works_at", to_ref="o", confidence=0.9,
                                  attributes={"title": k.title} if k.title else {},
                                  evidence=f"organization: {k.organization}"[:300]))
    return Proposal(id=uuid7(), kind="import", origin="import", source_ids=[sid], created_at=timeutil.now_utc(),
                    entities=ents, links=links)


# ---------------------------------------------------------------- the push tools and the importers' second step
def store(user_id: str, kind: str, objs: list, key: str, cursor: str | None = None,
          account: str | None = None) -> dict:
    """Store `objs` (EmailMessage | CalendarEvent | CallTranscript | Contact), do what follows from each, and save
    the client's cursor (never moved backwards: ISO times compare as text)."""
    from kb.connectors import base
    to_items = {"email": email_items, "calendar": calendar_items, "transcript": transcript_items,
                "contacts": contact_items}[kind]
    groups = [to_items(o) for o in objs]
    flat = [it for g in groups for it in g]
    out = base.push(user_id, key, flat, cursor, never_back=True, account=account)
    out.update(after(user_id, kind, objs, groups, out["items"]))
    return out


def after(user_id: str, kind: str, objs: list, groups: list[list], items: list) -> dict:
    """The second step for newly stored messages (a duplicate has had it already)."""
    from kb.extract import review_split
    pos, firsts = 0, []
    for g in groups:
        firsts.append(items[pos] if g else None)
        pos += len(g)
    done = {"events": 0, "proposals": 0}
    fresh = [(o, f.source_id) for o, f in zip(objs, firsts)
             if f is not None and not f.duplicate and f.source_id]          # dropped by a never-store rule: nothing
    if kind == "calendar" and fresh:
        done["events"] = len(calendar_events(user_id, fresh))
    elif kind == "transcript":
        for o, sid in fresh:
            call_event(user_id, o, sid)
            done["events"] += 1
    elif kind == "contacts":
        for o, sid in fresh:
            review_split.store(user_id, contact_proposal(user_id, o, sid))
            done["proposals"] += 1
    return done
