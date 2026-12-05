"""Web sign-in sessions (D-057 step 2). After "Sign in with Google" the browser holds a random session id in an
HttpOnly cookie; the server keeps only its SHA-256 fingerprint, in deployment/sessions.json (path:
auth.sessions_file or KB_SESSIONS_FILE; git-ignored), so signing out or withdrawing an account ends it at once.

A session lasts auth.session_days (30). Each use checks the account is still allowed in (not withdrawn)."""
import hashlib
import os
import secrets
from datetime import timedelta
from pathlib import Path

from kb import config, timeutil
from kb.store import files

COOKIE = "kb_session"
LAST_SEEN_EVERY = timedelta(hours=1)


def path() -> Path:
    p = Path(os.environ.get("KB_SESSIONS_FILE")
             or config.get("auth", "sessions_file", default="deployment/sessions.json"))
    return p if p.is_absolute() else config.ROOT / p


def days() -> int:
    return int(config.get("auth", "session_days", default=30))


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _load() -> dict:
    p = path()
    return files.read_json(p) if p.exists() else {}


def _save(data: dict) -> None:
    files.write_json(path(), data)
    os.chmod(path(), 0o600)


def create(user_id: str, email: str) -> str:
    """A new session; returns the id for the cookie (never stored). Expired sessions are dropped here."""
    now = timeutil.now_utc()
    sid = "kbs_" + secrets.token_urlsafe(32)
    with files.UserLock(path().parent):
        data = {h: s for h, s in _load().items() if timeutil.parse(s["expires_at"]) > now}
        data[_hash(sid)] = {"user_id": user_id, "email": email, "created_at": timeutil.iso(now),
                            "expires_at": timeutil.iso(now + timedelta(days=days())), "last_seen": timeutil.iso(now)}
        _save(data)
    return sid


def lookup(sid: str | None) -> dict | None:
    """The session's record when it is current and its account may still sign in; else None."""
    from kb.api import accounts
    if not sid:
        return None
    h = _hash(sid)
    s = _load().get(h)
    now = timeutil.now_utc()
    if s is None or timeutil.parse(s["expires_at"]) <= now:
        return None
    a = accounts.for_email(s["email"])
    if a is None or a.user_id != s["user_id"]:          # withdrawn since, or the address now has another memory
        return None
    if now - timeutil.parse(s["last_seen"]) >= LAST_SEEN_EVERY:
        with files.UserLock(path().parent):
            data = _load()
            if h in data:
                data[h]["last_seen"] = timeutil.iso(now)
                _save(data)
    return s


def end(sid: str | None) -> None:
    """Sign out: the session stops working at once."""
    if not sid:
        return
    with files.UserLock(path().parent):
        data = _load()
        if data.pop(_hash(sid), None) is not None:
            _save(data)
