"""Sign in with Google for the web (D-057 step 2): /auth/google/start → Google → /auth/google/callback → a session
cookie → back to the page the person was on. /auth/signout ends the session. Only in auth.mode google; never MCP
tools. Refusals (not invited, not verified, a stale or forged return) show a short page, never a stack."""
import html

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from kb.api import accounts, google, sessions
from kb.logging import get_logger
from kb.services.errors import KbError

router = APIRouter(prefix="/auth", include_in_schema=False)
log = get_logger("auth")


def _mode() -> str:
    from kb.api.deps import auth_mode
    return auth_mode()


def _safe_next(value: str | None) -> str:
    """Only a path on this site (no other site, no scheme): a sign-in link cannot send people elsewhere."""
    v = (value or "/").strip()
    if not v.startswith("/") or v.startswith("//") or "\\" in v or any(ord(c) < 32 for c in v):
        return "/"
    return v


def _page(title: str, text: str, status: int) -> HTMLResponse:
    body = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><body style='font-family:system-ui;max-width:32rem;margin:4rem auto;"
            f"padding:0 1rem;line-height:1.5'><h1 style='font-size:1.25rem'>{html.escape(title)}</h1>"
            f"<p>{html.escape(text)}</p><p><a href='/'>Back to the memory</a></p>")
    return HTMLResponse(body, status_code=status)


def _cookie(resp, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax", secure=google.secure_cookies(),
                    path="/")


@router.get("/google/start")
def google_start(next: str | None = Query(None, max_length=6000)):
    if _mode() != "google":
        return _page("Google sign-in is off", "This memory does not use Google sign-in.", 404)
    url, state = google.start(_safe_next(next))
    resp = RedirectResponse(url, status_code=302)
    _cookie(resp, google.STATE_COOKIE, state, google.STATE_SECONDS)
    return resp


@router.get("/google/callback")
def google_callback(request: Request, code: str | None = Query(None, max_length=4000),
                    state: str | None = Query(None, max_length=200), error: str | None = Query(None, max_length=200)):
    if _mode() != "google":
        return _page("Google sign-in is off", "This memory does not use Google sign-in.", 404)
    kept = google.unpack(request.cookies.get(google.STATE_COOKIE))
    if error:                                         # the person pressed Cancel on Google's page
        return _page("Not signed in", "Google sign-in was cancelled.", 400)
    if not kept or not state or not code or state != kept.get("state"):
        return _page("Sign-in expired", "This sign-in link is old or came from another browser. Start again.", 400)
    try:
        who = google.identify(code, kept["verifier"], kept["nonce"])
        account = accounts.signed_in(who["email"])
    except KbError as e:
        log.info("google sign-in refused", reason=e.code)
        text = (f"{e.message}. Ask the owner of this memory to invite you." if e.code == "forbidden"
                else f"{e.message}. {e.hint or ''}")
        return _page("Not signed in", text, 403 if e.code == "forbidden" else 400)
    sid = sessions.create(account.user_id, account.email)
    log.info("google sign-in", user=account.user_id)
    resp = RedirectResponse(_safe_next(kept.get("next")), status_code=303)
    _cookie(resp, sessions.COOKIE, sid, sessions.days() * 86400)
    resp.delete_cookie(google.STATE_COOKIE, path="/")
    return resp


@router.post("/signout")
def signout(request: Request):
    sessions.end(request.cookies.get(sessions.COOKIE))
    resp = JSONResponse({"signed_out": True})
    resp.delete_cookie(sessions.COOKIE, path="/")
    return resp
