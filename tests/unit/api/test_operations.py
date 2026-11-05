"""Phase 13 step 4 (plan 13.3, 13.5, 13.6): token expiry, rotation and last use; settings from the environment;
/ready; the encryption check."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from kb import config, encryption, timeutil
from kb.api import ratelimit, tokens
from tests.unit.api.test_auth import _auth, token_mode  # noqa: F401 — the fixture


def _shift(prefix: str, **fields):
    data = tokens._load()
    h = next(h for h, t in data.items() if t["prefix"] == prefix[:tokens.PREFIX_LEN])
    data[h].update(fields)
    tokens._save(data)


def test_tokens_expire(token_mode):  # noqa: F811
    client, t1, *_ = token_mode
    rec = next(t for t in tokens.list_tokens() if t["prefix"] == t1[:tokens.PREFIX_LEN])
    left = timeutil.parse(rec["expires_at"]) - timeutil.now_utc()
    assert timedelta(days=89) < left <= timedelta(days=90)
    assert client.get("/api/overview", headers=_auth(t1)).status_code == 200
    _shift(t1, expires_at=timeutil.iso(timeutil.now_utc() - timedelta(minutes=1)))
    r = client.get("/api/overview", headers=_auth(t1))
    assert r.status_code == 401 and "expired" in r.json()["error"]["message"]
    assert "kb tokens rotate" in r.json()["error"]["hint"]


def test_rotate_keeps_the_old_one_a_day(token_mode):  # noqa: F811
    client, t1, *_ = token_mode
    new, old = tokens.rotate(t1[:12])
    assert old["rotated_to"] == new[:tokens.PREFIX_LEN]
    assert client.get("/api/overview", headers=_auth(new)).status_code == 200
    assert client.get("/api/overview", headers=_auth(t1)).status_code == 200       # grace day
    assert timeutil.parse(old["expires_at"]) - timeutil.now_utc() <= timedelta(days=1)
    _shift(t1, expires_at=timeutil.iso(timeutil.now_utc() - timedelta(seconds=1)))
    assert client.get("/api/overview", headers=_auth(t1)).status_code == 401
    assert client.get("/api/overview", headers=_auth(new)).json()["user"] == "u1"


def test_last_used_written_at_most_hourly(token_mode, monkeypatch):  # noqa: F811
    client, t1, *_ = token_mode
    client.get("/api/overview", headers=_auth(t1))
    first = next(t for t in tokens.list_tokens() if t["prefix"] == t1[:tokens.PREFIX_LEN])["last_used"]
    assert first
    saves = []
    monkeypatch.setattr(tokens, "_save", lambda d: saves.append(d))
    client.get("/api/overview", headers=_auth(t1))
    assert saves == []                                                              # within the hour: no write


def test_operator_token_is_not_a_user_token(token_mode):  # noqa: F811
    client, *_ = token_mode
    op = tokens.create("ops", "watching", role="operator")
    r = client.get("/api/overview", headers=_auth(op))
    assert r.status_code == 403 and "admin" in r.json()["error"]["message"]


def test_settings_from_the_environment(monkeypatch):
    monkeypatch.setenv("KB__SERVER__HOST", "0.0.0.0")
    monkeypatch.setenv("KB__SERVER__CORS_ORIGINS", "[https://kb.example.test]")
    monkeypatch.setenv("KB__AUTH__TOKEN_DAYS", "30")
    cfg = config.load(reload=True)
    try:
        assert cfg["server"]["host"] == "0.0.0.0" and cfg["server"]["port"] == 8765        # the rest kept
        assert cfg["server"]["cors_origins"] == ["https://kb.example.test"]
        assert cfg["auth"]["token_days"] == 30
    finally:
        monkeypatch.delenv("KB__SERVER__HOST")
        monkeypatch.delenv("KB__SERVER__CORS_ORIGINS")
        monkeypatch.delenv("KB__AUTH__TOKEN_DAYS")
        config.load(reload=True)


def test_ready(api, users_root, monkeypatch):
    r = api.get("/ready")
    assert r.status_code == 200 and r.json()["checks"]["users"] == "ok"
    assert r.json()["checks"]["data_folder"] == "ok"
    (users_root / "u1" / "knowledge" / "manifest.json").write_text("{broken")
    from kb.services import context
    r = api.get("/ready")
    assert r.status_code == 200 and r.json()["checks"]["users"].startswith("u1:")      # one user: not everyone's
    assert r.json()["status"] == "ready, with problems"
    (users_root.parent / "a-file").write_text("")
    monkeypatch.setattr(config, "users_root", lambda: users_root.parent / "a-file")           # not writable as a folder
    assert api.get("/ready").status_code == 503


def test_encryption_warning(api, monkeypatch):
    monkeypatch.setattr(encryption, "check", lambda p: {"encrypted": False, "how": "FileVault", "detail": "volume /"})
    assert "not on an encrypted volume" in api.get("/api/overview").json()["encryption_warning"]
    assert api.get("/ready").json()["checks"]["encryption"].startswith("the data folder")
    assert api.get("/ready").status_code == 200                                    # a warning, not a refusal
    monkeypatch.setattr(encryption, "check", lambda p: {"encrypted": True, "how": "FileVault", "detail": "volume /"})
    assert api.get("/api/overview").json().get("encryption_warning") is None
