"""Slack (plan 3.8, D-028). Option B, built now: the client reads Slack through its own connection and sends threads
here (`ingest_slack`); no Slack key on the server. Option A (a bot key, pulled on schedule) can register a connector
later and reuse `thread_items`, so both produce the same messages.

One source per thread *arrival*: the messages of a thread sent together become one source; replies sent later
become another source with the same context_ref (the thread), so triage sees the earlier part. Text format:
  [#channel] thread started YYYY-MM-DD HH:MM by @Name      (or: replies in thread of …)
  source: slack <channel_id> / <thread_ts>

  @Name: text …
Links become their label + [link]; bot messages are skipped."""
import re
from datetime import datetime, timezone

from pydantic import Field

from kb.connectors import base
from kb.ingest.raw import RawItem
from kb.schema.models import Model, Participant

TEXT_MAX = 45_000                   # per source; a longer arrival is split (RawItem allows 50k)
THREADS_MAX = 200
MESSAGES_MAX = 2_000
_LINK_LABEL = re.compile(r"<(https?://[^|>]+)\|([^>]+)>")
_LINK = re.compile(r"<(https?://[^>]+)>")
_CHANNEL = re.compile(r"<#[A-Z0-9]+\|([^>]+)>")
_USER = re.compile(r"<@([A-Z0-9]+)(?:\|([^>]+))?>")


class SlackMessage(Model):
    ts: str = Field(..., pattern=r"^\d+(\.\d+)?$", description="Slack message timestamp, e.g. 1791482624.759319")
    user_name: str | None = Field(None, max_length=200, description="display name of the sender")
    user_id: str | None = Field(None, max_length=40)
    email: str | None = Field(None, max_length=200)
    text: str = Field(..., max_length=40_000)
    bot: bool = False


class SlackThread(Model):
    thread_ts: str = Field(..., pattern=r"^\d+(\.\d+)?$", description="ts of the thread's first message (a "
                                                                        "message outside any thread: its own ts)")
    messages: list[SlackMessage] = Field(..., min_length=1, max_length=1000,
                                         description="the new messages of this thread, any order")
    context: str | None = Field(None, max_length=40, description="filed under this context (a routing rule)")


def _when(ts: str) -> datetime:
    return datetime.fromtimestamp(float(ts), timezone.utc)


def clean(text: str, names: dict[str, str]) -> str:
    text = _LINK_LABEL.sub(lambda m: f"{m.group(2)} [link]", text)
    text = _LINK.sub("[link]", text)
    text = _CHANNEL.sub(lambda m: f"#{m.group(1)}", text)
    return _USER.sub(lambda m: f"@{m.group(2) or names.get(m.group(1)) or m.group(1)}", text)


def _who(m: SlackMessage) -> str:
    return m.user_name or m.user_id or "unknown"


def thread_items(channel_id: str, channel_name: str, t: SlackThread) -> list[RawItem]:
    msgs = sorted((m for m in t.messages if not m.bot and m.text.strip()), key=lambda m: float(m.ts))
    if not msgs:
        return []
    names = {m.user_id: m.user_name for m in msgs if m.user_id and m.user_name}
    started = msgs[0].ts == t.thread_ts
    lines = [f"@{_who(m)}: {clean(m.text, names).strip()}" for m in msgs]
    parts, cur = [], []                                     # split very long arrivals, never inside a message
    for m, line in zip(msgs, lines):
        if cur and sum(len(x[1]) + 1 for x in cur) + len(line) > TEXT_MAX:
            parts.append(cur)
            cur = []
        cur.append((m, line[:TEXT_MAX]))
    parts.append(cur)
    out = []
    for i, part in enumerate(parts):
        first, last = part[0][0], part[-1][0]
        when = _when(t.thread_ts).strftime("%Y-%m-%d %H:%M")
        head = (f"[#{channel_name}] thread started {when} by @{_who(first)}" if started and i == 0
                else f"[#{channel_name}] replies in thread of {when}")
        people = list(dict.fromkeys((m.user_name, m.email) for m, _ in part))
        out.append(RawItem(
            channel="slack", text=f"{head}\nsource: slack {channel_id} / {t.thread_ts}\n\n" + "\n".join(l for _, l in part),
            received_at=_when(last.ts), external_id=f"{channel_id}/{t.thread_ts}/{last.ts}",
            context_ref=f"{channel_id}/{t.thread_ts}",
            author=Participant(name=first.user_name, email=first.email) if (first.user_name or first.email) else None,
            participants=[Participant(name=n, email=e) for n, e in people if n or e], context=t.context))
    return out


def push(user_id: str, channel_id: str, channel_name: str, threads: list[SlackThread],
         account: str | None = None) -> dict:
    """Option B: threads the client read itself. The channel cursor (latest ts seen) only moves forward."""
    items = [it for t in threads for it in thread_items(channel_id, channel_name.lstrip("#"), t)]
    latest = max((m.ts for t in threads for m in t.messages), key=float, default=None)
    out = base.push(user_id, base.cursor_key("slack", channel_id), items, latest, never_back=True, account=account)
    return {**out, "threads": len(threads), "skipped_bot_or_empty": sum(
        1 for t in threads for m in t.messages if m.bot or not m.text.strip())}
