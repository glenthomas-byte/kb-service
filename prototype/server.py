"""FastAPI app — the single entry point to the prototype (D-013).
REST endpoints under /api; the same endpoints are MCP tools at /mcp (mcp_bridge.py). The web UI (../web) uses
/api plus a WebSocket at /ws that streams each request's trace (kbtrace.py) step by step while it runs.

run:                  .venv/bin/uvicorn server:app --port 8765
add to Claude Code:   claude mcp add --transport http kb-proto http://127.0.0.1:8765/mcp
"""
import asyncio
from datetime import datetime, timezone

import anyio
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import config
import kbtrace
from mcp_bridge import mount_mcp
import pipeline
import query_plan as qp
import schema
import retrieve
from llm import LLMError
from report import stats
from store import LOCK, Store, now

store = Store()
app = FastAPI(title="kb-proto", version="0.2.0",
              description="Prototype personal knowledge base: capture, review, browse, ask.")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5190", "http://127.0.0.1:5190"],
                   allow_methods=["*"], allow_headers=["*"])


# ---------------------------------------------------------------- helpers
def render_proposal(p: dict) -> dict:
    def name(ref):
        if ref.startswith("new:"):
            return next((e["name"] for e in p["entities"] if "new:" + e["ref"] == ref), ref) + " (new)"
        e = store.entity(ref)
        return e["name"] if e else ref
    src = store.d["sources"][p["source_id"]]
    return {
        "id": p["id"], "status": p["status"], "decision": p["decision"], "decision_note": p.get("decision_note"),
        "flags": p["flags"], "would_auto_confirm": p["would_auto_confirm"], "needs_review_b": p["needs_review_b"],
        "source": {"id": src["id"], "channel": src["channel"], "domain": src["domain_truth"],
                   "received_at": src["received_at"], "title": src.get("title"), "text": src["text"][:3000]},
        "entities": [{"ref": e["ref"], "decision": e["decision"], "type": e["type"], "name": e["name"],
                      "existing_id": e["existing_id"], "attributes": e["attributes"],
                      "possible_same_as": [{"id": i, "name": (store.entity(i) or {}).get("name")} for i in e["possible_same_as"]],
                      "same_as_reason": e["same_as_reason"]} for e in p["entities"]],
        "links": [{"index": i, "fact": f"{name(l['from'])} -[{l['type']}]-> {name(l['to'])}",
                   "attributes": l["attributes"], "valid_from": l["valid_from"], "valid_to": l["valid_to"],
                   "confidence": l["confidence"], "evidence": l["evidence"]} for i, l in enumerate(p["links"])],
        "invalidations": [{"index": i, "action": x["action"], "at": x["at"], "reason": x["reason"],
                           "link": store.link_line(store.d["links"][x["link_id"]]) if x["link_id"] in store.d["links"] else x["link_id"]}
                          for i, x in enumerate(p["invalidations"])],
        "events": [_event_row(ev, p) for ev in p["events"]], "dropped": p["dropped"], "warnings": p["warnings"],
        "edited_out": p.get("edited_out"), "no_facts_reason": p.get("no_facts_reason"), "trace_id": p.get("trace_id"),
    }


def _event_row(ev: dict, p: dict | None = None) -> dict:
    def name(ref):
        if ref.startswith("new:") and p:
            return next((e["name"] for e in p["entities"] if "new:" + e["ref"] == ref), ref)
        return (store.entity(ref) or {}).get("name", ref)
    return {**ev, "people": [name(x) for x in ev["participants"]],
            "context_name": name(ev["context"]) if ev.get("context") else None}


def _proposal(pid: str) -> dict:
    if pid not in store.d["proposals"]:
        raise HTTPException(404, f"no proposal {pid}")
    return store.d["proposals"][pid]


def _entity_row(e: dict) -> dict:
    return {"id": e["id"], "type": e["type"], "name": e["name"], "aliases": e["aliases"],
            "links": len(store.links_of(e["id"])), "updated_at": e["updated_at"]}


def _llm(fn, *a):
    """Run a call that uses the LLM; turn provider failures into a 502 with the reason."""
    try:
        return fn(*a)
    except LLMError as e:
        raise HTTPException(502, f"LLM call failed: {e}")
    except Exception as e:  # DailyLimit / NetworkDown surface here too
        if type(e).__name__ in ("DailyLimit", "NetworkDown"):
            raise HTTPException(503, f"{type(e).__name__}: {e}")
        raise


