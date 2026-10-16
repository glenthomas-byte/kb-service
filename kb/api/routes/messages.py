"""Original-message endpoints (plan 3.5, 3.9). Thin: each calls one service function."""
from datetime import datetime

from fastapi import APIRouter, Depends, Query

from kb.api.deps import current_user, mcp
from kb.services import messages

router = APIRouter(prefix="/api", tags=["messages"])
RO = mcp(read_only=True)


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
                    limit: int = Query(10, ge=1, le=50), user: str = Depends(current_user)):
    """Give a query, an entity, or both. Keyword and meaning matches are combined; each result says how it matched
    and has a snippet. With only an entity, its messages come newest first. Use get_source for the whole message."""
    return messages.search_messages(user, query, entity, since, until, channels, domain, tiers, limit)


@router.get("/messages/{id}", operation_id="get_source", response_model=messages.SourceOut, openapi_extra=RO,
            summary="One original message in full: text, sender, who it involves, how it was sorted, its thread")
def get_source(id: str, user: str = Depends(current_user)):
    return messages.get_source(user, id)


@router.get("/ingest/status", operation_id="ingest_status", response_model=messages.IngestStatusOut,
            openapi_extra=RO, summary="What is waiting: messages per stage, sorting tasks waiting, oldest ages, "
                                      "connector positions, last sweep")
def ingest_status(user: str = Depends(current_user)):
    return messages.ingest_status(user)
