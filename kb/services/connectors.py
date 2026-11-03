"""Connector services (plan 3.7–3.9, A.8): push from a client (Slack option B; email, calendar, calls, contacts)
and pull runs."""
from pydantic import BaseModel, Field

from kb import timeutil
from kb.connectors import base
from kb.connectors import slack as slack_mod
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.services.ingest import IngestItemOut


class SlackIngestOut(BaseModel):
    threads: int
    stored: int                                  # new messages stored (one per thread arrival)
    duplicates: int                              # already stored (same channel, thread and last message)
    skipped_bot_or_empty: int
    triage_tasks_waiting: int
    cursor: str | None                           # latest message ts stored for this channel: resume after it
    items: list[IngestItemOut] = Field(default_factory=list)


def ingest_slack(user_id: str, channel_id: str, channel_name: str,
                 threads: list[slack_mod.SlackThread]) -> SlackIngestOut:
    ctx(user_id)
    if len(threads) > slack_mod.THREADS_MAX:
        raise KbError("validation", f"at most {slack_mod.THREADS_MAX} threads per call", "send several calls")
    n = sum(len(t.messages) for t in threads)
    if n > slack_mod.MESSAGES_MAX:
        raise KbError("validation", f"at most {slack_mod.MESSAGES_MAX} messages per call ({n} sent)",
                      "send several calls, oldest first")
    return SlackIngestOut(**slack_mod.push(user_id, channel_id, channel_name, threads))


def run_connector(user_id: str, name: str, scope: str) -> base.RunOut:
    ctx(user_id)
    return base.run(user_id, name, scope)


# ---------------------------------------------------------------- Phase 8: email, calendar, calls, contacts
class StructuredIngestOut(BaseModel):
    stored: int
    duplicates: int
    triage_tasks_waiting: int
    events: int = 0                              # timeline entries written (calendar, calls)
    proposals: int = 0                           # import proposals made (contacts)
    cursor: str | None = None                    # resume after this next time
    items: list[IngestItemOut] = Field(default_factory=list)


def ingest_email(user_id: str, account: str, messages: list) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    latest = max(timeutil.iso(m.date) for m in messages)
    return StructuredIngestOut(**structured.store(user_id, "email", messages, f"email:{account}", latest))


def ingest_calendar(user_id: str, calendar: str, events: list) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    return StructuredIngestOut(**structured.store(user_id, "calendar", events, f"calendar:{calendar}",
                                                  timeutil.iso(timeutil.now_utc())))


def ingest_transcript(user_id: str, transcript) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    return StructuredIngestOut(**structured.store(user_id, "transcript", [transcript], "zoom",
                                                  timeutil.iso(transcript.started_at)))


def ingest_contacts(user_id: str, contacts: list) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    return StructuredIngestOut(**structured.store(user_id, "contacts", contacts, "contacts",
                                                  timeutil.iso(timeutil.now_utc())))
