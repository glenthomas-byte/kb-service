"""Request tracing (plan 2.8): every request records each step — component, inputs, outputs, notes, timing — so a
trace shows the exact path it took. Saved to users/<id>/traces/YYYY/MM/<trace_id>.json (operational, not in git;
pruned after tracing.keep_days) and streamed to subscribers (the WebSocket).

    with trace.step("entity_match", "look up 'dev'", text="dev") as st:
        st["output"] = ...; st["summary"] = "2 matches"

Steps nest. Everything is a no-op when no trace is active, so the same code runs untraced (CLI, tests, jobs).
A trace starts anonymous and is only emitted and saved once the caller's user is known (set_user)."""
import contextlib
import contextvars
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from kb import config

COMPONENTS = {
    "pipeline": "a stage that runs the steps nested under it",
    "store": "knowledge store: entity files, links, events, git",
    "content": "content store: raw messages, archive, passages",
    "entity_match": "name index lookups: exact, nickname, near-spelling",
    "entity_vectors": "meaning search over things",
    "graph": "reading facts and neighbours",
    "word_index": "keyword search over messages (every tier)",
    "message_vectors": "meaning search over message passages (every tier)",
    "mentions": "which messages involve an entity (mentions index)",
    "context": "which context a question is searched in, and why (D-044, D-046 item 8)",
    "tasks": "AI task queue: created, claimed, submitted, checked",
    "llm": "a language-model call (server executor, Phase 4)",
}

_current: contextvars.ContextVar = contextvars.ContextVar("kb_trace", default=None)
_bus_lock = threading.Lock()
_bus: list = []


def subscribe(fn) -> None:
    with _bus_lock:
        _bus.append(fn)


def unsubscribe(fn) -> None:
    with _bus_lock:
        if fn in _bus:
            _bus.remove(fn)


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _jsonable(x):
    return json.loads(json.dumps(x, default=str))


class Trace:
    def __init__(self, kind: str, inputs: dict, channel: str, request_id: str | None = None):
        self.id = "trc_" + uuid.uuid4().hex[:12]
        self.kind, self.inputs, self.channel, self.request_id = kind, inputs, channel, request_id
        self.user_id: str | None = None
        self.started_at = datetime.now(timezone.utc)
        self.t0 = time.perf_counter()
        self.steps: list[dict] = []
        self.stack: list[dict] = []
        self.status, self.error, self.duration_ms, self.result_ref = "running", None, None, {}
        self._lock = threading.Lock()

    def emit(self, event: dict) -> None:
        if self.user_id is None:
            return
        event = {"trace_id": self.id, "user_id": self.user_id, "request_id": self.request_id, **event}
        with _bus_lock:
            subs = list(_bus)
        for fn in subs:
            try:
                fn(event)
            except Exception:
                pass

    def header(self) -> dict:
        return {"id": self.id, "kind": self.kind, "channel": self.channel, "user_id": self.user_id,
                "request_id": self.request_id, "inputs": self.inputs,
                "started_at": self.started_at.isoformat(), "status": self.status, "error": self.error,
                "duration_ms": self.duration_ms if self.duration_ms is not None else _ms(self.t0),
                "steps": len(self.steps), "components": sorted({s["component"] for s in self.steps}),
                "result_ref": self.result_ref}

    def to_dict(self) -> dict:
        return {**self.header(), "step_list": self.steps}


def current() -> Trace | None:
    return _current.get()


def begin(kind: str, inputs: dict, channel: str, request_id: str | None = None) -> tuple[Trace, contextvars.Token]:
    t = Trace(kind, _jsonable(inputs), channel, request_id)
    return t, _current.set(t)


def set_user(user_id: str) -> None:
    """Called once the caller is identified: the trace becomes visible (events, saving)."""
    t = current()
    if t is not None and t.user_id is None:
        t.user_id = user_id
        t.emit({"type": "trace_start", "trace": t.header()})


