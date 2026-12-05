"""Access tokens (plan 2.2): one or more per user, stored only as a SHA-256 hash in deployment/tokens.json
(path: auth.tokens_file or KB_TOKENS_FILE). The token itself is shown once, at creation.

Phase 13 (plan 13.3): a token expires (`auth.token_days`, 90), records when it was last used (at most once an hour,
so requests do not write), and is rotated with `kb tokens rotate <prefix>`: a new token for the same user, the old
one still accepted for a grace day. Role `operator` (D-038 item 6) reads /api/admin/* and nothing else. Tokens from
before expiry have none until rotated (`kb tokens list` shows them)."""
import hashlib
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

from kb import config, timeutil
from kb.services.errors import KbError
from kb.store import files

PREFIX_LEN = 10
LAST_USED_EVERY = timedelta(hours=1)
GRACE = timedelta(days=1)
ROLES = ("user", "operator")


def path() -> Path:
    p = Path(os.environ.get("KB_TOKENS_FILE") or config.get("auth", "tokens_file", default="deployment/tokens.json"))
    return p if p.is_absolute() else config.ROOT / p


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _load() -> dict:
    p = path()
    return json.loads(p.read_text()) if p.exists() else {}


def _save(data: dict) -> None:
    files.write_json(path(), data)
    os.chmod(path(), 0o600)


def _record(user_id: str, label: str, role: str, days: int | None, token: str,
            contexts: list[str] | None = None) -> dict:
    now = timeutil.now_utc()
    days = int(config.get("auth", "token_days", default=90)) if days is None else days
    return {"user_id": user_id, "label": label, "prefix": token[:PREFIX_LEN], "role": role,
            "created_at": timeutil.iso(now), "expires_at": timeutil.iso(now + timedelta(days=days)) if days else None,
            "last_used": None, "revoked": False, "contexts": contexts}


def create(user_id: str, label: str, role: str = "user", days: int | None = None,
           contexts: list[str] | None = None) -> str:
    """`days`: until it expires (default auth.token_days; 0 = never). An operator token is not tied to a user's
    memory: `user_id` is only who it was made for. `contexts` (D-057 step 5): the key reaches only these, as an
    app's key does; None = every context (keys made with `kb tokens`)."""
    from kb.store.layout import KnowledgePaths
    if role not in ROLES:
        raise KbError("validation", f"unknown role {role!r}", "user or operator")
    if role == "user" and not KnowledgePaths.for_user(user_id).manifest.exists():
        raise KbError("not_found", f"user {user_id} does not exist", "create it with `kb init-user`")
    token = "kb_" + secrets.token_urlsafe(32)
    with files.UserLock(path().parent):
        data = _load()
        data[_hash(token)] = _record(user_id, label, role, days, token, contexts)
        _save(data)
    return token


def _find(data: dict, prefix: str) -> str:
    if _hash(prefix) in data:                          # the whole token was given
        return _hash(prefix)
    hits = [h for h, t in data.items() if t["prefix"].startswith(prefix[:PREFIX_LEN])]
    if not hits:
        raise KbError("not_found", f"no token starts with {prefix!r}", "see `kb tokens list`")
    if len(hits) > 1:
        raise KbError("conflict", f"{len(hits)} tokens start with {prefix!r}", "give more characters")
    return hits[0]


def rotate(prefix: str) -> tuple[str, dict]:
    """A new token for the same user, label and role; the old one is accepted for one more day. Returns
    (new token, old record)."""
    now = timeutil.now_utc()
    with files.UserLock(path().parent):
        data = _load()
        h = _find(data, prefix)
        old = data[h]
        if old.get("revoked"):
            raise KbError("conflict", f"token {old['prefix']}… was revoked", "create a new token")
        token = "kb_" + secrets.token_urlsafe(32)
        days = int(config.get("auth", "token_days", default=90))
        data[_hash(token)] = {**_record(old["user_id"], old["label"], old.get("role", "user"), days, token,
                                        old.get("contexts")),
                              "rotated_from": old["prefix"]}
        end = now + GRACE
        if not old.get("expires_at") or timeutil.parse(old["expires_at"]) > end:
            old["expires_at"] = timeutil.iso(end)
        old["rotated_to"] = token[:PREFIX_LEN]
        _save(data)
    return token, old


def list_tokens() -> list[dict]:
    return sorted(_load().values(), key=lambda t: (t["user_id"], t["created_at"]))


def for_user(user_id: str) -> list[dict]:
    """A user's keys still in use (not revoked, not expired), newest first: what the Access page lists."""
    now = timeutil.now_utc()
    return sorted((t for t in _load().values() if t["user_id"] == user_id and t.get("role", "user") == "user"
                   and not t.get("revoked")
                   and not (t.get("expires_at") and timeutil.parse(t["expires_at"]) <= now)),
                  key=lambda t: t["created_at"], reverse=True)


def revoke_own(user_id: str, prefix: str) -> dict:
    """Revoke one of this user's keys by its prefix (the Access page); someone else's reads as not there."""
    with files.UserLock(path().parent):
        data = _load()
        h = next((h for h, t in data.items() if t["prefix"] == prefix and t["user_id"] == user_id
                  and t.get("role", "user") == "user"), None)
        if h is None:
            raise KbError("not_found", f"no key {prefix}…")
        data[h]["revoked"] = True
        data[h]["revoked_at"] = timeutil.iso(timeutil.now_utc())
        _save(data)
        return data[h]


def revoke(prefix: str) -> dict:
    """Revoke by the full token or the start of it (as shown by `kb tokens list`)."""
    with files.UserLock(path().parent):
        data = _load()
        h = _find(data, prefix)
        data[h]["revoked"] = True
        data[h]["revoked_at"] = timeutil.iso(timeutil.now_utc())
        _save(data)
        return data[h]


def lookup(token: str) -> dict:
    """The token's record. Unknown or expired → unauthorized; revoked → forbidden. Notes when it was last used."""
    h = _hash(token)
    t = _load().get(h)
    if t is None:
        raise KbError("unauthorized", "unknown access token", "create one with `kb tokens create <user>`")
    if t.get("revoked"):
        raise KbError("forbidden", f"token {t['prefix']}… was revoked", "create a new token")
    now = timeutil.now_utc()
    if t.get("expires_at") and timeutil.parse(t["expires_at"]) <= now:
        raise KbError("unauthorized", f"token {t['prefix']}… expired on {t['expires_at'][:10]}",
                      f"rotate it with `kb tokens rotate {t['prefix']}` or create a new one")
    if not t.get("last_used") or now - timeutil.parse(t["last_used"]) >= LAST_USED_EVERY:
        with files.UserLock(path().parent):
            data = _load()
            if h in data:
                data[h]["last_used"] = timeutil.iso(now)
                _save(data)
    return t


def resolve(token: str) -> str:
    """The user a token belongs to (a user token; an operator token is refused here)."""
    t = lookup(token)
    if t.get("role", "user") != "user":
        raise KbError("forbidden", "an operator token reads /api/admin only", "use a user's token")
    return t["user_id"]
