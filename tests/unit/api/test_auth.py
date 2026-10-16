"""Step 4: tokens, isolation, rate limits (plan 2.2, 2.11)."""
import anyio
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from kb import config
from kb.api import ratelimit, tokens
from kb.store.commit import commit
from kb.store.users import init_user
from tests.conftest import cs, ent


@pytest.fixture
def token_mode(api, emb, monkeypatch, tmp_path):
    monkeypatch.setenv("KB_AUTH_MODE", "token")
    monkeypatch.setenv("KB_TOKENS_FILE", str(tmp_path / "tokens.json"))
    ratelimit.reset()
    init_user("u2", embedder=emb)
    dev1, dev2 = ent("person", "Dev"), ent("person", "Dev")
    commit(cs(user="u1", entities_upsert=[dev1]), embedder=emb)
    commit(cs(user="u2", entities_upsert=[dev2]), embedder=emb)
    from kb.api.app import create_app
    yield TestClient(create_app()), tokens.create("u1", "test"), tokens.create("u2", "test"), dev1, dev2
    ratelimit.reset()


def _auth(t):
    return {"Authorization": f"Bearer {t}"}


def test_token_required_and_checked(token_mode):
    client, t1, *_ = token_mode
    r = client.get("/api/schema")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized" and r.headers["WWW-Authenticate"] == "Bearer"
    assert client.get("/api/schema", headers=_auth("kb_wrong")).status_code == 401
    assert client.get("/api/schema", headers={"Authorization": t1}).status_code == 401     # missing "Bearer"
    assert client.get("/api/schema", headers=_auth(t1)).status_code == 200


def test_revoked_token_forbidden(token_mode):
    client, t1, *_ = token_mode
    tokens.revoke(t1[:12])
    r = client.get("/api/schema", headers=_auth(t1))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


def test_users_are_isolated(token_mode):
    client, t1, t2, dev1, dev2 = token_mode
    assert client.get(f"/api/nodes/{dev1.id}", headers=_auth(t1)).status_code == 200
    assert client.get(f"/api/nodes/{dev1.id}", headers=_auth(t2)).status_code == 404   # u2 cannot see u1's node
    ids = [m["id"] for m in client.get("/api/find", params={"name": "dev"}, headers=_auth(t2)).json()["matches"]]
    assert ids == [dev2.id]


def test_tokens_stored_hashed(token_mode, tmp_path):
    _, t1, *_ = token_mode
    raw = (tmp_path / "tokens.json").read_text()
    assert t1 not in raw and t1[:10] in raw


def test_rate_limit(token_mode, monkeypatch):
    client, t1, *_ = token_mode
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: 3 if k == ("auth", "rate_limit_per_minute") else real_get(*k, **kw))
    codes = [client.get("/api/schema", headers=_auth(t1)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    r = client.get("/api/schema", headers=_auth(t1))
    assert r.json()["error"]["code"] == "rate_limited" and int(r.headers["Retry-After"]) >= 1


def test_mcp_uses_the_same_tokens(token_mode):
    """Over MCP the caller's header is forwarded, so the same rules apply."""
    import threading
    import time

    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from kb.api.app import create_app
    from tests.unit.api.test_mcp import _free_port
    _, t1, t2, dev1, _ = token_mode
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.05)

    async def call(headers):
        import httpx
        async with httpx.AsyncClient(headers=headers) as http:
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return await s.call_tool("get_node", {"id": dev1.id})
    try:
        assert not anyio.run(call, _auth(t1)).is_error
        other = anyio.run(call, _auth(t2))
        assert other.is_error and other.content[0].text.startswith("not_found")
        none = anyio.run(call, {})
        assert none.is_error and none.content[0].text.startswith("unauthorized")
    finally:
        srv.should_exit = True
        th.join(5)


def test_token_cli(token_mode):
    from kb.cli.main import app
    runner = CliRunner()
    created = runner.invoke(app, ["tokens", "create", "u1", "--label", "laptop"])
    assert created.exit_code == 0 and created.stdout.strip().startswith("kb_")
    listing = runner.invoke(app, ["tokens", "list"]).stdout
    assert "laptop" in listing and "active" in listing
    prefix = created.stdout.strip()[:10]
    assert runner.invoke(app, ["tokens", "revoke", prefix]).exit_code == 0
    assert "REVOKED" in runner.invoke(app, ["tokens", "list"]).stdout
    assert runner.invoke(app, ["tokens", "create", "nobody", "--label", "x"]).exit_code == 1
