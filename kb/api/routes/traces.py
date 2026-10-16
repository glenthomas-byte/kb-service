"""Trace endpoints (plan 2.8). Not traced themselves."""
from fastapi import APIRouter, Depends, Query

from kb import trace
from kb.api.deps import current_user, mcp
from kb.services.errors import not_found

router = APIRouter(prefix="/api/traces", tags=["traces"])
PROMPT_KEYS = {"instructions", "prompt", "raw_response"}


@router.get("", operation_id="recent_traces", openapi_extra=mcp(read_only=True),
            summary="Recent request traces, newest first")
def recent_traces(limit: int = Query(30, ge=1, le=200), kind: str | None = Query(None, description="tool name"),
                  user: str = Depends(current_user)) -> list[dict]:
    return trace.recent(user, limit, kind)


@router.get("/{trace_id}", operation_id="get_trace", openapi_extra=mcp(read_only=True),
            summary="The exact path a request took: every step, what it read and returned, and timing",
            description="Steps are in execution order; `parent` links nested steps. Components: " + "; ".join(
                f"{k} = {v}" for k, v in trace.COMPONENTS.items()))
def get_trace(trace_id: str, include_prompts: bool = Query(True, description="false drops long AI instructions"),
              user: str = Depends(current_user)) -> dict:
    t = trace.load(user, trace_id)
    if t is None:
        raise not_found(f"trace {trace_id}", "list traces with recent_traces")
    if not include_prompts:
        for s in t["step_list"]:
            for part in ("inputs", "output"):
                if isinstance(s.get(part), dict):
                    s[part] = {k: v for k, v in s[part].items() if k not in PROMPT_KEYS}
    return t
