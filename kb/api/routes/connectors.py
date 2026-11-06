"""Connector endpoints (plan 3.7–3.9). Thin: each calls one service function."""
from fastapi import APIRouter, Body, Depends

from kb.api.deps import current_user, mcp
from kb.connectors.base import RunOut
from kb.connectors.slack import SlackThread
from kb.connectors.structured import CalendarEvent, CallTranscript, Contact, EmailMessage
from kb.services import connectors

router = APIRouter(prefix="/api", tags=["connectors"])


@router.post("/connectors/slack/ingest", operation_id="ingest_slack", response_model=connectors.SlackIngestOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Store Slack messages you read with your own Slack tools (one call per channel)")
def ingest_slack(channel_id: str = Body(..., embed=True, max_length=40, description="e.g. C081ZQD0H60"),
                 channel_name: str = Body(..., embed=True, max_length=200, description="e.g. cdm_support"),
                 threads: list[SlackThread] = Body(..., embed=True, min_length=1,
                                                   description="messages grouped by thread: {thread_ts, messages: "
                                                               "[{ts, user_name, user_id, email, text, bot}]}"),
                 workspace: str | None = Body(None, embed=True, max_length=200,
                                              description="the Slack workspace, e.g. acme.slack.com: decides the "
                                                          "context (personal, a job)"),
                 user: str = Depends(current_user)):
    """How to use: read the channel with your Slack tools — only messages after ingest_status
    cursors['slack:<channel_id>'] if there is one — including thread replies; group them by thread (a message
    outside a thread is its own thread) and send them here, oldest first, at most 200 threads / 2000 messages per
    call. Sending the same messages again is recognised. Each thread becomes a stored message that waits to be
    sorted (next_tasks)."""
    return connectors.ingest_slack(user, channel_id, channel_name, threads, workspace)


@router.post("/connectors/{name}/run", operation_id="run_connector", response_model=RunOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Pull new items from a connector now (e.g. file: a JSON-lines file in your import folder)")
def run_connector(name: str, scope: str = Body(..., embed=True, max_length=500,
                                              description="what to pull, e.g. a file name for the file connector"),
                  context: str | None = Body(None, embed=True, max_length=40,
                                             description="file it under this context (see contexts), e.g. an "
                                                         "export of a past job's mail; default personal"),
                  user: str = Depends(current_user)):
    """Continues from where the last run stopped; new items wait to be sorted (next_tasks)."""
    return connectors.run_connector(user, name, scope, context)


@router.post("/connectors/email/ingest", operation_id="ingest_email", response_model=connectors.StructuredIngestOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Store emails you read with your own email tools (Gmail, Outlook…)")
def ingest_email(account: str = Body(..., embed=True, max_length=200, description="e.g. the address read from"),
                 messages: list[EmailMessage] = Body(..., embed=True, min_length=1, max_length=200,
                                                     description="{message_id, thread_id, subject, from, to, cc, "
                                                                 "date, text, attachments: [{name, mime_type, size}]}"),
                 user: str = Depends(current_user)):
    """How to use: read messages newer than ingest_status cursors['email:<account>'] (a time) with your email
    tools, oldest first, and send up to 200 per call with their plain-text bodies; attachments by name only.
    Sending the same message again is recognised (by Message-ID). Each email waits to be sorted (next_tasks).
    The account decides the context (personal, a job): a new account is asked about once (contexts)."""
    return connectors.ingest_email(user, account, messages)


@router.post("/connectors/calendar/ingest", operation_id="ingest_calendar",
             response_model=connectors.StructuredIngestOut, openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Store calendar events you read with your own calendar tools; they go on the timeline")
def ingest_calendar(calendar: str = Body(..., embed=True, max_length=200, description="e.g. primary"),
                    events: list[CalendarEvent] = Body(..., embed=True, min_length=1, max_length=500,
                                                       description="{uid, title, start, end, all_day, location, "
                                                                   "organizer, attendees: [{name, email, response}], "
                                                                   "description, status}"),
                    user: str = Depends(current_user)):
    """How to use: read events (recurring ones as single instances, each with its own uid) changed since
    ingest_status cursors['calendar:<calendar>'] and send them; a moved event withdraws its earlier date, a
    cancelled one shows as cancelled. Each becomes a timeline entry with the attendees who are known people."""
    return connectors.ingest_calendar(user, calendar, events)


@router.post("/connectors/transcripts/ingest", operation_id="ingest_transcript",
             response_model=connectors.StructuredIngestOut, openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Store a call transcript (Zoom, Meet…): one call, on the timeline")
def ingest_transcript(transcript: CallTranscript = Body(..., embed=True,
                                                        description="{call_id, title, started_at, duration_minutes, "
                                                                    "participants, utterances: [{speaker, text, at}]}"),
                      account: str | None = Body(None, embed=True, max_length=200,
                                                 description="the account the call was on (e.g. glen@acme.com): "
                                                             "decides the context; none → personal"),
                      user: str = Depends(current_user)):
    """One call per request; the speakers become its participants and a call event is added on its date.
    Sending the same call again is recognised (by call_id)."""
    return connectors.ingest_transcript(user, transcript, account)


@router.post("/connectors/contacts/ingest", operation_id="ingest_contacts",
             response_model=connectors.StructuredIngestOut, openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Store contacts (a phone's or an address book's): each becomes an import proposal")
def ingest_contacts(contacts: list[Contact] = Body(..., embed=True, min_length=1, max_length=500,
                                                   description="{uid, name, nicknames, emails, phones, organization, "
                                                               "title, birthday, note}"),
                    account: str | None = Body(None, embed=True, max_length=200,
                                               description="the address book (e.g. iphone, glen@acme.com): its "
                                                           "context is used for contacts whose email does not decide"),
                    user: str = Depends(current_user)):
    """Each contact is proposed as a person (with email, phone, birthday) who works at their organisation; a
    known person with the same email is updated, a name that is taken waits for the owner (pending). A contact's
    email domain decides its context (acme.com → the Acme job), else the address book's; a contact with emails in
    several contexts becomes one entry in each, linked as the same person."""
    return connectors.ingest_contacts(user, contacts, account)
