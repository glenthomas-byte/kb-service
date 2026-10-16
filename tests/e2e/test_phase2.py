"""Phase 2 end-to-end (plan 2.11 E2E): a real server, the MCP SDK client, REST and WebSocket side by side."""
import socket
import threading
import time

import anyio
import pytest
import uvicorn
from fastapi.testclient import TestClient

from kb import timeutil
from kb.embed.fake import FakeEmbedder
from kb.ids import uuid7
from kb.schema.models import Entity, Proposal, ProposedEntity, ProposedLink, Resolution
from kb.services import context
from kb.store import feed as feed_mod
from kb.store import git, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.users import init_user
from tests.conftest import NOW, cs, ent, link

EXPECTED_TOOLS = {"ask", "ask_structured", "capture", "confirm", "correct", "create_test_task", "delete_node",
                  "export", "feed_read", "find", "get_node", "get_proposal", "get_source", "get_task", "get_trace", "ingest_batch", "ingest_slack", "ingest_status", "merge",
                  "next_tasks", "pending", "query_schema", "recent_traces", "reject", "reject_merge", "release_task",
                  "retrieve", "run_connector", "schema_get", "schema_propose", "search", "search_messages", "split", "submit_task", "task_summary"}


@pytest.fixture
def server(monkeypatch, tmp_path):
    emb = FakeEmbedder(384)
    context.set_embedder(emb)
    monkeypatch.setenv("KB_AUTH_MODE", "local")
    monkeypatch.setenv("KB_LOCAL_USER", "u1")
    monkeypatch.setenv("KB_EXPORTS_DIR", str(tmp_path / "exports"))
    init_user("u1", embedder=emb)
    from kb.api.app import create_app
    app = create_app()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", TestClient(app), emb
    srv.should_exit = True
    th.join(5)


async def _mcp(url, fn):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(url) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(s)


def test_phase2_end_to_end(server):
    url, rest, emb = server
    kp = KnowledgePaths.for_user("u1")
    dev, devin, league, rail = ent("person", "Dev"), ent("person", "Devin"), ent("group", "Tuesday league"), \
        ent("organization", "Rail Co")
    commit(cs(entities_upsert=[dev, devin, league, rail], links_upsert=[link(dev, "member_of", league),
                                                                         link(devin, "works_at", rail)]), embedder=emb)
    sid = rest.post("/api/capture", json={"text": "Dev's sister Ana visited.", "channel": "chat"}).json()["source_id"]
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW,
                 entities=[ProposedEntity(ref="e1", type="person", name="Dev", resolution=Resolution(decision="match", matched_id=dev.id)),
                           ProposedEntity(ref="e2", type="person", name="Ana", resolution=Resolution(decision="new"))],
                 links=[ProposedLink(from_ref="e1", type="related_to", to_ref="e2", attributes={"relation": "sister"},
                                     evidence="Dev's sister Ana", confidence=0.9)])
    commit(cs(proposals_update=[p]), embedder=emb)
    commits_before = git.count(kp.root)

    async def flow(s):
        tools = {t.name: t for t in (await s.list_tools()).tools}
        found = await s.call_tool("find", {"name": "dev", "type": "person"})
        node = await s.call_tool("get_node", {"id": found.structured_content["matches"][0]["id"]})
        pend = await s.call_tool("pending", {})
        conf = await s.call_tool("confirm", {"id": p.id})
        merged = await s.call_tool("merge", {"keep_id": dev.id, "drop_id": devin.id, "reason": "same person"})
        task = (await s.call_tool("create_test_task", {"text": "kb"})).structured_content["tasks"][0]
        done = await s.call_tool("submit_task", {"task_id": task["id"], "result": {"reversed": "bk"}})
        traces = await s.call_tool("recent_traces", {"limit": 3})
        return tools, found, node, pend, conf, merged, done, traces
    tools, found, node, pend, conf, merged, done, traces = anyio.run(_mcp, url, flow)

    # 1. tools, schemas, annotations
    assert set(tools) == EXPECTED_TOOLS
    assert all(t.annotations is not None and t.annotations.read_only_hint is not None for t in tools.values())
    assert all(t.description for t in tools.values())
    # 2. find → get_node
    assert [m["name"] for m in found.structured_content["matches"]] == ["Dev", "Devin"]
    assert node.structured_content["entity"]["links"][0]["type"] == "member_of"
    # 3. pending → confirm: both ends, feed, one git commit
    assert pend.structured_content["proposals"][0]["id"] == p.id
    ana = nodes.load_node(kp, conf.structured_content["created_entity_ids"][0])
    assert ana.name == "Ana" and ana.links[0].from_id == dev.id
    # 4. merge
    assert merged.structured_content["moved_link_count"] == 1
    d = nodes.load_node(kp, dev.id)
    assert "Devin" in d.aliases and {l.type for l in d.links} == {"member_of", "related_to", "works_at"}
    assert git.count(kp.root) == commits_before + 2
    ops = [e.op for e in feed_mod.read_feed(kp.feed)]
    assert "proposal.confirmed" in ops and "entity.merged" in ops
    # 5. AI task round trip
    assert done.structured_content["status"] == "done"
    assert traces.structured_content["items"][0]["channel"] == "mcp"

    # 6. the same call over REST, MCP and WebSocket gives the same data
    rest_out = rest.get("/api/find", params={"name": "dev"}).json()

    async def mcp_find(s):
        return (await s.call_tool("find", {"name": "dev"})).structured_content
    mcp_out = anyio.run(_mcp, url, mcp_find)
    with rest.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"id": "x", "op": "find", "args": {"name": "dev"}})
        while True:
            m = ws.receive_json()
            if m.get("id") == "x" and m["type"] == "result":
                break
    assert rest_out == mcp_out == m["data"]


def test_read_latency_on_10k_entities(server):
    """Plan 2.3: read tools respond in < 2 s on a 10k-node user."""
    url, rest, emb = server
    now = timeutil.now_utc()
    batch = [Entity(id=uuid7(), type="person", name=f"Person {i}", schema_version="1.1.0+0", created_at=now,
                    updated_at=now) for i in range(10_000)]
    for i in range(0, 10_000, 5_000):
        commit(cs(entities_upsert=batch[i:i + 5_000], by="import", reason=f"bulk {i}"), embedder=emb)
    for path, params in [("/api/find", {"name": "person 4321"}), ("/api/find", {"name": "nobody"}),
                         (f"/api/nodes/{batch[777].id}", {}), ("/api/proposals", {})]:
        t = time.perf_counter()
        r = rest.get(path, params=params)
        assert r.status_code == 200 and time.perf_counter() - t < 2.0, path
    assert rest.get("/api/find", params={"name": "person 4321"}).json()["matches"][0]["name"] == "Person 4321"
