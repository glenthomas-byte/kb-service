"""AI task endpoints (plan 2.5, D-022) — the caller's AI does the thinking steps through these."""
from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from kb.api.deps import current_user, mcp
from kb.services import tasks
from kb.tasks.models import LLMTask

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.post("/next", operation_id="next_tasks", response_model=tasks.TasksOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Take AI tasks waiting for you to do (your AI does the thinking; the server checks the result)")
def next_tasks(kinds: list[str] | None = Body(None, embed=True, description="only these kinds, e.g. ['extract']"),
               limit: int = Body(5, embed=True, ge=1, le=50),
               sync_run: str | None = Body(None, embed=True, description="during a memsync: its run_id (refused "
                                                                         "once the owner stops it)"),
               user: str = Depends(current_user)):
    """Claims up to `limit` tasks, oldest first, for a limited time (lease). Do each one and call submit_task;
    call release_task for any you cannot do. `still_waiting` says how many remain."""
    from kb.services import sources as sources_svc
    sources_svc.check_run(user, sync_run)
    return tasks.next_tasks(user, kinds, limit)


@router.get("/summary", operation_id="task_summary", response_model=tasks.SummaryOut,
            openapi_extra=mcp(read_only=True), summary="How many AI tasks are waiting, by kind")
def task_summary(user: str = Depends(current_user)):
    return tasks.task_summary(user)


@router.get("/{task_id}", operation_id="get_task", response_model=LLMTask, openapi_extra=mcp(read_only=True),
            summary="One AI task with its status and result")
def get_task(task_id: str, user: str = Depends(current_user)):
    return tasks.get_task(user, task_id)


@router.post("/{task_id}/submit", operation_id="submit_task", response_model=tasks.SubmitOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Submit your result for an AI task you took")
def submit_task(task_id: str, result: dict[str, Any] = Body(..., embed=True, description="JSON matching the task's "
                                                                                         "output_schema"),
                model: str | None = Body(None, embed=True, description="the model that did the task"),
                usage: dict[str, int] | None = Body(None, embed=True, description="optional: tokens used, "
                                                    "{input, output} — shown in quality reports"),
                user: str = Depends(current_user)):
    """The result is checked against output_schema and the task's own rules before anything is saved; a rejected
    result comes back as a validation error listing every problem, and the task stays yours until its lease ends.
    `follow_up_tasks` are new tasks this result created for you."""
    return tasks.submit_task(user, task_id, result, model, usage)


@router.post("/{task_id}/release", operation_id="release_task", response_model=LLMTask,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Give back an AI task you cannot do, so it returns to the queue")
def release_task(task_id: str, user: str = Depends(current_user)):
    return tasks.release_task(user, task_id)


@router.post("/test", operation_id="create_test_task", response_model=tasks.TasksOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Create a test task (reverse a text) to check the AI task round trip works")
def create_test_task(text: str = Body("hello", embed=True, max_length=200), user: str = Depends(current_user)):
    return tasks.create_test_task(user, text)
