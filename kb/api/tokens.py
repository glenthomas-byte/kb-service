"""Access tokens (plan 2.2): one or more per user, stored only as a SHA-256 hash in deployment/tokens.json
(path: auth.tokens_file or KB_TOKENS_FILE). The token itself is shown once, at creation."""
import hashlib
import json
import os
import secrets
from pathlib import Path

from kb import config, timeutil
from kb.services.errors import KbError
from kb.store import files

PREFIX_LEN = 10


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


def create(user_id: str, label: str) -> str:
    from kb.store.layout import KnowledgePaths
    if not KnowledgePaths.for_user(user_id).manifest.exists():
        raise KbError("not_found", f"user {user_id} does not exist", "create it with `kb init-user`")
    token = "kb_" + secrets.token_urlsafe(32)
    with files.UserLock(path().parent):
        data = _load()
        data[_hash(token)] = {"user_id": user_id, "label": label, "prefix": token[:PREFIX_LEN],
                              "created_at": timeutil.iso(timeutil.now_utc()), "revoked": False}
        _save(data)
    return token


def list_tokens() -> list[dict]:
    return sorted(_load().values(), key=lambda t: (t["user_id"], t["created_at"]))


def revoke(prefix: str) -> dict:
    """Revoke by the full token or the start of it (as shown by `kb tokens list`)."""
    with files.UserLock(path().parent):
        data = _load()
        if _hash(prefix) in data:                      # the whole token was given
            hits = [_hash(prefix)]
        else:                                           # any start of it (at most the stored prefix is compared)
            hits = [h for h, t in data.items() if t["prefix"].startswith(prefix[:PREFIX_LEN])]
        if not hits:
            raise KbError("not_found", f"no token starts with {prefix!r}", "see `kb tokens list`")
        if len(hits) > 1:
            raise KbError("conflict", f"{len(hits)} tokens start with {prefix!r}", "give more characters")
        data[hits[0]]["revoked"] = True
        data[hits[0]]["revoked_at"] = timeutil.iso(timeutil.now_utc())
        _save(data)
        return data[hits[0]]


def resolve(token: str) -> str:
    """The user a token belongs to. Unknown → unauthorized; revoked → forbidden."""
    t = _load().get(_hash(token))
    if t is None:
        raise KbError("unauthorized", "unknown access token", "create one with `kb tokens create <user>`")
    if t.get("revoked"):
        raise KbError("forbidden", f"token {t['prefix']}… was revoked", "create a new token")
    return t["user_id"]
