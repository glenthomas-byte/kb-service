"""D-057 step 1: accounts and invites — who may sign in; owners manage them, never MCP."""
import pytest

from kb import config
from kb.api import accounts
from tests.unit.api.test_auth import _auth, token_mode  # noqa: F401 — the fixture


@pytest.fixture(autouse=True)
def accounts_file(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    return tmp_path / "accounts.json"


@pytest.fixture
def owner_set(monkeypatch):
    real_get = config.get

    def get(*keys, **kw):
        if keys == ("auth", "owner_email"):
            return "Owner@Example.com"
        if keys == ("auth", "owner_user"):
            return "u1"
        return real_get(*keys, **kw)
    monkeypatch.setattr(config, "get", get)


def test_invite_list_withdraw(api):
    r = api.post("/api/access/invite", json={"email": " Sam.Smith@Example.com "})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["email"] == "sam.smith@example.com" and a["user_id"] == "sam-smith" and a["state"] == "invited"
    assert a["role"] == "member" and a["invited_by"] == "u1"
    rows = api.get("/api/access/accounts").json()["accounts"]
    assert [x["email"] for x in rows] == ["sam.smith@example.com"]
    assert accounts.for_email("SAM.SMITH@example.com").user_id == "sam-smith"

    r = api.post("/api/access/withdraw", json={"email": "sam.smith@example.com"})
    assert r.json()["state"] == "withdrawn"
    assert accounts.for_email("sam.smith@example.com") is None
    # invited again: back in with the same memory name
    assert api.post("/api/access/invite", json={"email": "sam.smith@example.com"}).json()["user_id"] == "sam-smith"


def test_invite_checks(api):
    assert api.post("/api/access/invite", json={"email": "not-an-email"}).status_code == 422
    api.post("/api/access/invite", json={"email": "a@x.com"})
    r = api.post("/api/access/invite", json={"email": "A@x.com"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    # memory names: never an existing user's folder, never another account's
    assert api.post("/api/access/invite", json={"email": "b@x.com", "user_id": "u1"}).status_code == 409
    assert api.post("/api/access/invite", json={"email": "c@x.com", "user_id": "Bad Name"}).status_code == 422
    assert api.post("/api/access/invite", json={"email": "a@y.com"}).json()["user_id"] == "a-2"
    assert api.post("/api/access/withdraw", json={"email": "nobody@x.com"}).status_code == 404


def test_owner_from_settings(api, owner_set, accounts_file):
    """The settings' owner is on the list without an invite, is an owner, and cannot be withdrawn."""
    rows = api.get("/api/access/accounts").json()["accounts"]
    assert rows[0]["email"] == "owner@example.com" and rows[0]["role"] == "owner" and rows[0]["user_id"] == "u1"
    assert accounts.is_owner("u1") and accounts.for_email("owner@example.com").user_id == "u1"
    assert api.post("/api/access/withdraw", json={"email": "owner@example.com"}).status_code == 403


def test_last_owner_cannot_be_withdrawn(api):
    api.post("/api/access/invite", json={"email": "boss@x.com", "role": "owner"})
    assert api.post("/api/access/withdraw", json={"email": "boss@x.com"}).status_code == 403
    api.post("/api/access/invite", json={"email": "boss2@x.com", "role": "owner"})
    assert api.post("/api/access/withdraw", json={"email": "boss@x.com"}).status_code == 200


def test_file_is_private(api, accounts_file):
    api.post("/api/access/invite", json={"email": "a@x.com"})
    assert oct(accounts_file.stat().st_mode & 0o777) == "0o600"


def test_only_owners_manage_access(token_mode, monkeypatch):
    """Away from the laptop (token mode) only an account with the owner role may manage access."""
    client, t1, t2, *_ = token_mode
    assert client.post("/api/access/invite", json={"email": "a@x.com"}, headers=_auth(t1)).status_code == 403
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: "u1@x.com" if k == ("auth", "owner_email")
                        else "u1" if k == ("auth", "owner_user") else real_get(*k, **kw))
    assert client.post("/api/access/invite", json={"email": "a@x.com"}, headers=_auth(t1)).status_code == 200
    assert client.get("/api/access/accounts", headers=_auth(t2)).status_code == 403


def test_not_an_mcp_tool(api):
    from kb.api.app import create_app
    from kb.api.mcp_bridge import build_tools
    assert not [n for n in build_tools(create_app()) if "access" in n or "invite" in n]
