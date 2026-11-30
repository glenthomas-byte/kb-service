"""Read endpoints (plan 2.5). Thin: each calls one service function."""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query

from kb.api.deps import current_user, mcp
from kb.services import overview as overview_svc
from kb.services import entry_view, read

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


@router.get("/nodes/{id}/page", operation_id="node_page", response_model=read.NodePageOut,
            openapi_extra=mcp(read_only=True), summary="One entry as a readable page, built when asked for")
def node_page(id: str, user: str = Depends(current_user)):
    return read.node_page(user, id)


@router.get("/nodes/{id}/view", operation_id="node_view", response_model=entry_view.EntryViewOut,
            openapi_extra=mcp(read_only=True), summary="One entry with cards for everything linked to it (web)")
def node_view(id: str, user: str = Depends(current_user)):
    return entry_view.entry_view(user, id)


@router.get("/schema", operation_id="schema_get", response_model=read.SchemaOut, openapi_extra=mcp(read_only=True),
            summary="The types of things and relations this memory uses")
def schema_get(user: str = Depends(current_user)):
    return read.schema_get(user)


# ---------------------------------------------------------------- for the web app (plan 11.3)
@router.get("/overview", operation_id="overview", response_model=overview_svc.OverviewOut,
            openapi_extra=mcp(read_only=True), summary="An overview of this memory: counts, what waits, jobs, backups")
def overview(user: str = Depends(current_user)):
    """Entries by type, facts, events, messages by stage, items waiting for the owner by flag, unconfirmed claims,
    AI tasks by kind, background jobs (last run), backups and connectors."""
    return overview_svc.overview(user)


@router.get("/nodes", operation_id="list_nodes", response_model=overview_svc.NodesOut,
            openapi_extra=mcp(read_only=True), summary="List entries, by type, recently changed first or by name")
def list_nodes(type: str | None = Query(None, description="e.g. person; see schema_get"),
               q: str | None = Query(None, max_length=200, description="part of a name or nickname"),
               sort: Literal["updated", "name"] = Query("updated"), limit: int = Query(50, ge=1, le=200),
               cursor: str | None = Query(None),
               context: str | None = Query(None, max_length=40, description="one context's entries ('all': every "
                                                                             "one but the private ones)"),
               user: str = Depends(current_user)):
    """To look something up by name, nickname or meaning, find is better; this lists. Page with next_cursor."""
    return overview_svc.list_nodes(user, type, q, sort, limit, cursor, context)


@router.get("/answers", operation_id="list_answers", response_model=overview_svc.AnswersOut,
            openapi_extra=mcp(read_only=True), summary="Answers recorded earlier, newest first")
def list_answers(limit: int = Query(20, ge=1, le=100), cursor: str | None = Query(None),
                 q: str | None = Query(None, max_length=200, description="words in the question or answer"),
                 user: str = Depends(current_user)):
    """Each with its question, first line, confidence and how many items it cited; get_answer has the whole."""
    return overview_svc.list_answers(user, limit, cursor, q)
