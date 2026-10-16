"""Request tracing: records each backend component a request touches, with inputs, outputs and timing.

    with kbtrace.start("ask", {"question": q}, channel="rest") as t:
        with kbtrace.step("keyword_index", "bm25 search", query=q) as s:
            ...
            s["output"] = hits; s["summary"] = "6 passages"

Steps nest (a step opened inside another records it as parent). Events stream to listeners as they happen
(the WebSocket endpoint uses this); finished traces are saved to data/<user>/traces/<id>.json.
No-ops when no trace is active, so instrumented code also runs untraced (e.g. run_samples.py).
"""
import contextlib
import contextvars
import json
import threading
import time
import uuid
from datetime import datetime, timezone

import config

_current: contextvars.ContextVar = contextvars.ContextVar("kb_trace", default=None)
_bus_lock = threading.Lock()
_bus: list = []  # callables receiving every event from every trace (live feed)

COMPONENTS = {
    "pipeline": "orchestration step",
    "store": "knowledge store reads/writes (entities, links, events, sources)",
    "entity_match": "name / alias / first-name / fuzzy matching of entities",
    "entity_vectors": "vector search over entity embeddings",
    "graph": "graph walk: links, neighbours, encounters",
    "keyword_index": "BM25 over original-message passages",
    "passage_vectors": "vector search over original-message passages",
    "fusion": "reciprocal rank fusion of keyword + vector results",
    "reranker": "local cross-encoder re-ranking",
    "llm": "language-model call (Groq)",
}


def subscribe(fn) -> None:
    with _bus_lock:
        _bus.append(fn)


def unsubscribe(fn) -> None:
    with _bus_lock:
        if fn in _bus:
            _bus.remove(fn)


def _now_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


class Trace:
    def __init__(self, kind: str, inputs: dict, channel: str, listener=None):
        self.id = "trc_" + uuid.uuid4().hex[:8]  # own ids: store.py imports this module
        self.kind, self.inputs, self.channel = kind, inputs, channel
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.t0 = time.perf_counter()
        self.steps: list[dict] = []
        self.stack: list[dict] = []
        self.listener = listener
        self.result_ref: dict = {}
        self.status = "running"
        self.error = None

    def emit(self, event: dict) -> None:
        event = {"trace_id": self.id, **event}
        if self.listener:
            self.listener(event)
        with _bus_lock:
            subs = list(_bus)
        for fn in subs:
            try:
                fn(event)
            except Exception:
                pass

    def header(self) -> dict:
        llm = [s for s in self.steps if s["component"] == "llm"]
        return {"id": self.id, "kind": self.kind, "channel": self.channel, "inputs": self.inputs,
                "started_at": self.started_at, "status": self.status, "error": self.error,
                "duration_ms": _now_ms(self.t0) if self.status == "running" else self.duration_ms,
                "steps": len(self.steps), "components": sorted({s["component"] for s in self.steps}),
                "llm_calls": len(llm), "tokens": sum((s.get("output") or {}).get("tokens") or 0 for s in llm),
                "result_ref": self.result_ref}

    def to_dict(self) -> dict:
        return {**self.header(), "step_list": self.steps}


def current() -> Trace | None:
    return _current.get()


@contextlib.contextmanager
def start(kind: str, inputs: dict, channel: str = "rest", listener=None):
    t = Trace(kind, inputs, channel, listener)
    token = _current.set(t)
    t.emit({"type": "trace_start", "trace": t.header()})
    try:
        yield t
        t.status = "ok"
    except Exception as e:
        t.status, t.error = "error", f"{type(e).__name__}: {e}"[:500]
        raise
    finally:
        t.duration_ms = _now_ms(t.t0)
        _current.reset(token)
        _save(t)
        t.emit({"type": "trace_end", "trace": t.header()})


class _Null(dict):
    """Step stand-in when no trace is active: accepts writes, records nothing."""


@contextlib.contextmanager
def step(component: str, action: str, **inputs):
    t = current()
    if t is None:
        yield _Null()
        return
    s = {"n": len(t.steps) + 1, "parent": t.stack[-1]["n"] if t.stack else None, "depth": len(t.stack),
         "component": component, "action": action, "inputs": inputs, "status": "running",
         "at_ms": _now_ms(t.t0), "duration_ms": None, "summary": "", "output": None, "notes": []}
    t.steps.append(s)
    t.stack.append(s)
    t.emit({"type": "step_start", "step": _public(s)})
    t0 = time.perf_counter()
    try:
        yield s
        s["status"] = "ok"
    except Exception as e:
        s["status"], s["error"] = "error", f"{type(e).__name__}: {e}"[:500]
        raise
    finally:
        s["duration_ms"] = _now_ms(t0)
        t.stack.pop()
        t.emit({"type": "step_end", "step": _public(s)})


def note(text: str) -> None:
    """Attach a remark to the innermost open step (retries, fallbacks, thresholds)."""
    t = current()
    if t and t.stack:
        t.stack[-1]["notes"].append(text)
        t.emit({"type": "step_note", "n": t.stack[-1]["n"], "note": text})


def set_result(**ref) -> None:
    t = current()
    if t:
        t.result_ref.update(ref)


def _public(s: dict) -> dict:
    return json.loads(json.dumps(s, default=str))


def _dir():
    d = config.DATA_DIR / "glen" / "traces"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save(t: Trace) -> None:
    (_dir() / f"{t.id}.json").write_text(json.dumps(t.to_dict(), default=str, ensure_ascii=False))


def load(trace_id: str) -> dict | None:
    p = _dir() / f"{trace_id}.json"
    return json.loads(p.read_text()) if p.exists() else None


def recent(limit: int = 50) -> list[dict]:
    files = sorted(_dir().glob("trc_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for p in files:
        d = json.loads(p.read_text())
        d.pop("step_list", None)
        out.append(d)
    return out