def finish(t: Trace, token: contextvars.Token, status: str = "ok", error: str | None = None) -> None:
    t.status, t.error, t.duration_ms = status, error, _ms(t.t0)
    _current.reset(token)
    if t.user_id is None:
        return                                         # never identified (e.g. refused): not saved anywhere
    _save(t)
    t.emit({"type": "trace_end", "trace": t.header()})


@contextlib.contextmanager
def start(kind: str, inputs: dict, channel: str = "internal", user_id: str | None = None):
    """For non-HTTP callers (CLI, jobs): a whole trace as a context manager."""
    t, tok = begin(kind, inputs, channel)
    if user_id:
        set_user(user_id)
    try:
        yield t
    except Exception as e:
        finish(t, tok, "error", f"{type(e).__name__}: {e}"[:500])
        raise
    finish(t, tok)


class _Null(dict):
    """Step stand-in when no trace is active."""


@contextlib.contextmanager
def step(component: str, action: str, **inputs):
    t = current()
    if t is None:
        yield _Null()
        return
    with t._lock:
        s = {"n": len(t.steps) + 1, "parent": t.stack[-1]["n"] if t.stack else None, "depth": len(t.stack),
             "component": component, "action": action, "inputs": _jsonable(inputs), "status": "running",
             "at_ms": _ms(t.t0), "duration_ms": None, "summary": "", "output": None, "notes": []}
        t.steps.append(s)
        t.stack.append(s)
    t.emit({"type": "step_start", "step": dict(s)})
    t0 = time.perf_counter()
    try:
        yield s
        s["status"] = "ok"
    except Exception as e:
        s["status"], s["error"] = "error", f"{type(e).__name__}: {e}"[:500]
        raise
    finally:
        s["duration_ms"] = _ms(t0)
        s["output"] = _jsonable(s["output"])
        if "details" in s:                              # the fuller record a step may keep (the request view)
            s["details"] = _jsonable(s["details"])
        with t._lock:
            if t.stack and t.stack[-1] is s:
                t.stack.pop()
        t.emit({"type": "step_end", "step": dict(s)})


def note(text: str) -> None:
    t = current()
    if t and t.stack:
        t.stack[-1]["notes"].append(text)
        t.emit({"type": "step_note", "n": t.stack[-1]["n"], "note": text})


def set_result(**ref) -> None:
    t = current()
    if t:
        t.result_ref.update(_jsonable(ref))


# ---------------------------------------------------------------- storage
def _dir(user_id: str) -> Path:
    from kb.store.layout import user_root
    return user_root(user_id) / "traces"


def _save(t: Trace) -> None:
    from kb.store import files
    p = _dir(t.user_id) / t.started_at.strftime("%Y") / t.started_at.strftime("%m") / f"{t.id}.json"
    files.write_json(p, t.to_dict())


def _paths(user_id: str) -> list[Path]:
    d = _dir(user_id)
    return sorted(d.glob("*/*/trc_*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []


def load(user_id: str, trace_id: str) -> dict | None:
    for p in _dir(user_id).glob(f"*/*/{trace_id}.json") if _dir(user_id).exists() else []:
        return json.loads(p.read_text())
    return None


def recent(user_id: str, limit: int = 30, kind: str | None = None) -> list[dict]:
    out = []
    for p in _paths(user_id):
        d = json.loads(p.read_text())
        if kind and d["kind"] != kind:
            continue
        d.pop("step_list", None)
        out.append(d)
        if len(out) >= limit:
            break
    return out


def prune(user_id: str, keep_days: int | None = None) -> int:
    keep_days = keep_days if keep_days is not None else int(config.get("tracing", "keep_days", default=30))
    cutoff = time.time() - keep_days * 86400
    n = 0
    for p in _paths(user_id):
        if p.stat().st_mtime < cutoff:
            p.unlink()
            n += 1
    for d in sorted(_dir(user_id).glob("*/*"), reverse=True) if _dir(user_id).exists() else []:
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return n