# ---------------------------------------------------------------- request bodies
class CaptureIn(BaseModel):
    text: str
    domain: str = "personal"


class AskIn(BaseModel):
    question: str
    as_of: str | None = None
    search_messages: bool = Field(True, description="also search the original messages as a backup to stored facts (D-016); false = stored facts only")


class PlanIn(BaseModel):
    plan: qp.QueryPlan
    search_messages: bool = Field(True, description="also search the original messages as a backup to stored facts (D-016); false = stored facts only")


class NoteIn(BaseModel):
    note: str | None = None


class EditIn(BaseModel):
    drop_links: list[int] = []
    drop_entities: list[str] = []
    drop_invalidations: list[int] = []
    note: str | None = None


class MergeIn(BaseModel):
    keep_id: str
    drop_id: str
    reason: str | None = None


# ---------------------------------------------------------------- endpoints
@app.get("/health")
def health():
    return {"status": "ready", "mode": config.MODE, "user": "glen",
            "entities": len(store.entities()), "sources": len(store.d["sources"]),
            "open_reviews": sum(1 for p in store.d["proposals"].values()
                                if p["has_content"] and not p["would_auto_confirm"] and p["decision"] is None)}


@app.post("/api/capture", operation_id="capture", summary="Store a note and extract facts from it")
def api_capture(body: CaptureIn, x_kb_channel: str | None = Header(None, include_in_schema=False)):
    """domain: personal | business. Returns the triage result, the proposal (facts learned) and a trace_id
    (see get_trace for the exact path taken)."""
    return do_capture(body.text, body.domain, x_kb_channel or "rest")


