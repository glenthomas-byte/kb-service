"""Signing in AI apps (D-057 step 3): the addresses MCP clients look for, in auth.mode google only.

- /.well-known/oauth-protected-resource[/mcp]: "the memory at /mcp is signed in to here" (RFC 9728);
- /.well-known/oauth-authorization-server: where to register, sign in and get keys (RFC 8414);
- POST /oauth/register: an app registers itself (RFC 7591);
- GET /oauth/authorize: sign in with Google if needed, then the consent page — the app's name and return address,
  a checkbox per context (private ones unticked) — POST /oauth/authorize records the answer;
- POST /oauth/token: a one-time code (with PKCE) or a refresh key for keys;
- POST /oauth/revoke: an app gives its key back (RFC 7009).
Never MCP tools."""
import html
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from kb.api import google, oauth, sessions
from kb.api.deps import auth_mode
from kb.logging import get_logger

router = APIRouter(include_in_schema=False)
log = get_logger("oauth")
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _on() -> bool:
    return auth_mode() == "google"


def _off():
    return JSONResponse({"error": "not_found", "error_description": "app sign-in is off on this memory"},
                        status_code=404)


def resource() -> str:
    return google.base_url() + "/mcp"


def resource_metadata_url() -> str:
    return google.base_url() + "/.well-known/oauth-protected-resource/mcp"


def _err(e: oauth.OAuthError) -> JSONResponse:
    return JSONResponse({"error": e.error, "error_description": e.description}, status_code=e.status,
                        headers=NO_STORE)


# ------------------------------------------------------------------------------------------------- discovery
@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource():
    if not _on():
        return _off()
    return {"resource": resource(), "authorization_servers": [google.base_url()],
            "bearer_methods_supported": ["header"], "scopes_supported": [oauth.SCOPE], "resource_name": "Memory"}


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/mcp")
def authorization_server():
    if not _on():
        return _off()
    b = google.base_url()
    return {"issuer": b, "authorization_endpoint": b + "/oauth/authorize", "token_endpoint": b + "/oauth/token",
            "registration_endpoint": b + "/oauth/register", "revocation_endpoint": b + "/oauth/revoke",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "scopes_supported": [oauth.SCOPE],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "authorization_response_iss_parameter_supported": True}


# ---------------------------------------------------------------------------------------------- registration
@router.post("/oauth/register")
async def register(request: Request):
    if not _on():
        return _off()
    from kb.api import ratelimit
    ratelimit.check(f"register:{request.client.host if request.client else '-'}")
    try:
        meta = await request.json()
        if not isinstance(meta, dict):
            raise ValueError
    except ValueError:
        return _err(oauth.OAuthError("invalid_client_metadata", "send the app's details as JSON"))
    try:
        out = oauth.register(meta)
    except oauth.OAuthError as e:
        return _err(e)
    log.info("oauth app registered", client=out["client_id"], name=out["client_name"])
    return JSONResponse(out, status_code=201, headers=NO_STORE)


# ----------------------------------------------------------------------------------------- sign-in and consent
def _page(title: str, body_html: str, status: int = 200) -> HTMLResponse:
    page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title>"
            "<style>body{font-family:system-ui;max-width:34rem;margin:3rem auto;padding:0 1rem;line-height:1.5}"
            "h1{font-size:1.25rem}fieldset{border:1px solid #ccc;border-radius:8px;padding:.75rem 1rem}"
            "label{display:block;padding:.2rem 0}.sub{margin-left:1.5rem}.muted{color:#666;font-size:.9rem}"
            "button{font:inherit;padding:.45rem 1rem;border-radius:6px;border:1px solid #888;margin-right:.5rem;"
            "cursor:pointer}button.allow{background:#111;color:#fff;border-color:#111}"
            "@media (prefers-color-scheme:dark){body{background:#111;color:#eee}.muted{color:#aaa}"
            "button.allow{background:#eee;color:#111}}</style>"
            f"<body><h1>{html.escape(title)}</h1>{body_html}")
    return HTMLResponse(page, status_code=status, headers={**NO_STORE, "X-Frame-Options": "DENY",
                                                           "Content-Security-Policy": "frame-ancestors 'none'"})


def _problem(text: str, status: int = 400) -> HTMLResponse:
    return _page("This app cannot connect", f"<p>{html.escape(text)}</p>", status)


def _back(redirect_uri: str, params: dict) -> RedirectResponse:
    sep = "&" if urlparse(redirect_uri).query else "?"
    return RedirectResponse(redirect_uri + sep + urlencode({**params, "iss": google.base_url()}), status_code=302)


def _check_request(q) -> tuple[dict | None, HTMLResponse | RedirectResponse | None]:
    """The sign-in request's details, or what to show instead. Problems with the app or its return address are
    shown here (never sent to an address we cannot trust); the rest go back to the app as OAuth errors."""
    client_id, redirect_uri = q.get("client_id"), q.get("redirect_uri")
    c = oauth.client(client_id)
    if c is None:
        return None, _problem("This app is not registered with the memory. Try connecting it again.")
    if not oauth.redirect_matches(c["redirect_uris"], redirect_uri):
        return None, _problem("This app asked to return to an address it did not register.")
    state = q.get("state")
    keep = {"state": state} if state else {}
    if q.get("response_type") != "code":
        return None, _back(redirect_uri, {"error": "unsupported_response_type", **keep})
    if not q.get("code_challenge") or q.get("code_challenge_method") != "S256":
        return None, _back(redirect_uri, {"error": "invalid_request",
                                          "error_description": "PKCE with S256 is required", **keep})
    res = q.get("resource")
    if res and res.rstrip("/") not in (resource(), google.base_url()):
        return None, _back(redirect_uri, {"error": "invalid_target", **keep})
    return {"client_id": client_id, "client_name": c["client_name"], "redirect_uri": redirect_uri, "state": state,
            "challenge": q["code_challenge"], "resource": res}, None


