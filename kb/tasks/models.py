"""AI tasks (plan 2.7, D-022): a thinking step any AI can do — the caller's by default."""
from typing import Any, Literal

from pydantic import Field

from kb.schema.models import Id, Model, Timestamp, UserId

TaskStatus = Literal["waiting", "claimed", "done", "failed"]


class LLMTask(Model):
    id: Id
    user_id: UserId
    kind: str
    instructions: str                         # what to do, from kb/prompts/<kind>.md
    prompt_version: str
    input: dict[str, Any]                     # the context, as data (convention 10)
    output_schema: dict[str, Any]             # JSON Schema the result must match
    status: TaskStatus = "waiting"
    executor: str | None = None               # client | server | sampling — who claimed it
    lease_until: Timestamp | None = None
    attempts: int = 0
    result: dict[str, Any] | None = None
    model: str | None = None                  # as reported by the executor
    usage: dict[str, int] | None = None       # tokens, when the executor reports them (Phase 9): input, output
    error: str | None = None
    parent_ref: dict[str, Any] = Field(default_factory=dict)
    created_at: Timestamp
    done_at: Timestamp | None = None
