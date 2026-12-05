"""D-057 step 3: the memory signs in AI apps (OAuth 2.1 for MCP): discovery, registration, sign-in and consent with
contexts, PKCE, keys with renewal, reuse detection, revoking, and /mcp pointing apps to the sign-in."""
import base64
import hashlib
import re
import secrets
import time
from urllib.parse import parse_qs, urlparse

import pytest

from kb.api import accounts, oauth
from tests.unit.api.test_google_signin import g  # noqa: F401 — the fixture (google mode, pretend Google)

REDIRECT = "http://127.0.0.1:33418/callback"


def _pkce():
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture
def app(g, user):
    """A registered app (like Claude Code) and the owner signed in on the web, with a private compartment."""
    from kb.services import contexts
    contexts.change_context(user, None, new=True, name="Divorce", parent="personal", private=True)
    g.sign_in("owner@example.com")
    r = g.client.post("/oauth/register", json={"client_name": "Claude Code", "redirect_uris": [REDIRECT],
                                               "token_endpoint_auth_method": "none"})
    assert r.status_code == 201, r.text
    g.client_id = r.json()["client_id"]

    def connect(contexts_=None, decision="allow", redirect=REDIRECT, state="st-1"):
        v, ch = _pkce()
        r = g.client.get("/oauth/authorize", params={
            "response_type": "code", "client_id": g.client_id, "redirect_uri": redirect, "state": state,
            "code_challenge": ch, "code_challenge_method": "S256", "resource": "http://testserver/mcp"},
            follow_redirects=False)
        assert r.status_code == 200, r.text
        g.consent = r.text
        token = re.search(r"name=request value='([^']+)'", r.text).group(1)
        boxes = contexts_ if contexts_ is not None else re.findall(r"value='([^']+)' checked", r.text)
        r = g.client.post("/oauth/authorize", data={"request": token, "decision": decision, "context": boxes},
                          follow_redirects=False)
        return r, v, redirect
    g.connect = connect

    def keys(contexts_=None):
        r, v, redirect = connect(contexts_)
        q = parse_qs(urlparse(r.headers["location"]).query)
        t = g.client.post("/oauth/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                                "redirect_uri": redirect, "client_id": g.client_id,
                                                "code_verifier": v})
        assert t.status_code == 200, t.text
        return t.json()
    g.keys = keys
    return g


def _bearer(t):
    return {"Authorization": f"Bearer {t}"}


def test_discovery(g):
    pr = g.client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert pr["resource"] == "http://testserver/mcp" and pr["authorization_servers"] == ["http://testserver"]
    md = g.client.get("/.well-known/oauth-authorization-server").json()
    assert md["issuer"] == "http://testserver" and md["code_challenge_methods_supported"] == ["S256"]
    assert md["registration_endpoint"].endswith("/oauth/register") and "refresh_token" in md["grant_types_supported"]


def test_mcp_without_a_key_says_where_to_sign_in(g):
    r = g.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == \
        'Bearer resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"'


