"""Timeline endpoint (plan 7.5). Thin: calls one service function."""
from fastapi import APIRouter, Depends, Query

from kb.api.deps import current_user, mcp
from kb.timeline import timeline as tl

router = APIRouter(prefix="/api", tags=["timeline"])


@router.get("/timeline", operation_id="timeline", response_model=tl.TimelineOut, openapi_extra=mcp(read_only=True),
            summary="What happened, is planned or recurs in a period — for someone or something, by kind")
def timeline(since: str | None = Query(None, description="from (partial date ok); default 90 days ago"),
             until: str | None = Query(None, description="to (partial date ok); default 90 days ahead"),
             kinds: list[str] | None = Query(None, description="event kinds, e.g. meal, call, meeting"),
             entity: str | None = Query(None, description="a person, place or group: id or name"),
             status: list[str] | None = Query(None, description="happened, planned, cancelled, scheduled"),
             schedules: bool = Query(True, description="include dates projected from recurring schedules"),
             user: str = Depends(current_user)):
    """In date order, with counts of what happened per kind, the last happened date and the next planned one.
    Planned events whose date passed are marked past_plan (not confirmed); schedule dates have status scheduled."""
    return tl.timeline(user, since, until, kinds, entity, status, schedules)
