"""Task queue (plan 2.7, D-022): users/<id>/tasks/open/<id>.json while waiting or claimed, moved to
tasks/done/YYYY/MM/<id>.json when finished. Operational state: not knowledge, not content, not in git.
All changes happen under the tasks lock, so two callers never claim the same task."""
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from jsonschema import Draft202012Validator

from kb import config, timeutil
from kb.ids import uuid7
from kb.services.errors import KbError
from kb.store import files
from kb.store.layout import user_root
from kb.tasks import kinds as kinds_mod
from kb.tasks.models import LLMTask


@dataclass(frozen=True)
class TaskPaths:
    root: Path

    @classmethod
    def for_user(cls, user_id: str) -> "TaskPaths":
        return cls(user_root(user_id) / "tasks")

    @property
    def open(self) -> Path: return self.root / "open"
    @property
    def done(self) -> Path: return self.root / "done"

    def open_path(self, task_id: str) -> Path:
        return self.open / f"{task_id}.json"

    def done_path(self, t: LLMTask) -> Path:
        ts = t.done_at or t.created_at
        return self.done / ts.strftime("%Y") / ts.strftime("%m") / f"{t.id}.json"


@dataclass
class SubmitOutcome:
    task: LLMTask
    follow_up: list[LLMTask] = field(default_factory=list)


def _lease() -> timedelta:
    return timedelta(seconds=int(config.get("llm_tasks", "lease_seconds", default=600)))


def _max_attempts() -> int:
    return int(config.get("llm_tasks", "max_attempts", default=3))


def _read(p: Path) -> LLMTask:
    return files.read_json(p, LLMTask)


def _open_tasks(tp: TaskPaths) -> list[LLMTask]:
    return sorted((_read(p) for p in tp.open.glob("*.json")), key=lambda t: t.id) if tp.open.exists() else []


def _finish(tp: TaskPaths, t: LLMTask) -> None:
    files.write_json(tp.done_path(t), t)
    tp.open_path(t.id).unlink(missing_ok=True)


def _expire(tp: TaskPaths, now) -> int:
    """Claimed tasks past their lease go back to waiting; after max_attempts they fail."""
    n = 0
    for t in _open_tasks(tp):
        if t.status == "claimed" and t.lease_until and t.lease_until < now:
            n += 1
            if t.attempts >= _max_attempts():
                t.status, t.error, t.done_at = "failed", f"lease expired {t.attempts} times", now
                _finish(tp, t)
            else:
                t.status, t.executor, t.lease_until = "waiting", None, None
                files.write_json(tp.open_path(t.id), t)
    return n


# ---------------------------------------------------------------- operations
def create(user_id: str, kind: str, input: dict, parent_ref: dict | None = None) -> LLMTask:
    k = kinds_mod.get(kind)
    if k is None:
        raise KbError("validation", f"unknown task kind {kind!r}", f"known kinds: {', '.join(kinds_mod.names())}")
    text, version = k.instructions()
    from kb import contexts
    if (limit := contexts.key_contexts()) is not None:     # made for an app limited to these (D-057 step 4)
        parent_ref = {**(parent_ref or {}), "key_contexts": sorted(limit)}
    t = LLMTask(id=uuid7(), user_id=user_id, kind=kind, instructions=text, prompt_version=version, input=input,
                output_schema=k.output_schema, parent_ref=parent_ref or {}, created_at=timeutil.now_utc())
    tp = TaskPaths.for_user(user_id)
    with files.UserLock(tp.root):
        files.write_json(tp.open_path(t.id), t)
    return t


def claim(user_id: str, kinds: list[str] | None = None, limit: int = 5, executor: str = "client",
          task_ids: list[str] | None = None, allow=None) -> list[LLMTask]:
    """Claim up to `limit` waiting tasks (oldest first), or exactly `task_ids`. Sets a lease. allow: only tasks
    it passes (an app's contexts, D-057 step 4)."""
    tp = TaskPaths.for_user(user_id)
    now = timeutil.now_utc()
    out = []
    with files.UserLock(tp.root):
        _expire(tp, now)
        for t in _open_tasks(tp):
            if len(out) >= limit:
                break
            if t.status != "waiting" or (kinds and t.kind not in kinds) or (task_ids and t.id not in task_ids):
                continue
            if allow is not None and not allow(t):
                continue
            t.status, t.executor, t.lease_until, t.attempts = "claimed", executor, now + _lease(), t.attempts + 1
            files.write_json(tp.open_path(t.id), t)
            out.append(t)
    return out


def get(user_id: str, task_id: str) -> LLMTask:
    tp = TaskPaths.for_user(user_id)
    p = tp.open_path(task_id)
    if p.exists():
        return _read(p)
    for q in tp.done.glob(f"*/*/{task_id}.json") if tp.done.exists() else []:
        return _read(q)
    raise KbError("not_found", f"task {task_id} not found", "call next_tasks to get tasks to work on")