def test_registration_checks_return_addresses(g):
    for bad in ["http://evil.example.com/cb", "javascript:alert(1)", "https://x.com/cb#frag"]:
        r = g.client.post("/oauth/register", json={"redirect_uris": [bad]})
        assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri", bad
    ok = g.client.post("/oauth/register", json={"redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                                                "token_endpoint_auth_method": "client_secret_post"}).json()
    assert ok["client_secret"].startswith("kbcs_") and ok["client_id"].startswith("kbc_")
    assert ok["client_secret"] not in open(oauth.path()).read()


def test_not_signed_in_goes_to_google_first(app):
    app.client.cookies.clear()
    v, ch = _pkce()
    r = app.client.get("/oauth/authorize", params={"response_type": "code", "client_id": app.client_id,
                                                   "redirect_uri": REDIRECT, "code_challenge": ch,
                                                   "code_challenge_method": "S256", "state": "s"},
                       follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/auth/google/start?next=%2Foauth%2Fauthorize")
    # and signing in returns to the consent page
    nxt = parse_qs(urlparse(r.headers["location"]).query)["next"][0]
    assert app.sign_in("owner@example.com", next_path=nxt).headers["location"] == nxt


def test_consent_shows_contexts_private_unticked(app):
    app.connect()
    page = app.consent
    assert "Claude Code" in page and "127.0.0.1:33418" in page and "owner@example.com" in page
    assert re.search(r"value='personal' checked", page)
    assert re.search(r"value='divorce'>", page) and "(private)" in page


def test_full_flow_keys_work_on_rest_and_mcp(app, user):
    r, *_ = app.connect()
    loc = urlparse(r.headers["location"])
    q = parse_qs(loc.query)
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT
    assert q["state"] == ["st-1"] and q["iss"] == ["http://testserver"] and q["code"][0].startswith("kbo_")
    k = app.keys()
    assert k["token_type"] == "Bearer" and k["expires_in"] == 3600 and k["refresh_token"].startswith("kbr_")
    app.client.cookies.clear()                                   # an app has no browser cookie
    assert app.client.get("/api/overview", headers=_bearer(k["access_token"])).json()["user"] == user
    from fastapi.testclient import TestClient
    from kb.api.app import create_app
    with TestClient(create_app()) as mc:                         # with its lifespan: the MCP session manager runs
        r = mc.post("/mcp", headers={**_bearer(k["access_token"]), "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}}})
    assert r.status_code == 200, r.text
    raw = open(oauth.path()).read()
    assert k["access_token"] not in raw and k["refresh_token"] not in raw


def test_grant_keeps_the_ticked_contexts(app):
    app.keys(["personal", "divorce"])
    g = next(iter(oauth._load()["grants"].values()))
    assert g["contexts"] == ["personal", "divorce"] and g["client_name"] == "Claude Code"


def test_nothing_ticked_asks_again(app):
    r, *_ = app.connect([])
    assert r.status_code == 200 and "Tick at least one context" in r.text


def test_unknown_contexts_are_ignored(app):
    app.keys(["personal", "not-mine"])
    assert next(iter(oauth._load()["grants"].values()))["contexts"] == ["personal"]


def test_deny(app):
    r, *_ = app.connect(decision="deny")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["error"] == ["access_denied"] and q["state"] == ["st-1"]


def test_loopback_return_may_use_another_port(app):
    r, *_ = app.connect(redirect="http://127.0.0.1:51234/callback")
    assert r.headers["location"].startswith("http://127.0.0.1:51234/callback?code=")


def test_bad_requests_are_not_sent_to_unknown_addresses(app):
    v, ch = _pkce()
    base = {"response_type": "code", "client_id": app.client_id, "code_challenge": ch,
            "code_challenge_method": "S256"}
    r = app.client.get("/oauth/authorize", params={**base, "redirect_uri": "https://evil.example.com/cb"},
                       follow_redirects=False)
    assert r.status_code == 400 and "did not register" in r.text
    r = app.client.get("/oauth/authorize", params={**base, "client_id": "kbc_nope", "redirect_uri": REDIRECT},
                       follow_redirects=False)
    assert r.status_code == 400
    r = app.client.get("/oauth/authorize", params={**base, "redirect_uri": REDIRECT, "code_challenge_method": "plain"},
                       follow_redirects=False)
    assert r.status_code == 302 and "error=invalid_request" in r.headers["location"]


def test_consent_form_is_tied_to_the_browser(app):
    app.connect()
    token = re.search(r"name=request value='([^']+)'", app.consent).group(1)
    app.sign_in("owner@example.com")                             # a new session: the old form no longer counts
    r = app.client.post("/oauth/authorize", data={"request": token, "decision": "allow", "context": ["personal"]},
                        follow_redirects=False)
    assert r.status_code == 400 and "old" in r.text


def test_wrong_verifier_and_reused_code(app):
    r, v, redirect = app.connect()
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    base = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "client_id": app.client_id}
    bad = app.client.post("/oauth/token", data={**base, "code_verifier": _pkce()[0]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    ok = app.client.post("/oauth/token", data={**base, "code_verifier": v}).json()
    again = app.client.post("/oauth/token", data={**base, "code_verifier": v})
    assert again.json()["error"] == "invalid_grant"
    # a code used twice: the keys made from it stop working
    app.client.cookies.clear()
    assert app.client.get("/api/overview", headers=_bearer(ok["access_token"])).status_code == 401


def test_refresh_rotates_and_reuse_revokes(app):
    k = app.keys()
    r1 = app.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": k["refresh_token"],
                                               "client_id": app.client_id}).json()
    assert r1["access_token"] != k["access_token"] and r1["refresh_token"] != k["refresh_token"]
    app.client.cookies.clear()
    assert app.client.get("/api/overview", headers=_bearer(r1["access_token"])).status_code == 200
    reuse = app.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": k["refresh_token"],
                                                  "client_id": app.client_id})
    assert reuse.json()["error"] == "invalid_grant"
    assert app.client.get("/api/overview", headers=_bearer(r1["access_token"])).status_code == 401


def test_expired_key_is_refused_with_where_to_sign_in(app, monkeypatch):
    k = app.keys()
    app.client.cookies.clear()
    real = oauth._now
    monkeypatch.setattr(oauth, "_now", lambda: real() + __import__("datetime").timedelta(minutes=61))
    r = app.client.get("/api/overview", headers=_bearer(k["access_token"]))
    assert r.status_code == 401 and "resource_metadata" in r.headers["WWW-Authenticate"]
    # but renewal still works
    t = app.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": k["refresh_token"],
                                              "client_id": app.client_id})
    assert t.status_code == 200


