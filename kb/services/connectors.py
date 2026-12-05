"""Connector services (plan 3.7–3.9, A.8): push from a client (Slack option B; email, calendar, calls, contacts)
and pull runs."""
from pydantic import BaseModel, Field

from kb import contexts, timeutil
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
    secrets_removed: int = 0                     # D-058
    not_stored: int = 0                          # D-059
    notes: list[str] = Field(default_factory=list)


def ingest_slack(user_id: str, channel_id: str, channel_name: str,
                 threads: list[slack_mod.SlackThread], workspace: str | None = None) -> SlackIngestOut:
    ctx(user_id)
    if len(threads) > slack_mod.THREADS_MAX:
        raise KbError("validation", f"at most {slack_mod.THREADS_MAX} threads per call", "send several calls")
    n = sum(len(t.messages) for t in threads)
    if n > slack_mod.MESSAGES_MAX:
        raise KbError("validation", f"at most {slack_mod.MESSAGES_MAX} messages per call ({n} sent)",
                      "send several calls, oldest first")
    return SlackIngestOut(**slack_mod.push(user_id, channel_id, channel_name, threads,
                                           account=contexts.account_key("slack", workspace)))


def run_connector(user_id: str, name: str, scope: str, context: str | None = None) -> base.RunOut:
    """context: file what this source brings under that context (D-044; e.g. an export from a past job's mail);
    later runs of the same source follow it. Without it, a source not seen before goes to the default."""
    c = ctx(user_id)
    if context:
        key = base.cursor_key(name, scope)
        try:
            x = contexts.change(c.kp, context.strip().lower(), accounts=[key])
        except ValueError as e:
            raise KbError("validation", str(e), "ids are in contexts") from None
        from kb.services.contexts import follow_accounts
        follow_accounts(user_id, [key], x.id)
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
    secrets_removed: int = 0                     # D-058
    not_stored: int = 0                          # D-059
    notes: list[str] = Field(default_factory=list)


def ingest_email(user_id: str, account: str, messages: list) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    latest = max(timeutil.iso(m.date) for m in messages)
    key = contexts.account_key("email", account)
    return StructuredIngestOut(**structured.store(user_id, "email", messages, key, latest, account=key))


def ingest_calendar(user_id: str, calendar: str, events: list) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    key = contexts.account_key("calendar", calendar)
    return StructuredIngestOut(**structured.store(user_id, "calendar", events, key,
                                                  timeutil.iso(timeutil.now_utc()), account=key))


def ingest_transcript(user_id: str, transcript, account: str | None = None) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    return StructuredIngestOut(**structured.store(user_id, "transcript", [transcript], "zoom",
                                                  timeutil.iso(transcript.started_at),
                                                  account=contexts.account_key("zoom", account)))


def ingest_contacts(user_id: str, contacts: list, account: str | None = None) -> StructuredIngestOut:
    from kb.connectors import structured
    ctx(user_id)
    return StructuredIngestOut(**structured.store(user_id, "contacts", contacts, "contacts",
                                                  timeutil.iso(timeutil.now_utc()),
                                                  account=contexts.account_key("contacts", account)))
