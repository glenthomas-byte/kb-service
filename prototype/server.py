"""FastAPI app hosting the MCP endpoint (/mcp) and a REST API (/api/*) over the same handlers (D-013).

run:  .venv/bin/uvicorn server:app --port 8765
add to Claude Code:  claude mcp add --transport http kb-proto http://127.0.0.1:8765/mcp
"""
import contextlib
from datetime import datetime, timezone

import anyio
from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

import config
import pipeline
import retrieve
from report import stats
from store import Store

store = Store()
mcp = MCPServer(name="kb-proto", instructions=(
    "Prototype personal knowledge base for the user. Use `capture` to store notes, `review_queue` and "
    "`show_proposal` to review what the system learned, `accept`/`edit`/`reject` to decide, `merge` to join "
    "duplicate entities, `ask` to answer questions from memory (always relay the cited sources), and "
    "`get_entity`/`find` to inspect records. Never invent facts that the tools did not return."))


# ---------------------------------------------------------------- handlers (shared by MCP and REST)
def h_capture(text: str, domain: str = "personal") -> dict:
    s = pipeline.ingest(store, text, "chat", domain, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if s["tier"] != "inbox":
        return {"source_id": s["id"], "duplicate": True, "tier": s["tier"]}
    r = pipeline.process(store, s["id"])
    p = r["proposal"]
    return {"source_id": s["id"], "triage": r["triage"],
            "proposal": None if p is None else render_proposal(p)}


def render_proposal(p: dict) -> dict:
    def name(ref):
        if ref.startswith("new:"):
            return next((e["name"] for e in p["entities"] if "new:" + e["ref"] == ref), ref) + " (new)"
        e = store.entity(ref)
        return e["name"] if e else ref
    src = store.d["sources"][p["source_id"]]
    return {
        "id": p["id"], "status": p["status"], "decision": p["decision"], "flags": p["flags"],
        "would_auto_confirm": p["would_auto_confirm"], "needs_review_b": p["needs_review_b"],
        "source": {"id": src["id"], "channel": src["channel"], "received_at": src["received_at"],
                   "title": src.get("title"), "text": src["text"][:3000]},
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
        "events": p["events"], "dropped": p["dropped"], "warnings": p["warnings"],
        "no_facts_reason": p.get("no_facts_reason"),
    }


def h_review_queue(limit: int = 10, include_decided: bool = False) -> dict:
    ps = [p for p in store.d["proposals"].values() if p["has_content"] and not p["would_auto_confirm"]
          and (include_decided or p["decision"] is None)]
    ps.sort(key=lambda p: (not p["needs_review_b"], store.d["sources"][p["source_id"]]["received_at"]))
    rows = []
    for p in ps[:limit]:
        s = store.d["sources"][p["source_id"]]
        rows.append({"id": p["id"], "source": s.get("title") or s["text"][:60], "domain": s["domain_truth"],
                     "received_at": s["received_at"][:10], "flags": p["flags"], "needs_review_b": p["needs_review_b"],
                     "entities": len(p["entities"]), "links": len(p["links"]), "invalidations": len(p["invalidations"])})
    return {"total_needing_review_plan_policy": len(ps),
            "total_needing_review_option_b": sum(p["needs_review_b"] for p in ps), "items": rows}


def h_get_entity(id_or_name: str) -> dict:
    e = store.entity(id_or_name)
    if not e:
        hits = retrieve.find(store, id_or_name, limit=1)
        e = store.entity(hits[0]["id"]) if hits else None
    if not e:
        raise KeyError(id_or_name)
    evs = [ev for ev in store.d["events"] if e["id"] in ev["participants"] or ev.get("context") == e["id"]]
    dup = [x for x in store.d["identity_links"] if e["id"] in (x["a"], x["b"]) and x["status"] == "suspected"]
    return {"card": store.card(e, include_inactive=True), "entity": e, "encounters": evs[-20:], "suspected_duplicates": dup}


# ---------------------------------------------------------------- MCP tools
def _run(fn, *a, **k):
    return anyio.to_thread.run_sync(lambda: fn(*a, **k))


@mcp.tool()
async def capture(text: str, domain: str = "personal") -> dict:
    """Store a note in memory and extract facts from it. domain: personal | business."""
    return await _run(h_capture, text, domain)


@mcp.tool()
async def review_queue(limit: int = 10, include_decided: bool = False) -> dict:
    """Proposals that the plan's auto-confirm policy would hold for review (option-B items first)."""
    return h_review_queue(limit, include_decided)


@mcp.tool()
async def show_proposal(proposal_id: str) -> dict:
    """Full proposal: source text, entities, links with evidence, invalidations, flags."""
    return render_proposal(store.d["proposals"][proposal_id])


@mcp.tool()
async def accept(proposal_id: str, note: str | None = None) -> dict:
    """Accept a proposal as-is."""
    return render_proposal(await _run(pipeline.accept, store, proposal_id, note))


@mcp.tool()
async def edit(proposal_id: str, drop_links: list[int] = [], drop_entities: list[str] = [],
               drop_invalidations: list[int] = [], note: str | None = None) -> dict:
    """Accept a proposal after removing wrong items (link indexes, entity refs, invalidation indexes)."""
    return render_proposal(await _run(pipeline.edit, store, proposal_id, drop_links, drop_entities,
                                      drop_invalidations, note))


@mcp.tool()
async def reject(proposal_id: str, reason: str | None = None) -> dict:
    """Reject a proposal; everything it added or changed is undone."""
    return render_proposal(await _run(pipeline.reject, store, proposal_id, reason))


@mcp.tool()
async def merge(keep_id: str, drop_id: str, reason: str | None = None) -> dict:
    """Merge two entities that are the same thing; drop_id is retired and forwards to keep_id."""
    return await _run(pipeline.merge, store, keep_id, drop_id, reason)


@mcp.tool()
async def find(name: str, limit: int = 10) -> list[dict]:
    """Find entities by name, alias or meaning."""
    return await _run(retrieve.find, store, name, limit)


@mcp.tool()
async def get_entity(id_or_name: str) -> dict:
    """Everything known about one entity, including ended and retracted links and encounters."""
    return await _run(h_get_entity, id_or_name)


@mcp.tool()
async def ask(question: str, as_of: str | None = None) -> dict:
    """Answer a question from memory with cited sources. as_of: YYYY-MM-DD to answer for another date."""
    return await _run(retrieve.ask, store, question, as_of)


@mcp.tool()
async def kb_stats() -> dict:
    """Prototype measurements: per-domain counts, flags, review rates under both policies, token use."""
    return stats(store)


# ---------------------------------------------------------------- FastAPI + REST
mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp")


@contextlib.asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="kb-proto", lifespan=lifespan)


class CaptureIn(BaseModel):
    text: str
    domain: str = "personal"


class AskIn(BaseModel):
    question: str
    as_of: str | None = None


@app.post("/api/capture")
def api_capture(body: CaptureIn):
    return h_capture(body.text, body.domain)


@app.post("/api/ask")
def api_ask(body: AskIn):
    return retrieve.ask(store, body.question, body.as_of)


@app.get("/api/review")
def api_review(limit: int = 10):
    return h_review_queue(limit)


@app.get("/api/proposals/{pid}")
def api_proposal(pid: str):
    if pid not in store.d["proposals"]:
        raise HTTPException(404)
    return render_proposal(store.d["proposals"][pid])


@app.get("/api/entities/{key}")
def api_entity(key: str):
    try:
        return h_get_entity(key)
    except KeyError:
        raise HTTPException(404)


@app.get("/api/stats")
def api_stats():
    return stats(store)


app.mount("/", mcp_app)  # serves /mcp; mounted last so /api routes win
