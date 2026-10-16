"""FastAPI REST API — the single entry point to the prototype (D-013).
The MCP server (mcp_server.py) and the web UI (../web) are both clients of these endpoints.

run:  .venv/bin/uvicorn server:app --port 8765
"""
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import config
import pipeline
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
        "edited_out": p.get("edited_out"), "no_facts_reason": p.get("no_facts_reason"),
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


@app.post("/api/capture", summary="Store a note and extract facts from it")
def api_capture(body: CaptureIn):
    if body.domain not in ("personal", "business"):
        raise HTTPException(422, "domain must be personal or business")
    if not body.text.strip():
        raise HTTPException(422, "text is empty")
    s = pipeline.ingest(store, body.text, "chat", body.domain, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if s["tier"] != "inbox":
        return {"source_id": s["id"], "duplicate": True, "tier": s["tier"], "proposal": None}
    r = _llm(pipeline.process, store, s["id"])
    p = r["proposal"]
    return {"source_id": s["id"], "duplicate": False, "triage": r["triage"],
            "proposal": None if p is None else render_proposal(p)}


@app.get("/api/review", summary="Proposals the plan's policy would hold for review (option-B items first)")
def api_review(limit: int = 50, include_decided: bool = False):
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


@app.get("/api/proposals/{pid}", summary="Full proposal with source text, facts, evidence and flags")
def api_proposal(pid: str):
    return render_proposal(_proposal(pid))


@app.post("/api/proposals/{pid}/accept", summary="Accept a proposal as-is")
def api_accept(pid: str, body: NoteIn = NoteIn()):
    _proposal(pid)
    return render_proposal(pipeline.accept(store, pid, body.note))


@app.post("/api/proposals/{pid}/edit", summary="Accept after removing wrong items")
def api_edit(pid: str, body: EditIn):
    _proposal(pid)
    return render_proposal(pipeline.edit(store, pid, body.drop_links, body.drop_entities,
                                         body.drop_invalidations, body.note))


@app.post("/api/proposals/{pid}/reject", summary="Reject a proposal; everything it changed is undone")
def api_reject(pid: str, body: NoteIn = NoteIn()):
    _proposal(pid)
    return render_proposal(pipeline.reject(store, pid, body.note))


@app.post("/api/merge", summary="Merge two entities that are the same thing")
def api_merge(body: MergeIn):
    for i in (body.keep_id, body.drop_id):
        if i not in store.d["entities"]:
            raise HTTPException(404, f"no entity {i}")
    if body.keep_id == body.drop_id:
        raise HTTPException(422, "keep_id and drop_id are the same")
    return pipeline.merge(store, body.keep_id, body.drop_id, body.reason)


@app.get("/api/duplicates", summary="Suspected duplicate entities awaiting a merge decision")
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


@app.post("/api/duplicates/{iid}/dismiss", summary="Mark a suspected duplicate as two different things")
def api_dismiss(iid: str, body: NoteIn = NoteIn()):
    with LOCK:
        x = next((x for x in store.d["identity_links"] if x["id"] == iid), None)
        if not x:
            raise HTTPException(404, f"no identity link {iid}")
        x.update(status="not_same", decided_at=now(), decision_note=body.note)
        store.save()
    return x


@app.get("/api/find", summary="Find entities by name, alias or meaning")
def api_find(name: str, limit: int = 10):
    return retrieve.find(store, name, limit)


@app.get("/api/entities", summary="Browse entities")
def api_entities(type: str | None = None, q: str | None = None, limit: int = 200):
    es = store.entities()
    if type:
        es = [e for e in es if e["type"] == type]
    if q:
        ql = q.lower()
        es = [e for e in es if ql in e["name"].lower() or any(ql in a.lower() for a in e["aliases"])]
    es.sort(key=lambda e: e["name"].lower())
    return {"total": len(es), "items": [_entity_row(e) for e in es[:limit]]}


@app.get("/api/entities/{key}", summary="Everything known about one entity (by id or name)")
def api_entity(key: str):
    e = store.entity(key)
    if not e:
        hits = retrieve.find(store, key, limit=1)
        e = store.entity(hits[0]["id"]) if hits else None
    if not e:
        raise HTTPException(404, f"nothing found for {key}")
    evs = [ev for ev in store.d["events"] if e["id"] in ev["participants"] or ev.get("context") == e["id"]]
    dup = [x for x in store.d["identity_links"] if e["id"] in (x["a"], x["b"]) and x["status"] == "suspected"]
    links = []
    for l in store.links_of(e["id"], include_inactive=True):
        other = store.entity(l["to_id"] if l["from_id"] == e["id"] else l["from_id"]) or {}
        links.append({**l, "line": store.link_line(l), "direction": "out" if l["from_id"] == e["id"] else "in",
                      "other": {"id": other.get("id"), "name": other.get("name"), "type": other.get("type")}})
    return {"entity": e, "card": store.card(e, include_inactive=True), "links": links,
            "encounters": [_event_row(ev) for ev in evs[-20:]], "suspected_duplicates": dup}


@app.post("/api/ask", summary="Answer a question from memory with cited sources")
def api_ask(body: AskIn):
    if not body.question.strip():
        raise HTTPException(422, "question is empty")
    return _llm(retrieve.ask, store, body.question, body.as_of)


@app.get("/api/answers", summary="Recent answers")
def api_answers(limit: int = 20):
    return sorted(store.d["answers"].values(), key=lambda a: a["created_at"], reverse=True)[:limit]


@app.get("/api/sources/{sid}", summary="One original message")
def api_source(sid: str):
    s = store.d["sources"].get(sid)
    if not s:
        raise HTTPException(404, f"no source {sid}")
    return {k: s.get(k) for k in ("id", "title", "channel", "domain_truth", "received_at", "tier", "text",
                                  "proposal_id", "error")}


@app.get("/api/stats", summary="Prototype measurements: counts, review rates under both policies, token use")
def api_stats():
    return stats(store)
