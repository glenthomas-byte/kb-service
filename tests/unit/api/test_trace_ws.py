"""Step 7: tracing and the WebSocket (plan 2.8, 2.11)."""
import os
import time

import anyio
import pytest
from fastapi.testclient import TestClient

from kb import trace
from kb.api import ratelimit, tokens
from kb.store.commit import commit
from tests.conftest import cs, ent
from tests.unit.api.test_mcp import _session, server_url  # noqa: F401


def _seed(emb):
    commit(cs(entities_upsert=[ent("person", "Dev"), ent("person", "Devin")]), embedder=emb)


def test_rest_call_is_traced(api, emb, user):
    _seed(emb)
    r = api.get("/api/find", params={"name": "dev", "type": "person"})
    tid = r.headers["x-trace-id"]
    t = api.get(f"/api/traces/{tid}").json()
    assert t["kind"] == "find" and t["channel"] == "rest" and t["user_id"] == user and t["status"] == "ok"
    step = next(s for s in t["step_list"] if s["component"] == "entity_match")
    assert step["inputs"]["key"] == "dev" and step["summary"].startswith("2 matches")
    assert [x["id"] for x in api.get("/api/traces").json()][0] == tid
    assert "x-trace-id" not in api.get("/api/traces").headers          # trace endpoints are not traced
    miss = api.get("/api/nodes/01a14648-da2e-7255-9722-de4f676ef53f")
    assert api.get(f"/api/traces/{miss.headers['x-trace-id']}").json()["status"] == "error"


def test_save_path_traced(api, emb):
    r = api.post("/api/capture", json={"text": "hello"})
    t = api.get(f"/api/traces/{r.headers['x-trace-id']}").json()
    assert [s["component"] for s in t["step_list"]] == ["pipeline", "entity_match", "content", "tasks"]


def test_refused_requests_leave_no_trace(api, emb, monkeypatch, tmp_path, users_root):
    monkeypatch.setenv("KB_AUTH_MODE", "token")
    monkeypatch.setenv("KB_TOKENS_FILE", str(tmp_path / "t.json"))
    ratelimit.reset()
    assert api.get("/api/find", params={"name": "x"}).status_code == 401
    assert not list(users_root.glob("*/traces/*/*/*.json"))


def test_mcp_calls_traced_with_channel(server_url, emb, user):  # noqa: F811
    _seed(emb)

    async def go(s):
        return await s.call_tool("find", {"name": "dev"})
    anyio.run(_session, server_url, go)
    assert trace.recent(user, 1)[0]["channel"] == "mcp"


def test_websocket_runs_tools_with_live_trace(api, emb):
    _seed(emb)
    with api.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and "find" in hello["tools"]
        ws.send_json({"id": "r1", "op": "find", "args": {"name": "dev", "type": "person"}})
        events, result = [], None
        while result is None:
            m = ws.receive_json()
            if m["type"] == "event":
                events.append(m["event"])
            elif m["id"] == "r1":
                result = m
        assert result["type"] == "result" and [x["name"] for x in result["data"]["matches"]] == ["Dev", "Devin"]
        kinds = [e["type"] for e in events]
        assert kinds[0] == "trace_start" and kinds[-1] == "trace_end" and "step_end" in kinds
        assert events[-1]["trace"]["channel"] == "ws"
        ws.send_json({"id": "r2", "op": "get_node", "args": {"id": "01a14648-da2e-7255-9722-de4f676ef53f"}})
        while True:
            m = ws.receive_json()
            if m.get("id") == "r2" and m["type"] in ("result", "error"):
                break
        assert m["type"] == "error" and m["error"]["code"] == "not_found"
        ws.send_json({"op": "dance"})
        assert ws.receive_json()["error"]["code"] == "validation"


def test_websocket_subscribe_sees_other_requests(api, emb):
    _seed(emb)
    with api.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"op": "subscribe"})
        ws.send_json({"op": "ping"})
        assert ws.receive_json()["type"] == "pong"                     # subscribe processed
        api.get("/api/find", params={"name": "dev"})                    # a REST call from elsewhere
        seen = []
        while not any(e["type"] == "trace_end" for e in seen):
            m = ws.receive_json()
            if m["type"] == "live":
                seen.append(m["event"])
        assert seen[-1]["trace"]["kind"] == "find" and seen[-1]["trace"]["channel"] == "rest"


def test_websocket_token_mode(api, emb, monkeypatch, tmp_path):
    monkeypatch.setenv("KB_AUTH_MODE", "token")
    monkeypatch.setenv("KB_TOKENS_FILE", str(tmp_path / "t.json"))
    ratelimit.reset()
    with api.websocket_connect("/ws") as ws:
        assert ws.receive_json()["error"]["code"] == "unauthorized"
    tok = tokens.create("u1", "ws")
    with api.websocket_connect(f"/ws?token={tok}") as ws:
        assert ws.receive_json()["user"] == "u1"
        ws.send_json({"id": "a", "op": "schema_get", "args": {}})
        while True:
            m = ws.receive_json()
            if m.get("id") == "a" and m["type"] in ("result", "error"):
                break
        assert m["type"] == "result"


def test_prune(api, emb, user):
    _seed(emb)
    api.get("/api/find", params={"name": "dev"})
    assert trace.prune(user, keep_days=30) == 0
    for p in (trace._dir(user)).rglob("*.json"):
        os.utime(p, (time.time() - 40 * 86400,) * 2)
    assert trace.prune(user, keep_days=30) >= 1 and trace.recent(user) == []