def test_revoke_and_withdrawn_account(app, user):
    k = app.keys()
    app.client.cookies.clear()
    assert app.client.post("/oauth/revoke", data={"token": k["refresh_token"]}).status_code == 200
    assert app.client.get("/api/overview", headers=_bearer(k["access_token"])).status_code == 401
    # a member whose invite is withdrawn: their app stops at once
    accounts.invite("u1", "friend@example.com")
    app.sign_in("friend@example.com")
    k2 = app.keys()
    app.client.cookies.clear()
    assert app.client.get("/api/overview", headers=_bearer(k2["access_token"])).json()["user"] == "friend"
    accounts.withdraw("u1", "friend@example.com")
    assert app.client.get("/api/overview", headers=_bearer(k2["access_token"])).status_code == 401
    t = app.client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": k2["refresh_token"],
                                              "client_id": app.client_id})
    assert t.json()["error"] == "invalid_grant"


def test_confidential_client_needs_its_secret(app):
    c = app.client.post("/oauth/register", json={"redirect_uris": [REDIRECT], "client_name": "Web app",
                                                 "token_endpoint_auth_method": "client_secret_basic"}).json()
    app.client_id = c["client_id"]
    r, v, redirect = app.connect()
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": v}
    assert app.client.post("/oauth/token", data={**data, "client_id": c["client_id"]}).status_code == 401
    basic = base64.b64encode(f"{c['client_id']}:{c['client_secret']}".encode()).decode()
    assert app.client.post("/oauth/token", data=data, headers={"Authorization": f"Basic {basic}"}).status_code == 200


def test_off_outside_google_mode(api):
    assert api.get("/.well-known/oauth-authorization-server").status_code == 404
    assert api.post("/oauth/register", json={"redirect_uris": [REDIRECT]}).status_code == 404


def test_a_real_mcp_client_connects_by_itself(api, user, tmp_path, monkeypatch):
    """End to end with the MCP SDK's own OAuth client, as an AI app would: it finds the sign-in from /mcp's 401,
    registers, sends the person to the consent page (played here by a browser already signed in on the web),
    exchanges the code and calls a tool with its key."""
    import threading

    import anyio
    import httpx
    import httpx2
    import uvicorn
    from mcp import ClientSession
    from mcp.client.auth import OAuthClientProvider
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    from kb import config
    from kb.api import ratelimit, sessions
    from kb.api.app import create_app
    from tests.unit.api.test_mcp import _free_port

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("KB_AUTH_MODE", "google")
    settings = {("auth", "owner_email"): "owner@example.com", ("auth", "owner_user"): user,
                ("auth", "session_secret"): "test-secret", ("auth", "base_url"): base}
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: settings[k] if k in settings else real_get(*k, **kw))
    ratelimit.reset()
    from kb.services import contexts as cx_svc
    cx_svc.change_context(user, None, new=True, name="Acme")    # not ticked below: the app is limited (step 4)
    sid = sessions.create(user, "owner@example.com")           # the person is signed in on the web already
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.05)

    got = {}

    async def browser(url):                                     # the person: sees the consent page, presses Allow
        async with httpx.AsyncClient(cookies={sessions.COOKIE: sid}) as b:
            page = await b.get(url)
            assert page.status_code == 200 and "wants to use your memory" in page.text
            token = re.search(r"name=request value='([^']+)'", page.text).group(1)
            r = await b.post(base + "/oauth/authorize", data={"request": token, "decision": "allow",
                                                              "context": ["personal"]})
            q = parse_qs(urlparse(r.headers["location"]).query)
            got.update(code=q["code"][0], state=q["state"][0], iss=q["iss"][0])

    async def callback():
        return AuthorizationCodeResult(**got)

    class Memory:                                               # the app's own key store
        tokens = client = None

        async def get_tokens(self): return self.tokens
        async def set_tokens(self, t): self.tokens = t
        async def get_client_info(self): return self.client
        async def set_client_info(self, c): self.client = c

    store = Memory()

    async def run():
        auth = OAuthClientProvider(base + "/mcp", OAuthClientMetadata(
            client_name="Scripted app", redirect_uris=["http://127.0.0.1:9/callback"],
            grant_types=["authorization_code", "refresh_token"], response_types=["code"],
            token_endpoint_auth_method="none"), store, redirect_handler=browser, callback_handler=callback)
        async with httpx2.AsyncClient(auth=auth, timeout=30) as http:
            async with streamable_http_client(base + "/mcp", http_client=http) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return [await s.call_tool(n, {}) for n in ("overview", "contexts", "export")]

    try:
        res, cxs, export = anyio.run(run)
        assert not res.is_error, res.content
        assert [x["id"] for x in cxs.structured_content["contexts"]] == ["personal"]   # only its ticked context
        assert export.is_error and "limited to some contexts" in export.content[0].text
        assert store.tokens.access_token.startswith("kba_") and store.client.client_name == "Scripted app"
        grant = next(iter(oauth._load()["grants"].values()))
        assert grant["contexts"] == ["personal"] and grant["user_id"] == user
    finally:
        srv.should_exit = True
        th.join(5)
        ratelimit.reset()
