"""D-057 step 2: Sign in with Google for the web, against a pretend Google (a local RSA key signs real ID tokens;
the token exchange is replaced). Covers the state check, the ID token checks, invite-only, sessions, sign out,
withdrawal, keys still working, and the live connection."""
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from kb import config
from kb.api import accounts, google, ratelimit, sessions, tokens

CLIENT_ID = "test-client.apps.googleusercontent.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def g(api, user, tmp_path, monkeypatch):
    """The app in google mode; owner@example.com (settings owner) is u1. Returns a helper namespace."""
    monkeypatch.setenv("KB_AUTH_MODE", "google")
    monkeypatch.setenv("KB_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    monkeypatch.setenv("KB_SESSIONS_FILE", str(tmp_path / "sessions.json"))
    monkeypatch.setenv("KB_TOKENS_FILE", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("KB_OAUTH_FILE", str(tmp_path / "oauth.json"))
    settings = {("auth", "owner_email"): "owner@example.com", ("auth", "owner_user"): user,
                ("auth", "google", "client_id"): CLIENT_ID, ("auth", "google", "client_secret"): "shh",
                ("auth", "session_secret"): "test-secret", ("auth", "base_url"): "http://testserver"}
    real_get = config.get   # already the api fixture's (local mode, u1)
    monkeypatch.setattr(config, "get", lambda *k, **kw: settings[k] if k in settings else real_get(*k, **kw))
    ratelimit.reset()

    class G:
        claims: dict = {}
        key = KEY

    def fake_exchange(code, verifier):
        assert code == "good-code" and verifier
        return jwt.encode({"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "123",
                           "iat": int(time.time()), "exp": int(time.time()) + 600, "email_verified": True,
                           "nonce": G.nonce, **G.claims}, G.key, algorithm="RS256")

    monkeypatch.setattr(google, "exchange_code", fake_exchange)
    monkeypatch.setattr(google, "_signing_key", lambda token: KEY.public_key())
    from kb.api.app import create_app
    G.client = TestClient(create_app())

    def sign_in(email, next_path="/", code="good-code", state=None, **claims):
        G.client.cookies.clear()
        r = G.client.get("/auth/google/start", params={"next": next_path}, follow_redirects=False)
        assert r.status_code == 302, r.text
        q = parse_qs(urlparse(r.headers["location"]).query)
        G.nonce = q["nonce"][0]
        G.claims = {"email": email, **claims}
        return G.client.get("/auth/google/callback", params={"code": code, "state": state or q["state"][0]},
                            follow_redirects=False)
    G.sign_in = sign_in
    yield G
    ratelimit.reset()


def test_start_sends_to_google_with_pkce(g):
    r = g.client.get("/auth/google/start", follow_redirects=False)
    u = urlparse(r.headers["location"])
    q = parse_qs(u.query)
    assert u.netloc == "accounts.google.com" and q["client_id"] == [CLIENT_ID]
    assert q["redirect_uri"] == ["http://testserver/auth/google/callback"] and q["scope"] == ["openid email profile"]
    assert q["code_challenge_method"] == ["S256"] and q["state"] and q["nonce"]
    c = r.headers["set-cookie"]
    assert google.STATE_COOKIE in c and "HttpOnly" in c and "samesite=lax" in c.lower()


def test_owner_signs_in_and_uses_the_web(g, user):
    assert g.client.get("/api/overview").status_code == 401
    r = g.sign_in("Owner@Example.com", next_path="/#/review")
    assert r.status_code == 303 and r.headers["location"] == "/#/review"
    assert sessions.COOKIE in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    assert g.client.get("/api/overview").json()["user"] == user
    assert accounts.for_email("owner@example.com").joined_at
    assert "kbs_" not in (open(sessions.path()).read())                  # only fingerprints are kept


def test_invited_member_gets_a_new_memory(g):
    from kb.jobs.scheduler import users
    accounts.invite("u1", "friend@example.com")
    assert "friend" not in users()
    assert g.sign_in("friend@example.com").status_code == 303
    assert "friend" in users() and g.client.get("/api/overview").json()["user"] == "friend"
    assert g.client.get("/api/access/accounts").status_code == 403       # a member cannot manage access


def test_not_invited_is_refused(g):
    r = g.sign_in("stranger@example.com")
    assert r.status_code == 403 and "invite" in r.text and sessions.COOKIE not in r.headers.get("set-cookie", "")
    assert g.client.get("/api/overview").status_code == 401


def test_unverified_email_is_refused(g):
    accounts.invite("u1", "friend@example.com")
    r = g.sign_in("friend@example.com", email_verified=False)
    assert r.status_code == 403 and "confirmed" in r.text


@pytest.mark.parametrize("bad", ["state", "signature", "audience", "issuer", "nonce", "expired"])
def test_forged_or_stale_answers_are_refused(g, bad):
    kw = {}
    if bad == "state":
        kw["state"] = "not-the-state"
    elif bad == "signature":
        g.key = OTHER_KEY
    elif bad == "audience":
        kw["aud"] = "someone-else"
    elif bad == "issuer":
        kw["iss"] = "https://evil.example.com"
    elif bad == "nonce":
        kw["nonce"] = "other"
    elif bad == "expired":
        kw["exp"] = int(time.time()) - 3600
    r = g.sign_in("owner@example.com", **kw)
    assert r.status_code == 400 and sessions.COOKIE not in r.headers.get("set-cookie", "")


def test_next_cannot_leave_the_site(g):
    for evil in ("https://evil.example.com", "//evil.example.com", "/\\evil.example.com"):
        assert g.sign_in("owner@example.com", next_path=evil).headers["location"] == "/"


def test_sign_out_ends_the_session(g):
    g.sign_in("owner@example.com")
    sid = g.client.cookies.get(sessions.COOKIE)
    assert g.client.post("/auth/signout").status_code == 200
    g.client.cookies.set(sessions.COOKIE, sid)                           # even a kept copy no longer works
    assert g.client.get("/api/overview").status_code == 401


def test_withdrawn_account_is_signed_out(g):
    accounts.invite("u1", "friend@example.com")
    g.sign_in("friend@example.com")
    assert g.client.get("/api/overview").status_code == 200
    accounts.withdraw("u1", "friend@example.com")
    assert g.client.get("/api/overview").status_code == 401
    assert g.sign_in("friend@example.com").status_code == 403


def test_keys_still_work_in_google_mode(g, user):
    """Programs (and, from step 3, AI apps) use keys; the web uses the cookie."""
    t = tokens.create(user, "script")
    g.client.cookies.clear()
    assert g.client.get("/api/overview", headers={"Authorization": f"Bearer {t}"}).json()["user"] == user


def test_owner_is_operator(g):
    g.sign_in("owner@example.com")
    assert g.client.get("/api/admin/users").status_code == 200
    accounts.invite("u1", "friend@example.com")
    g.sign_in("friend@example.com")
    assert g.client.get("/api/admin/users").status_code == 403


def test_live_connection_uses_the_session(g, user):
    g.sign_in("owner@example.com")
    with g.client.websocket_connect("/ws") as ws:
        m = ws.receive_json()
        assert m["type"] == "hello" and m["user"] == user
    g.client.cookies.clear()
    with g.client.websocket_connect("/ws") as ws:
        m = ws.receive_json()
        assert m["type"] == "error" and m["error"]["code"] == "unauthorized"


def test_google_mode_off_elsewhere(api):
    assert api.get("/auth/google/start", follow_redirects=False).status_code == 404
