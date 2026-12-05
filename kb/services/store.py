"""store (D-050): the one action AI apps use to bring data in. One call stores items of one kind:

  message         anything made of words — a note, email, Slack, WhatsApp, a text… `source` labels it (free text).
                  Email (source "email") and Slack (source "slack") keep their own handling: the email path (headers,
                  Message-ID dedupe, the account's cursor) and the Slack path (one stored message per thread, the
                  channel's cursor). Any other source goes through the general ingest path.
  calendar_event  goes on the timeline at once (structured.CalendarEvent).
  transcript      a call: its speakers and a call event on its date (structured.CallTranscript).
  contact         proposed as a person entry (structured.Contact).

Everything maps onto the existing services — no new storing logic."""
from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from kb.connectors import slack as slack_mod
from kb.connectors.structured import Attachment, CalendarEvent, CallTranscript, Contact, EmailMessage
from kb.ingest.raw import RawItem
from kb.schema.models import Model, PartialDate, Participant, Timestamp
from kb.services import connectors
from kb.services.errors import KbError
from kb.services.ingest import MAX_BATCH, IngestItemOut, ingest

KINDS = ("message", "calendar_event", "transcript", "contact")
MAX_ITEMS = 500


def _who(v):
    if v is None or isinstance(v, (dict, Participant)):
        return v
    v = str(v).strip()
    return {"email": v} if "@" in v and " " not in v else {"name": v}


class MessageItem(Model):
    text: str = Field(..., min_length=1, max_length=200_000)
    source: str = Field("chat", min_length=1, max_length=40, description="email, slack, whatsapp, sms, chat, …")
    id: str | None = Field(None, max_length=300, description="its id in the source, so a repeat is recognised "
                           "(email: Message-ID; slack: the message ts)")
    thread: str | None = Field(None, max_length=300, description="thread / conversation id (slack: thread_ts)")
    subject: str | None = Field(None, max_length=1000)
    sender: Participant | None = Field(None, alias="from")
    to: list[Participant] = Field(default_factory=list, max_length=200)
    cc: list[Participant] = Field(default_factory=list, max_length=200)
    when: Timestamp | None = Field(None, description="when it was sent")
    about_time: PartialDate | None = Field(None, description="when the content is about, if known")
    channel: str | None = Field(None, max_length=40, description="slack: the channel id")
    channel_name: str | None = Field(None, max_length=200, description="slack: the channel name")
    attachments: list[Attachment] = Field(default_factory=list, max_length=100)
    labels: list[str] = Field(default_factory=list, max_length=50, description="email: its labels (routing rules)")
    priority: Literal["high", "normal", "low"] = Field("normal", description="high: something the user just told "
                                                       "you (it is sorted at once)")
    context: str | None = Field(None, max_length=40, description="file it under this context instead")

    model_config = {**Model.model_config, "populate_by_name": True}

    @field_validator("sender", mode="before")
    @classmethod
    def _one(cls, v):
        return _who(v)

    @field_validator("to", "cc", mode="before")
    @classmethod
    def _many(cls, v):
        return [_who(x) for x in (v or [])]


MODELS = {"message": MessageItem, "calendar_event": CalendarEvent, "transcript": CallTranscript, "contact": Contact}


def _fields(m) -> str:
    return ", ".join((f.alias or n) + ("*" if f.is_required() else "") for n, f in m.model_fields.items())


HOW = (
    "Store data in memory. Set `kind` once per call and send 1 or more `items` of that kind (* = required):\n"
    + "\n".join(f"- {k}: {_fields(m)}" for k, m in MODELS.items()) +
    "\n`account` is the account it came through (the email address read from, the calendar, the Slack workspace, "
    "the address book). `context` is where the owner said it belongs (from the connector, or asked): give it "
    "when you know it; when the memory cannot tell, it sends the call back asking — ask the owner and send it "
    "again with `context`. Email needs id (Message-ID), from, when and "
    "account; Slack needs channel and id (the message ts). People can be given as a name, an email or "
    "{name, email, handle}. Sending the same item again is recognised. New messages wait to be sorted and have "
    "their facts found as AI tasks (next_tasks).")


class StoreOut(BaseModel):
    kind: str
    stored: int = 0
    duplicates: int = 0
    events: int = 0                              # timeline entries written (calendar, calls)
    proposals: int = 0                           # person proposals made (contacts)
    triage_tasks_waiting: int = 0
    secrets_removed: int = 0                     # D-058: keys and passwords removed before saving
    not_stored: int = 0                          # D-059: dropped by never-store rules
    cursors: dict[str, str] = Field(default_factory=dict)   # resume after these next time (email / slack / calendar)
    items: list[IngestItemOut] = Field(default_factory=list)
    tasks: list[Any] = Field(default_factory=list)          # AI tasks to do now (a high-priority note)
    how_to: str | None = None
    routed: dict[str, int] = Field(default_factory=dict)      # context → items its connector's rules sent there
    notes: list[str] = Field(default_factory=list)


