"""Shared end-to-end setup: a real server on a free port, and an MCP SDK client session."""
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from kb.embed.fake import FakeEmbedder
from kb.services import context
from kb.store.users import init_user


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


async def mcp_session(url, fn):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(url) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(s)




class _Out:
    def __init__(self, status, data):
        self.is_error = status >= 400
        self.structured_content = data if isinstance(data, dict) else {"items": data}
        self.content = []


def rest_tool(client, name, args):
    """Call an action AI apps do not see over MCP (mcp_bridge.HIDDEN_FROM_AI, D-050) through the REST API instead;
    same shape as an MCP call result (structured_content, is_error)."""
    from kb.api.mcp_bridge import build_tools
    t = build_tools(client.app)[name]
    url, query, body = t["path"], {}, {}
    for k, v in args.items():
        w = t["where"][k]
        if w == "path":
            url = url.replace("{" + k + "}", str(v))
        elif w == "query":
            query[k] = v
        else:
            body[k] = v
    r = client.request(t["method"], url, params=query, json=body or None)
    return _Out(r.status_code, r.json())
