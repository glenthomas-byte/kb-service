"""Original-message endpoints (plan 3.5, 3.9). Thin: each calls one service function."""
from datetime import datetime

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query

from kb.api.deps import current_user, mcp
from kb.extract import direct
from kb.services import messages
from kb.services import remove as remove_svc
from kb.services.tasks import TasksOut

router = APIRouter(prefix="/api", tags=["messages"])
RO = mcp(read_only=True)


@router.get("/messages", operation_id="list_messages", response_model=messages.MessagesListOut, openapi_extra=RO,
            summary="Browse messages: counts per channel, per month in a channel, then one month's messages")
def list_messages(channel: str | None = Query(None, max_length=40),
                  place: str | None = Query(None, max_length=200, description="a Slack channel, e.g. #pricing"), month: str | None = Query(None, pattern=r"^(\d{4}-\d{2}|unknown)$"),
                  limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                  stage: Literal["waiting", "processed", "noise"] | None = Query(
                      None, description="waiting: not processed yet (new, or sorted with facts not taken); processed; "
                                        "noise: sorted as not worth remembering"),
                  context: str | None = Query(None, max_length=40, description="one context ('all': every one but "
                                                                                "the private ones)"),
                  user: str = Depends(current_user)):
    return messages.list_messages(user, channel, month, limit, offset, stage, place, context)


@router.post("/messages/{id}/not_noise", operation_id="not_noise", response_model=messages.NotNoiseOut,
             openapi_extra=mcp(read_only=False), summary="The owner says a message sorted as noise is worth remembering")
def not_noise(id: str, reason: str | None = Body(None, embed=True, max_length=500), user: str = Depends(current_user)):
    """It moves to sorted, enters search, and a fact-finding task waits for the AI app."""
    return messages.not_noise(user, id, reason)


@router.get("/messages/search", operation_id="search_messages", response_model=messages.SearchMessagesOut,
            openapi_extra=RO, summary="Search the original messages (email, Slack, notes…) by words, meaning and who "
                                      "is involved — including ones not yet turned into facts")
def search_messages(query: str | None = Query(None, max_length=1000, description="what to look for, in plain words; add alternative words "
                                                               "for better recall, e.g. 'kid child son daughter'"),
                    entity: str | None = Query(None, max_length=200,
                                               description="only messages involving this entry: an id, or a name / "
                                                           "nickname, e.g. 'Dev'"),
                    since: datetime | None = Query(None, description="received at or after (ISO, with timezone)"),
                    until: datetime | None = Query(None, description="received at or before (ISO, with timezone)"),
                    channels: list[str] | None = Query(None, description="e.g. email, slack, zoom, chat"),
                    domain: str | None = Query(None, description="e.g. personal, business, family"),
                    tiers: list[messages.Tier] | None = Query(None, description="inbox (new), staged (sorted, kept), "
                                                                                "archive (processed); default all"),
                    limit: int = Query(10, ge=1, le=50),
                    context: str | None = Query(None, max_length=40,
                                                description="only this context (personal, a job: see contexts)"),
                    include_archived: bool = Query(False, description="also archived contexts (left out by default)"),
                    user: str = Depends(current_user)):
    """Give a query, an entity, or both. Keyword and meaning matches are combined; each result says how it matched
    and has a snippet. With only an entity, its messages come newest first. Use get_source for the whole message."""
    return messages.search_messages(user, query, entity, since, until, channels, domain, tiers, limit, context,
                                    include_archived)


@router.get("/messages/{id}", operation_id="get_source", response_model=messages.SourceOut, openapi_extra=RO,
            summary="One original message in full: text, sender, who it involves, how it was sorted, its thread")
def get_source(id: str, user: str = Depends(current_user)):
    return messages.get_source(user, id)


@router.delete("/messages/{id}", operation_id="delete_source", response_model=remove_svc.RemoveOut,
               openapi_extra=mcp(read_only=False, destructive=True),
               summary="Remove a message from memory (facts only it supported are withdrawn); undoable for 14 days")
def delete_source(id: str, reason: str | None = Query(None, max_length=500, description="why, in the owner's words"),
                  user: str = Depends(current_user)):
    """Only when the owner asks for it. Its text leaves every search; facts and events it was the only source of are
    withdrawn; it is not imported again. undo_proposal with the returned proposal_id brings it back until undo_until."""
    return remove_svc.remove_source(user, id, reason)


@router.post("/messages/{id}/facts", operation_id="propose_facts", response_model=direct.ProposeFactsOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Save facts you found in a message yourself (e.g. while answering a question)")
def propose_facts(id: str, result: dict[str, Any] = Body(..., embed=True, description=(
        "the extract format: {entities[], links[], invalidations[], events[], no_facts_reason} — each link with an "
        "exact quote from the message as evidence; ids from find / get_node or new entities with a ref like n1")),
        model: str | None = Body(None, embed=True), user: str = Depends(current_user)):
    """The same checks as any extraction (quotes, dates, types, duplicates); ordinary facts are stored at once,
    uncertain ones as claims, risky ones wait for the owner. The reply lists what the checks changed."""
    return direct.propose_facts(user, id, result, model)


@router.post("/messages/{id}/reextract", operation_id="reextract", response_model=TasksOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Find the facts in a message again, with the current instructions (returns the task)")
def reextract(id: str, user: str = Depends(current_user)):
    return TasksOut(tasks=[direct.reextract(user, id)])


@router.get("/ingest/status", operation_id="ingest_status", response_model=messages.IngestStatusOut,
            openapi_extra=RO, summary="What is waiting: messages per stage, sorting tasks waiting, oldest ages, "
                                      "connector positions, last sweep")
def ingest_status(user: str = Depends(current_user)):
    return messages.ingest_status(user)