def check_result(t: LLMTask, result: dict) -> list[str]:
    errors = [f"{'/'.join(str(x) for x in e.absolute_path) or 'result'}: {e.message}"
              for e in sorted(Draft202012Validator(t.output_schema).iter_errors(result), key=lambda e: list(e.path))]
    if errors:
        return errors
    k = kinds_mod.get(t.kind)
    return k.validate(result, t) if k else [f"task kind {t.kind!r} is no longer registered"]


def submit(user_id: str, task_id: str, result: dict, model: str | None = None,
           usage: dict[str, int] | None = None) -> SubmitOutcome:
    """Validate and record a result; run the kind's next step. Invalid results leave the task claimed."""
    tp = TaskPaths.for_user(user_id)
    now = timeutil.now_utc()
    with files.UserLock(tp.root):
        t = get(user_id, task_id)
        if t.status == "done":
            if t.result == result:
                return SubmitOutcome(task=t)                   # idempotent resubmission
            raise KbError("conflict", f"task {task_id} is already done with a different result")
        if t.status == "failed":
            raise KbError("conflict", f"task {task_id} has failed ({t.error})", "it can no longer be submitted")
        if t.status == "waiting":
            raise KbError("conflict", f"task {task_id} is not claimed", "claim it with next_tasks first")
        from kb import trace
        with trace.step("tasks", f"check result of {t.kind} task", task_id=t.id, model=model) as st:
            errors = check_result(t, result)
            st["output"] = {"errors": errors}
            st["summary"] = "accepted" if not errors else f"rejected: {len(errors)} problems"
        if errors:
            raise KbError("validation", "result rejected: " + "; ".join(errors),
                          "fix the result to match output_schema and submit again before the lease ends")
        t.status, t.result, t.model, t.done_at = "done", result, model, now
        t.usage = {k: int(v) for k, v in (usage or {}).items() if k in ("input", "output") and int(v) >= 0} or None
        _finish(tp, t)
    k = kinds_mod.get(t.kind)
    try:
        follow = k.on_done(user_id, t) if k else []
    except Exception as e:                    # storing failed: the task goes back to the caller to fix and resubmit
        with files.UserLock(tp.root):
            tp.done_path(t).unlink(missing_ok=True)
            t.status, t.result, t.done_at = "claimed", None, None
            t.lease_until = max(t.lease_until or now, now + _lease())
            files.write_json(tp.open_path(t.id), t)
        msg = e.message if isinstance(e, KbError) else f"{type(e).__name__}: {e}"
        raise KbError("validation", f"the result could not be stored: {msg}"[:500],
                      "fix the result and submit again; the task is still yours") from e
    return SubmitOutcome(task=t, follow_up=follow)


def release(user_id: str, task_id: str, note: str | None = None) -> LLMTask:
    """Back to waiting; `note` is kept as the task's error (e.g. why the server executor gave it back)."""
    tp = TaskPaths.for_user(user_id)
    with files.UserLock(tp.root):
        t = get(user_id, task_id)
        if t.status != "claimed":
            raise KbError("conflict", f"task {task_id} is {t.status}, not claimed")
        t.status, t.executor, t.lease_until = "waiting", None, None
        if note:
            t.error = note[:500]
        files.write_json(tp.open_path(t.id), t)
    return t


def expire(user_id: str) -> int:
    """Claimed tasks past their lease go back to waiting (or fail after max_attempts). Returns how many."""
    tp = TaskPaths.for_user(user_id)
    if not tp.open.exists():
        return 0
    with files.UserLock(tp.root):
        return _expire(tp, timeutil.now_utc())


def open_parent_ids(user_id: str, kind: str, key: str) -> set[str]:
    """Ids listed under parent_ref[key] by open (waiting or claimed) tasks of a kind, e.g. the messages that
    already have a triage task."""
    tp = TaskPaths.for_user(user_id)
    out: set[str] = set()
    for t in _open_tasks(tp):
        if t.kind == kind:
            out.update(t.parent_ref.get(key, []))
    return out


def summary(user_id: str, allow=None) -> dict:
    """Counts of open tasks by kind and status (e.g. "120 waiting"); allow: only tasks it passes."""
    tp = TaskPaths.for_user(user_id)
    with files.UserLock(tp.root):
        _expire(tp, timeutil.now_utc())
        out: dict[str, dict[str, int]] = {}
        for t in _open_tasks(tp):
            if allow is not None and not allow(t):
                continue
            out.setdefault(t.kind, {}).setdefault(t.status, 0)
            out[t.kind][t.status] += 1
    return out
