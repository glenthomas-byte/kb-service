"""MCP server for the prototype: every tool is a call to the FastAPI REST API (server.py).

run (HTTP, own port):  .venv/bin/python mcp_server.py            # http://127.0.0.1:8766/mcp
run (stdio):           .venv/bin/python mcp_server.py --stdio
add to Claude Code:    claude mcp add --transport http kb-proto http://127.0.0.1:8766/mcp
API location:          env KB_API_URL (default http://127.0.0.1:8765)
"""
import os
import sys

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

API = os.environ.get("KB_API_URL", "http://127.0.0.1:8765")
PORT = int(os.environ.get("KB_MCP_PORT", "8766"))

mcp = MCPServer(name="kb-proto", instructions=(
    "Prototype personal knowledge base for the user. Use `capture` to store notes, `review_queue` and "
    "`show_proposal` to review what the system learned, `accept`/`edit`/`reject` to decide, `duplicates` and "
    "`merge` to join duplicate entities, `ask` to answer questions from memory (always relay the cited sources), "
    "and `get_entity`/`find` to inspect records. Never invent facts that the tools did not return."))


async def call(method: str, path: str, **kw):
    # extraction and answering call a remote LLM, so allow a long time
    async with httpx.AsyncClient(base_url=API, timeout=600) as c:
        r = await c.request(method, path, **kw)
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ToolError(f"API {r.status_code}: {detail}")  # message is shown to the model
    return r.json()


@mcp.tool()
async def capture(text: str, domain: str = "personal") -> dict:
    """Store a note in memory and extract facts from it. domain: personal | business."""
    return await call("POST", "/api/capture", json={"text": text, "domain": domain})


@mcp.tool()
async def review_queue(limit: int = 10, include_decided: bool = False) -> dict:
    """Proposals that the plan's auto-confirm policy would hold for review (option-B items first)."""
    return await call("GET", "/api/review", params={"limit": limit, "include_decided": include_decided})


@mcp.tool()
async def show_proposal(proposal_id: str) -> dict:
    """Full proposal: source text, entities, links with evidence, invalidations, flags."""
    return await call("GET", f"/api/proposals/{proposal_id}")


@mcp.tool()
async def accept(proposal_id: str, note: str | None = None) -> dict:
    """Accept a proposal as-is."""
    return await call("POST", f"/api/proposals/{proposal_id}/accept", json={"note": note})


@mcp.tool()
async def edit(proposal_id: str, drop_links: list[int] = [], drop_entities: list[str] = [],
               drop_invalidations: list[int] = [], note: str | None = None) -> dict:
    """Accept a proposal after removing wrong items (link indexes, entity refs, invalidation indexes)."""
    return await call("POST", f"/api/proposals/{proposal_id}/edit",
                      json={"drop_links": drop_links, "drop_entities": drop_entities,
                            "drop_invalidations": drop_invalidations, "note": note})


@mcp.tool()
async def reject(proposal_id: str, reason: str | None = None) -> dict:
    """Reject a proposal; everything it added or changed is undone."""
    return await call("POST", f"/api/proposals/{proposal_id}/reject", json={"note": reason})


@mcp.tool()
async def duplicates() -> list[dict]:
    """Suspected duplicate entities (e.g. a nickname and a full name) awaiting a merge decision."""
    return await call("GET", "/api/duplicates")


@mcp.tool()
async def merge(keep_id: str, drop_id: str, reason: str | None = None) -> dict:
    """Merge two entities that are the same thing; drop_id is retired and forwards to keep_id."""
    return await call("POST", "/api/merge", json={"keep_id": keep_id, "drop_id": drop_id, "reason": reason})


@mcp.tool()
async def not_duplicate(identity_link_id: str, note: str | None = None) -> dict:
    """Mark a suspected duplicate as two different things."""
    return await call("POST", f"/api/duplicates/{identity_link_id}/dismiss", json={"note": note})


@mcp.tool()
async def find(name: str, limit: int = 10) -> list[dict]:
    """Find entities by name, alias or meaning."""
    return await call("GET", "/api/find", params={"name": name, "limit": limit})


@mcp.tool()
async def get_entity(id_or_name: str) -> dict:
    """Everything known about one entity, including ended and retracted links and encounters."""
    return await call("GET", f"/api/entities/{id_or_name}")


@mcp.tool()
async def ask(question: str, as_of: str | None = None) -> dict:
    """Answer a question from memory with cited sources. as_of: YYYY-MM-DD to answer for another date."""
    return await call("POST", "/api/ask", json={"question": question, "as_of": as_of})


@mcp.tool()
async def get_source(source_id: str) -> dict:
    """The original message behind a cited source id."""
    return await call("GET", f"/api/sources/{source_id}")


@mcp.tool()
async def kb_stats() -> dict:
    """Prototype measurements: per-domain counts, flags, review rates under both policies, token use."""
    return await call("GET", "/api/stats")


if __name__ == "__main__":
    if "--stdio" in sys.argv:
        mcp.run("stdio")
    else:
        import uvicorn
        uvicorn.run(mcp.streamable_http_app(streamable_http_path="/mcp"), host="127.0.0.1", port=PORT)
