"""Sources and sync runs (D-053). Thin: each calls one service function."""
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends

from kb.api.deps import current_user, mcp
from kb.services import sources as svc

router = APIRouter(prefix="/api", tags=["sources"])


@router.get("/sources", operation_id="sources", response_model=svc.SourcesOut, openapi_extra=mcp(read_only=True),
            summary="The owner's sources: what to pull into memory (Slack channels, Gmail labels, calendars, …), "
                    "each with where it reached")
def sources(user: str = Depends(current_user)):
    return svc.list_sources(user)


@router.post("/sources", operation_id="source_change", response_model=svc.SourcesOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Add, change, pause, resume or remove a source, on the owner's word")
def source_change(action: Literal["add", "update", "pause", "resume", "remove", "rule_add", "rule_remove", "rule_up",
                                  "rule_down", "apply_rules"] = Body(..., embed=True),
                  id: str | None = Body(None, embed=True, description="the source (all actions but add)"),
                  type: Literal["slack", "gmail", "calendar", "general"] | None = Body(
                      None, embed=True, description="add only: slack, gmail, calendar, or general (anything else)"),
                  name: str | None = Body(None, embed=True, max_length=200, description="e.g. 'Work Slack'"),
                  settings: dict[str, Any] | None = Body(None, embed=True, description=(
                      "slack {workspace, channels[]}; gmail {account, labels[], query, skip[]}; calendar {account, "
                      "calendars[]}; general {what (in plain words), label}")),
                  start: str | None = Body(None, embed=True, description="how far back the first pull goes: 'all' "
                                                                          "(default) or YYYY-MM-DD"),
                  server_access: dict[str, Any] | None = Body(None, embed=True, description="not accepted yet: "
                                                              "sign-ins for scheduled server runs come later"),
                  context: str | None = Body(None, embed=True, max_length=40, description=(
                      "the owner's context everything it brings is filed under (required to add; see sources)")),
                  rule: dict[str, Any] | None = Body(None, embed=True, description=(
                      "rule_add: {when: {from|to|label|channel|subject|text: [values]}, context} — every condition "
                      "given must hold, any of its values; first matching rule wins (D-056)")),
                  rule_id: str | None = Body(None, embed=True, description="rule_remove / rule_up / rule_down"),
                  user: str = Depends(current_user)):
    return svc.change_source(user, action, id, type, name, settings, start, server_access, context, rule, rule_id)


@router.post("/sync", operation_id="sync", response_model=svc.SyncOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="A memsync run: start (returns the sources to pull), progress, finish, stop (/memstop), status")
def sync(action: Literal["start", "progress", "finish", "stop", "status"] = Body(..., embed=True),
         run_id: str | None = Body(None, embed=True, description="progress / finish: the id start returned"),
         source_id: str | None = Body(None, embed=True, description="progress: the source pulled"),
         positions: dict[str, str] | None = Body(None, embed=True, description=(
             "progress: where each part reached, e.g. {'#pricing': '1792092624.882739'} or {'mail': '2026-11-24'}")),
         summary: dict[str, Any] | None = Body(None, embed=True, description="finish: what was done, e.g. {pulled: "
                                               "{...}, tasks_done: 12, skipped: ['jira: no connection']}"),
         by: str | None = Body(None, embed=True, max_length=80, description="start: the app running it"),
         user: str = Depends(current_user)):
    return svc.sync(user, action, run_id, source_id, positions, summary, by)