def _parse(kind: str, items: list[dict]) -> list:
    model, out, errs = MODELS[kind], [], []
    for i, x in enumerate(items):
        try:
            out.append(model.model_validate(x))
        except ValidationError as e:
            first = e.errors()[0]
            errs.append(f"item {i}: {'.'.join(str(p) for p in first['loc']) or 'item'}: {first['msg']}")
    if errs:
        raise KbError("validation", "; ".join(errs[:5]), f"fields for {kind}: {_fields(model)} (* = required)")
    return out


def _add(out: StoreOut, r, cursor_key: str | None = None) -> None:
    d = r.model_dump() if hasattr(r, "model_dump") else dict(r)
    for k in ("stored", "duplicates", "events", "proposals", "triage_tasks_waiting", "secrets_removed",
              "not_stored"):
        setattr(out, k, getattr(out, k) + int(d.get(k) or 0))
    out.items += [IngestItemOut.model_validate(x) for x in d.get("items") or []]
    out.tasks += d.get("tasks") or []
    out.how_to = d.get("how_to") or out.how_to
    out.notes += [n for n in d.get("notes") or [] if n not in out.notes]
    if cursor_key and d.get("cursor"):
        out.cursors[cursor_key] = d["cursor"]


def _need(m: MessageItem, i: int, *names: str) -> None:
    missing = [n for n in names if getattr(m, "sender" if n == "from" else n) in (None, "", [])]
    if missing:
        raise KbError("validation", f"item {i} ({m.source}): {', '.join(missing)} missing",
                      "email needs id, from and when; slack needs channel and id (the message ts)")


def _messages(user_id: str, items: list[MessageItem], account: str | None, out: StoreOut,
              routes: list[str | None] | None = None) -> None:
    routes = routes or [None] * len(items)
    emails = [(i, m) for i, m in enumerate(items) if m.source.lower() == "email"]
    slacks = [(i, m) for i, m in enumerate(items) if m.source.lower() == "slack"]
    rest = [(i, m) for i, m in enumerate(items) if m.source.lower() not in ("email", "slack")]
    if emails:
        if not account:
            raise KbError("validation", "email needs `account`", "the email address the messages were read from")
        for i, m in emails:
            _need(m, i, "id", "from", "when")
        msgs = [EmailMessage(message_id=m.id, thread_id=m.thread, subject=m.subject or "", sender=m.sender, to=m.to,
                             cc=m.cc, date=m.when, text=m.text, attachments=m.attachments, context=routes[i],
                             labels=m.labels)
                for i, m in emails]
        _add(out, connectors.ingest_email(user_id, account, msgs), f"email:{account}")
    if slacks:
        by_channel: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
        names: dict[str, str] = {}
        thread_ctx: dict[tuple[str, str], str] = {}                  # a thread goes where its first routed message goes
        for i, m in slacks:
            _need(m, i, "channel", "id")
            names[m.channel] = m.channel_name or names.get(m.channel) or m.channel
            s = m.sender
            if routes[i] and (m.channel, m.thread or m.id) not in thread_ctx:
                thread_ctx[(m.channel, m.thread or m.id)] = routes[i]
            by_channel[m.channel][m.thread or m.id].append(slack_mod.SlackMessage(
                ts=m.id, user_name=(s.name or s.handle) if s else None, email=s.email if s else None, text=m.text))
        for ch, threads in by_channel.items():
            r = connectors.ingest_slack(user_id, ch, names[ch], [slack_mod.SlackThread(
                thread_ts=t, messages=ms, context=thread_ctx.get((ch, t))) for t, ms in threads.items()], account)
            _add(out, r, f"slack:{ch}")
    if rest:
        raw = [RawItem(channel=m.source, text=(f"{m.subject}\n\n{m.text}" if m.subject else m.text),
                       received_at=m.when, reference_time=m.about_time, external_id=m.id, context_ref=m.thread,
                       author=m.sender, participants=[*m.to, *m.cc][:200], priority=m.priority,
                       context=routes[i] or m.context, labels=m.labels, channel_name=m.channel_name,
                       account=f"{m.source}:{account}" if account else None) for i, m in rest]
        interactive = len(raw) == 1 and raw[0].priority == "high"     # a note the user just gave: sort it now
        for k in range(0, len(raw), MAX_BATCH):
            _add(out, ingest(user_id, raw[k:k + MAX_BATCH], interactive=interactive))