def do_capture(text: str, domain: str, channel: str, listener=None) -> dict:
    if domain not in ("personal", "business"):
        raise HTTPException(422, "domain must be personal or business")
    if not text.strip():
        raise HTTPException(422, "text is empty")
    with kbtrace.start("capture", {"text": text[:1000], "domain": domain}, channel, listener) as t:
        s = pipeline.ingest(store, text, "chat", domain, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if s["tier"] != "inbox":
            kbtrace.set_result(source_id=s["id"], duplicate=True)
            return {"source_id": s["id"], "duplicate": True, "tier": s["tier"], "proposal": None, "trace_id": t.id}
        r = _llm(pipeline.process, store, s["id"])
        p = r["proposal"]
        kbtrace.set_result(source_id=s["id"])
        return {"source_id": s["id"], "duplicate": False, "triage": r["triage"],
                "proposal": None if p is None else render_proposal(p), "trace_id": t.id}


@app.get("/api/review", operation_id="review_queue", summary="Proposals the plan's policy would hold for review (option-B items first)")
def api_review(limit: int = 50, include_decided: bool = False):
    """Items flagged needs_review_b are the ones option B would also hold; show those first."""
    ps = [p for p in store.d["proposals"].values() if p["has_content"] and not p["would_auto_confirm"]
          and (include_decided or p["decision"] is None)]
    ps.sort(key=lambda p: (not p["needs_review_b"], store.d["sources"][p["source_id"]]["received_at"]))
    rows = []
    for p in ps[:limit]:
        s = store.d["sources"][p["source_id"]]
        rows.append({"id": p["id"], "source": s.get("title") or s["text"][:60], "domain": s["domain_truth"],
                     "received_at": s["received_at"][:10], "flags": p["flags"], "needs_review_b": p["needs_review_b"],
                     "decision": p["decision"], "entities": len(p["entities"]), "links": len(p["links"]),
                     "invalidations": len(p["invalidations"])})
    return {"total_needing_review_plan_policy": len(ps),
            "total_needing_review_option_b": sum(p["needs_review_b"] for p in ps), "items": rows}


@app.get("/api/proposals/{proposal_id}", operation_id="show_proposal", summary="Full proposal with source text, facts, evidence and flags")
def api_proposal(proposal_id: str):
    return render_proposal(_proposal(proposal_id))


@app.post("/api/proposals/{proposal_id}/accept", operation_id="accept", summary="Accept a proposal as-is")
def api_accept(proposal_id: str, body: NoteIn = NoteIn()):
    _proposal(proposal_id)
    return render_proposal(pipeline.accept(store, proposal_id, body.note))


@app.post("/api/proposals/{proposal_id}/edit", operation_id="edit", summary="Accept after removing wrong items")
def api_edit(proposal_id: str, body: EditIn):
    """drop_links / drop_invalidations: the `index` values shown by show_proposal; drop_entities: `ref` values of new things."""
    _proposal(proposal_id)
    return render_proposal(pipeline.edit(store, proposal_id, body.drop_links, body.drop_entities,
                                         body.drop_invalidations, body.note))


@app.post("/api/proposals/{proposal_id}/reject", operation_id="reject", summary="Reject a proposal; everything it changed is undone")
def api_reject(proposal_id: str, body: NoteIn = NoteIn()):
    """note: the reason."""
    _proposal(proposal_id)
    return render_proposal(pipeline.reject(store, proposal_id, body.note))


@app.post("/api/merge", operation_id="merge", summary="Merge two entities that are the same thing")
def api_merge(body: MergeIn):
    """drop_id is retired and forwards to keep_id; its links, aliases and encounters move to keep_id."""
    for i in (body.keep_id, body.drop_id):
        if i not in store.d["entities"]:
            raise HTTPException(404, f"no entity {i}")
    if body.keep_id == body.drop_id:
        raise HTTPException(422, "keep_id and drop_id are the same")
    return pipeline.merge(store, body.keep_id, body.drop_id, body.reason)


@app.get("/api/duplicates", operation_id="duplicates", summary="Suspected duplicate entities awaiting a merge decision")
def api_duplicates():
    out = []
    for x in store.d["identity_links"]:
        if x["status"] != "suspected":
            continue
        a, b = store.entity(x["a"]), store.entity(x["b"])
        if a and b and a["id"] != b["id"]:
            out.append({"id": x["id"], "reason": x["reason"], "proposal_id": x["proposal_id"],
                        "a": _entity_row(a), "b": _entity_row(b)})
    return out


@app.post("/api/duplicates/{identity_link_id}/dismiss", operation_id="not_duplicate", summary="Mark a suspected duplicate as two different things")
def api_dismiss(identity_link_id: str, body: NoteIn = NoteIn()):
    with LOCK:
        x = next((x for x in store.d["identity_links"] if x["id"] == identity_link_id), None)
        if not x:
            raise HTTPException(404, f"no identity link {identity_link_id}")
        x.update(status="not_same", decided_at=now(), decision_note=body.note)
        store.save()
    return x


@app.get("/api/find", operation_id="find", summary="Find entities by name, alias or meaning")
def api_find(name: str, limit: int = 10):
    return retrieve.find(store, name, limit)


@app.get("/api/entities", operation_id="list_entities", summary="Browse entities")
def api_entities(type: str | None = None, q: str | None = None, limit: int = 200):
    es = store.entities()
    if type:
        es = [e for e in es if e["type"] == type]
    if q:
        ql = q.lower()
        es = [e for e in es if ql in e["name"].lower() or any(ql in a.lower() for a in e["aliases"])]
    es.sort(key=lambda e: e["name"].lower())
    return {"total": len(es), "items": [_entity_row(e) for e in es[:limit]]}


@app.get("/api/entities/{id_or_name}", operation_id="get_entity", summary="Everything known about one entity (by id or name)")
def api_entity(id_or_name: str):
    """Includes ended and never-true facts, encounters and suspected duplicates."""
    e = store.entity(id_or_name)
    if not e:
        hits = retrieve.find(store, id_or_name, limit=1)
        e = store.entity(hits[0]["id"]) if hits else None
    if not e:
        raise HTTPException(404, f"nothing found for {id_or_name}")
    evs = [ev for ev in store.d["events"] if e["id"] in ev["participants"] or ev.get("context") == e["id"]]
    dup = [x for x in store.d["identity_links"] if e["id"] in (x["a"], x["b"]) and x["status"] == "suspected"]
    links = []
    for l in store.links_of(e["id"], include_inactive=True):
        other = store.entity(l["to_id"] if l["from_id"] == e["id"] else l["from_id"]) or {}
        links.append({**l, "line": store.link_line(l), "direction": "out" if l["from_id"] == e["id"] else "in",
                      "other": {"id": other.get("id"), "name": other.get("name"), "type": other.get("type")}})
    return {"entity": e, "card": store.card(e, include_inactive=True), "links": links,
            "encounters": [_event_row(ev) for ev in evs[-20:]], "suspected_duplicates": dup}


@app.post("/api/ask", operation_id="ask", summary="Answer a question from memory with cited sources")
def api_ask(body: AskIn, x_kb_channel: str | None = Header(None, include_in_schema=False)):
    """The server breaks the question down (one small LLM call), retrieves, and writes the answer.
    as_of: YYYY-MM-DD to answer as things stood on that date. Relay the cited source ids to the user.
    To save server tokens, build the breakdown yourself (see query_schema) and use ask_structured or retrieve."""
    return do_ask(body.question, body.as_of, x_kb_channel or "rest", search_messages=body.search_messages)


def do_ask(question: str, as_of: str | None, channel: str, listener=None, search_messages: bool = True) -> dict:
    if not question.strip():
        raise HTTPException(422, "question is empty")
    with kbtrace.start("ask", {"question": question, "as_of": as_of, "search_messages": search_messages}, channel, listener):
        return _llm(retrieve.ask, store, question, as_of, search_messages)


@app.post("/api/ask_structured", operation_id="ask_structured",
          summary="Answer from a breakdown you supply (skips the server's breakdown LLM call)")
def api_ask_structured(body: PlanIn, x_kb_channel: str | None = Header(None, include_in_schema=False)):
    """plan: the question broken down into mentions, what is asked and constraints — see query_schema for the
    format, vocabulary and examples. The server validates it (problems come back as plan_warnings), retrieves,
    and writes the answer with one LLM call."""
    return do_ask_structured(body.plan.model_dump(by_alias=True), x_kb_channel or "rest",
                             search_messages=body.search_messages)


def do_ask_structured(plan: dict, channel: str, listener=None, search_messages: bool = True) -> dict:
    with kbtrace.start("ask_structured", {"question": plan.get("question", ""), "search_messages": search_messages},
                       channel, listener):
        return _llm(retrieve.ask_structured, store, plan, search_messages)


@app.post("/api/retrieve", operation_id="retrieve",
          summary="Return the material an answer would be built from, for a breakdown you supply — no server LLM")
def api_retrieve(body: PlanIn, x_kb_channel: str | None = Header(None, include_in_schema=False)):
    """plan: see query_schema. Returns resolved mentions (what each name matched and why), the facts kept (and how
    many were excluded and why), encounters, source excerpts and original-message passages, each with source ids.
    Write the answer yourself from this material and cite the source ids."""
    return do_retrieve(body.plan.model_dump(by_alias=True), x_kb_channel or "rest", search_messages=body.search_messages)


def do_retrieve(plan: dict, channel: str, listener=None, search_messages: bool = True) -> dict:
    with kbtrace.start("retrieve", {"question": plan.get("question", ""), "search_messages": search_messages},
                       channel, listener):
        return retrieve.retrieve(store, plan, search_messages)


@app.get("/api/query_schema", operation_id="query_schema",
         summary="How to break a question down for ask_structured / retrieve: format, vocabulary, examples")
def api_query_schema():
    return {
        "version": qp.PLAN_VERSION,
        "how_to": ("Fill mentions with the things named in the question (type from entity_types when clear), ask with "
                   "what is being asked (relation from link_types if one fits), and constraints: time = when the "
                   "answer was TRUE or HAPPENED; message_time = only when asking what was SAID/WRITTEN at a time. "
                   "Dates are ISO and may be partial (2026-06). Use 'me' for the user."),
        "json_schema": qp.QueryPlan.model_json_schema(by_alias=True),
        "entity_types": schema.ENTITY_TYPES,
        "link_types": {k: {"from": f, "to": t, "meaning": d} for k, (f, t, d) in schema.LINK_TYPES.items()},
        "channels": qp.CHANNELS, "answer_shapes": qp.ANSWER_SHAPES, "statuses": qp.STATUSES,
        "examples": qp.EXAMPLES,
    }


@app.get("/api/traces", operation_id="recent_traces", summary="Recent request traces (ask / capture), newest first")
def api_traces(limit: int = 30):
    return kbtrace.recent(limit)


@app.get("/api/traces/{trace_id}", operation_id="get_trace",
         summary="Exact path a request took: every component queried, what it retrieved, scores, prompts, timing",
         description="Steps are in execution order; `parent` links nested steps. Components: "
                     + ", ".join(kbtrace.COMPONENTS) + ". include_prompts=false drops full LLM prompts and "
                     "responses (they are large).")
def api_trace(trace_id: str, include_prompts: bool = True):
    t = kbtrace.load(trace_id)
    if not t:
        raise HTTPException(404, f"no trace {trace_id}")
    if not include_prompts:
        for st in t["step_list"]:
            if st["component"] == "llm" and st.get("output"):
                st["output"] = {k: v for k, v in st["output"].items() if k not in ("prompt", "raw_response")}
    return t


@app.get("/api/answers", operation_id="recent_answers", summary="Recent answers")
def api_answers(limit: int = 20):
    return sorted(store.d["answers"].values(), key=lambda a: a["created_at"], reverse=True)[:limit]


@app.get("/api/sources/{source_id}", operation_id="get_source", summary="One original message")
def api_source(source_id: str):
    """Use for the source ids cited by ask or shown on facts."""
    s = store.d["sources"].get(source_id)
    if not s:
        raise HTTPException(404, f"no source {source_id}")
    return {k: s.get(k) for k in ("id", "title", "channel", "domain_truth", "received_at", "tier", "text",
                                  "proposal_id", "error")}


@app.get("/api/stats", operation_id="kb_stats", summary="Prototype measurements: counts, review rates under both policies, token use")
def api_stats():
    return stats(store)


# ---------------------------------------------------------------- WebSocket: run ask/capture with live trace events
@app.websocket("/ws")
async def ws(websocket: WebSocket):
    """Client → {"id", "op": "ask"|"ask_structured"|"retrieve"|"capture", "args"} | {"op": "subscribe"|"unsubscribe"|"ping"}.
    Server → {"id", "type": "event", "event"} while a request runs, then {"id", "type": "result"|"error"};
    after subscribe, {"type": "live", "event"} for every traced request from any channel (REST, MCP, web)."""
    await websocket.accept()
    loop = asyncio.get_running_loop()
    out: asyncio.Queue = asyncio.Queue()

    def push(msg):  # called from worker threads
        loop.call_soon_threadsafe(out.put_nowait, msg)

    async def sender():
        while True:
            await websocket.send_json(await out.get())

    async def run_op(rid, op, args):
        listener = lambda ev: push({"id": rid, "type": "event", "event": ev})
        try:
            sm = bool(args.get("search_messages", True))
            if op == "ask":
                fn = lambda: do_ask(args.get("question", ""), args.get("as_of"), "web-ws", listener, sm)
            elif op in ("ask_structured", "retrieve"):
                plan = qp.QueryPlan.model_validate(args.get("plan") or {}).model_dump(by_alias=True)
                fn = (lambda: do_ask_structured(plan, "web-ws", listener, sm)) if op == "ask_structured" \
                    else (lambda: do_retrieve(plan, "web-ws", listener, sm))
            else:
                fn = lambda: do_capture(args.get("text", ""), args.get("domain", "personal"), "web-ws", listener)
            push({"id": rid, "type": "result", "data": await anyio.to_thread.run_sync(fn)})
        except HTTPException as e:
            push({"id": rid, "type": "error", "detail": e.detail})
        except Exception as e:
            push({"id": rid, "type": "error", "detail": f"{type(e).__name__}: {e}"})

    live = lambda ev: push({"type": "live", "event": ev})
    send_task = asyncio.create_task(sender())
    tasks: set = set()
    push({"type": "hello", "health": health()})
    try:
        while True:
            req = await websocket.receive_json()
            op = req.get("op")
            if op == "subscribe":
                kbtrace.subscribe(live)
            elif op == "unsubscribe":
                kbtrace.unsubscribe(live)
            elif op == "ping":
                push({"type": "pong"})
            elif op in ("ask", "capture", "ask_structured", "retrieve"):
                t = asyncio.create_task(run_op(req.get("id"), op, req.get("args") or {}))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
            else:
                push({"id": req.get("id"), "type": "error", "detail": f"unknown op {op}"})
    except WebSocketDisconnect:
        pass
    finally:
        kbtrace.unsubscribe(live)
        send_task.cancel()


# ---------------------------------------------------------------- MCP: the endpoints above become tools at /mcp
mount_mcp(app, "kb-proto", instructions=(
    "Prototype personal knowledge base for the user. Use `capture` to store notes, `review_queue` and "
    "`show_proposal` to review what the system learned, `accept`/`edit`/`reject` to decide, `duplicates`, `merge` "
    "and `not_duplicate` for suspected duplicates, `ask` to answer questions from memory (always relay the cited "
    "sources), and `find`/`get_entity`/`get_source` to inspect records. Never invent facts the tools did not return."))