def _context_rows(user_id: str) -> list[tuple[str, str, bool, bool]]:
    """(id, label, private, compartment) for each context an app can be given: walls, each followed by its
    compartments."""
    from kb import contexts
    from kb.services.context import ctx
    cx = contexts.load(ctx(user_id).kp)
    live = cx.choosable()
    rows = []
    for w in [x for x in live if not x.parent]:
        rows.append((w.id, w.name, w.private, False))
        rows += [(x.id, x.name, x.private, True) for x in live if x.parent and cx.canonical(x.parent) == w.id]
    return rows


def _consent(req: dict, session: dict, sid: str, error: str | None = None) -> HTMLResponse:
    token = google.pack({k: req[k] for k in ("client_id", "redirect_uri", "state", "challenge", "resource")}
                        | {"sid": oauth._hash(sid)})
    boxes = "".join(
        f"<label class='{'sub' if sub else ''}'><input type=checkbox name=context value='{html.escape(cid)}'"
        f"{'' if private else ' checked'}> {html.escape(label)}"
        f"{' <span class=muted>(private)</span>' if private else ''}</label>"
        for cid, label, private, sub in _context_rows(session["user_id"]))
    host = urlparse(req["redirect_uri"]).netloc or req["redirect_uri"].split(":")[0]
    body = (f"<p><b>{html.escape(req['client_name'])}</b> wants to use your memory "
            f"(signed in as {html.escape(session['email'])}).</p>"
            f"<p class=muted>It will return to {html.escape(host)}. Only allow apps you started connecting "
            "yourself.</p>"
            + (f"<p style='color:#c00'>{html.escape(error)}</p>" if error else "")
            + "<form method=post action='/oauth/authorize'>"
            f"<input type=hidden name=request value='{html.escape(token)}'>"
            f"<fieldset><legend>It may use these contexts</legend>{boxes}</fieldset>"
            "<p class=muted>It can read and add to what is in the ticked contexts, never the others. You can "
            "change this or disconnect it any time.</p>"
            "<p><button class=allow name=decision value=allow>Allow</button>"
            "<button name=decision value=deny>Deny</button></p></form>")
    return _page("Connect an app", body)


@router.get("/oauth/authorize")
def authorize(request: Request):
    if not _on():
        return _off()
    req, other = _check_request(request.query_params)
    if other is not None:
        return other
    sid = request.cookies.get(sessions.COOKIE)
    session = sessions.lookup(sid)
    if session is None:                               # sign in with Google first, then come back here
        back = "/oauth/authorize?" + str(request.query_params)
        return RedirectResponse("/auth/google/start?" + urlencode({"next": back}), status_code=302)
    return _consent(req, session, sid)


@router.post("/oauth/authorize")
async def authorize_answer(request: Request):
    if not _on():
        return _off()
    form = await request.form()
    kept = google.unpack(form.get("request"))
    sid = request.cookies.get(sessions.COOKIE)
    session = sessions.lookup(sid)
    if not kept or session is None or kept.get("sid") != oauth._hash(sid or ""):
        return _problem("This page is old or came from another browser. Start connecting the app again.")
    c = oauth.client(kept["client_id"])
    if c is None or not oauth.redirect_matches(c["redirect_uris"], kept["redirect_uri"]):
        return _problem("This app is no longer registered. Try connecting it again.")
    keep = {"state": kept["state"]} if kept.get("state") else {}
    if form.get("decision") != "allow":
        log.info("oauth app denied", client=kept["client_id"], user=session["user_id"])
        return _back(kept["redirect_uri"], {"error": "access_denied", **keep})
    allowed = {cid for cid, *_ in _context_rows(session["user_id"])}
    picked = [c for c in form.getlist("context") if c in allowed]
    if not picked:
        req = {**kept, "client_name": c["client_name"]}
        return _consent(req, session, sid, error="Tick at least one context, or press Deny.")
    code = oauth.issue_code(kept["client_id"], kept["redirect_uri"], session["user_id"], session["email"], picked,
                            kept["challenge"], kept.get("resource"))
    log.info("oauth app allowed", client=kept["client_id"], user=session["user_id"], contexts=len(picked))
    return _back(kept["redirect_uri"], {"code": code, **keep})


# ---------------------------------------------------------------------------------------------- keys
def _client_auth(request: Request, form) -> tuple[str, str | None]:
    import base64
    from urllib.parse import unquote
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            cid, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            return unquote(cid), unquote(secret)
        except ValueError:
            raise oauth.OAuthError("invalid_client", "the Basic client credentials cannot be read", 401) from None
    return form.get("client_id") or "", form.get("client_secret")


@router.post("/oauth/token")
async def token(request: Request):
    if not _on():
        return _off()
    form = await request.form()
    try:
        cid, secret = _client_auth(request, form)
        grant = form.get("grant_type")
        if grant == "authorization_code":
            out = oauth.exchange_code(cid, secret, form.get("code"), form.get("redirect_uri"),
                                      form.get("code_verifier"), form.get("resource"))
        elif grant == "refresh_token":
            out = oauth.refresh(cid, secret, form.get("refresh_token"))
        else:
            raise oauth.OAuthError("unsupported_grant_type", "use authorization_code or refresh_token")
    except oauth.OAuthError as e:
        log.info("oauth token refused", error=e.error)
        return _err(e)
    return JSONResponse(out, headers=NO_STORE)


@router.post("/oauth/revoke")
async def revoke(request: Request):
    if not _on():
        return _off()
    form = await request.form()
    oauth.revoke_token(form.get("token"))
    return JSONResponse({}, headers=NO_STORE)