def _keys(kind: str, items: list, account: str | None) -> list[str]:
    """The account keys this call files under (as ingest will see them)."""
    from kb import contexts
    if kind == "calendar_event":
        return [contexts.account_key("calendar", account or "primary")]
    if not account:
        return []
    if kind == "transcript":
        return [contexts.account_key("zoom", account)]
    if kind == "contact":
        return [contexts.account_key("contacts", account)]
    keys = []
    for m in items:
        src = m.source.lower()
        k = contexts.account_key(src if src in ("email", "slack") else m.source, account)
        if k not in keys:
            keys.append(k)
    return keys


def file_under(user_id: str, kind: str, items: list, account: str | None, context: str) -> None:
    """The owner said where this belongs (D-055): an account not in any context yet joins `context`; notes without
    an account are filed under it. An account already in another context is not moved here."""
    from kb import contexts
    from kb.services.context import ctx
    from kb.services.contexts import follow_accounts
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    want = context.strip().lower()
    if not cx.get(want):
        raise KbError("validation", f"no context called {context!r}", "the owner's contexts: " + cx.menu())
    want = cx.canonical(want)
    for k in _keys(kind, items, account):
        have = cx.for_account(k)
        if have is None:
            contexts.change(c.kp, want, accounts=[k])
            follow_accounts(user_id, [k], want)
        elif have != want:
            raise KbError("conflict", f"{k} is filed under {have}, not {want}",
                          "check the connector's context with the owner; an account can be moved on the web")
    if kind == "message" and not account:
        for i, m in enumerate(items):
            if not m.context:
                items[i] = m.model_copy(update={"context": want})


def _check_key(user_id: str, kind: str, items: list, account: str | None, context: str | None, rules) -> None:
    """An app limited to some contexts (D-057 step 4) adds only to those: a context it names must be one of them,
    and with none named, every account must already be filed under one of them (a new account, or a note without
    one, needs the context said, from those)."""
    from kb import contexts
    from kb.services.context import ctx
    cx = contexts.load(ctx(user_id).kp)
    if contexts.reach(cx) is None:
        return
    for cid in [context, *(getattr(m, "context", None) for m in items), *(getattr(r, "context", None) for r in rules)]:
        contexts.check_named(cx, cid)
    if context:
        return
    say = KbError("validation", "say which context this belongs to (send it again with `context`)",
                  "this app's contexts: " + cx.menu())
    keys = _keys(kind, items, account)
    if not keys and not all(getattr(m, "context", None) for m in items):
        raise say
    for k in keys:
        have = cx.for_account(k)
        if have is None:
            raise say
        if not contexts.reaches(cx, have):
            raise contexts.outside_key(have)


def store(user_id: str, kind: str, items: list[dict], account: str | None = None,
          context: str | None = None, connector: str | None = None) -> StoreOut:
    if kind not in KINDS:
        raise KbError("validation", f"unknown kind {kind!r}", "kind is one of " + ", ".join(KINDS))
    if not items:
        raise KbError("validation", "no items", "send 1 or more items")
    if len(items) > MAX_ITEMS:
        raise KbError("validation", f"at most {MAX_ITEMS} items per call", "send several calls, oldest first")
    parsed = _parse(kind, items)
    rules, routes, notes = [], None, []
    if connector:                                     # D-056: its default context and routing rules
        from kb.services import sources as sources_svc
        src = next((x for x in sources_svc.list_sources(user_id).sources if x.id == connector), None)
        if src is None:
            raise KbError("validation", f"unknown connector {connector!r}", "connector ids are listed with sources")
        context, rules = context or src.context, src.rules
    _check_key(user_id, kind, parsed, account, context, rules)
    if context:
        file_under(user_id, kind, parsed, account, context)
    out = StoreOut(kind=kind)
    if kind == "message" and rules:
        from kb.services import sources as sources_svc
        routes = []
        for i, m in enumerate(parsed):
            to, others = sources_svc.route(rules, sources_svc.fields_of_item(m))
            routes.append(to)
            if to:
                out.routed[to] = out.routed.get(to, 0) + 1
            if others:
                notes.append(f"item {i}: rules for {to} and {', '.join(others)} matched; filed under {to} (the first)")
        out.notes = notes[:20]
    if kind == "message":
        _messages(user_id, parsed, account, out, routes)
    elif kind == "calendar_event":
        cal = account or "primary"
        _add(out, connectors.ingest_calendar(user_id, cal, parsed), f"calendar:{cal}")
    elif kind == "transcript":
        for t in parsed:
            _add(out, connectors.ingest_transcript(user_id, t, account))
    else:
        _add(out, connectors.ingest_contacts(user_id, parsed, account))
    return out
