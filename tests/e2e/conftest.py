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


