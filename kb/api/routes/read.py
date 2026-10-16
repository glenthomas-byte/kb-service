"""Read endpoints (plan 2.5). Thin: each calls one service function."""
from datetime import datetime

from fastapi import APIRouter, Depends, Query

from kb.api.deps import current_user, mcp
from kb.services import read

router = APIRouter(prefix="/api", tags=["read"])


@router.get("/find", operation_id="find", response_model=read.FindOut, openapi_extra=mcp(read_only=True),
            summary="Find things in memory by name, nickname or meaning")
def find(name: str = Query(..., min_length=1, max_length=200, description="name or alias as written, e.g. 'Dev'"),
         type: str | None = Query(None, description="entity type to prefer, e.g. person; see schema_get"),
         limit: int = Query(10, ge=1, le=100),
         use_vectors: bool = Query(True, description="add meaning matches when fewer than 3 name matches"),
         user: str = Depends(current_user)):
    """Exact name or alias first, then names that start the same (possible nicknames), then near-spellings;
    meaning search fills in when there are fewer than 3. Each match says how it matched."""
    return read.find(user, name, type, limit, use_vectors)


@router.get("/nodes/{id}", operation_id="get_node", response_model=read.NodeOut, openapi_extra=mcp(read_only=True),
            summary="Everything known about one thing: its facts, encounters and sources")
def get_node(id: str, include_closed_links: bool = Query(False, description="include facts that have ended or were "
                                                                            "retracted"),
             include_encounters: bool = Query(True),
             as_of: datetime | None = Query(None, description="what was believed at this time (ISO, with timezone)"),
             user: str = Depends(current_user)):
    """By default only current facts. A merged id redirects to the entity it was merged into."""
    return read.get_node(user, id, include_closed_links, include_encounters, as_of)


@router.get("/schema", operation_id="schema_get", response_model=read.SchemaOut, openapi_extra=mcp(read_only=True),
            summary="The types of things and relations this memory uses")
def schema_get(user: str = Depends(current_user)):
    return read.schema_get(user)
