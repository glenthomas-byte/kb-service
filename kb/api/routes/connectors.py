"""Connector endpoints (plan 3.7–3.9). Thin: each calls one service function."""
from fastapi import APIRouter, Body, Depends

from kb.api.deps import current_user, mcp
from kb.connectors.base import RunOut
from kb.connectors.slack import SlackThread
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
                 user: str = Depends(current_user)):
    """How to use: read the channel with your Slack tools — only messages after ingest_status
    cursors['slack:<channel_id>'] if there is one — including thread replies; group them by thread (a message
    outside a thread is its own thread) and send them here, oldest first, at most 200 threads / 2000 messages per
    call. Sending the same messages again is recognised. Each thread becomes a stored message that waits to be
    sorted (next_tasks)."""
    return connectors.ingest_slack(user, channel_id, channel_name, threads)


@router.post("/connectors/{name}/run", operation_id="run_connector", response_model=RunOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Pull new items from a connector now (e.g. file: a JSON-lines file in your import folder)")
def run_connector(name: str, scope: str = Body(..., embed=True, max_length=500,
                                              description="what to pull, e.g. a file name for the file connector"),
                  user: str = Depends(current_user)):
    """Continues from where the last run stopped; new items wait to be sorted (next_tasks)."""
    return connectors.run_connector(user, name, scope)
