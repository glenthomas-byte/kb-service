"""The memory signs in AI apps itself (D-057 step 3): the OAuth 2.1 authorisation server that MCP clients (Claude
Code, claude.ai, others) expect. Google only says who the person is (step 2); the memory then asks which contexts
the app may use and gives that app its own key.

Kept in deployment/oauth.json (path: auth.oauth_file or KB_OAUTH_FILE; git-ignored), fingerprints only:
- clients: apps registered by themselves (dynamic client registration, RFC 7591): name, return addresses;
- codes: one-time sign-in codes (10 minutes, single use, PKCE S256);
- grants: one per "Allow" — the app, the person, the contexts ticked, when made and last used; a refresh key
  (rotated on every use; an old one used again revokes the grant: it was copied);
- access: short-lived keys (auth.oauth.access_minutes, 60) pointing to their grant.

A grant ends when revoked (the app, the person, or the account being withdrawn), or when its refresh key goes
unused for auth.oauth.refresh_days (30)."""
import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from kb import config, timeutil
from kb.services.errors import KbError
from kb.store import files

SCOPE = "memory"
CODE_MINUTES = 10
LAST_USED_EVERY = timedelta(minutes=10)
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
BAD_SCHEMES = ("javascript", "data", "file", "vbscript", "about", "blob")


class OAuthError(Exception):
    """An error the OAuth way (RFC 6749 5.2): {"error": code, "error_description": text}."""

    def __init__(self, error: str, description: str, status: int = 400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


def path() -> Path:
    p = Path(os.environ.get("KB_OAUTH_FILE") or config.get("auth", "oauth_file", default="deployment/oauth.json"))
    return p if p.is_absolute() else config.ROOT / p


def access_minutes() -> int:
    return int(config.get("auth", "oauth", "access_minutes", default=60))


def refresh_days() -> int:
    return int(config.get("auth", "oauth", "refresh_days", default=30))


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _now():
    return timeutil.now_utc()


def _load() -> dict:
    p = path()
    data = files.read_json(p) if p.exists() else {}
    for k in ("clients", "codes", "grants", "access"):
        data.setdefault(k, {})
    return data


def _save(data: dict) -> None:
    now = _now()                                     # drop what can no longer be used
    data["codes"] = {h: c for h, c in data["codes"].items() if timeutil.parse(c["expires_at"]) > now}
    data["access"] = {h: a for h, a in data["access"].items()
                      if timeutil.parse(a["expires_at"]) > now and a["grant"] in data["grants"]}
    files.write_json(path(), data)
    os.chmod(path(), 0o600)


def _lock():
    return files.UserLock(path().parent)


# ------------------------------------------------------------------------------------------ registration (RFC 7591)
def _check_redirect(uri: str) -> str:
    if not isinstance(uri, str) or len(uri) > 2000 or "#" in uri:
        raise OAuthError("invalid_redirect_uri", "a return address must be a full address without a #fragment")
    u = urlparse(uri)
    scheme = u.scheme.lower()
    if scheme == "https" and u.netloc:
        return uri
    if scheme == "http" and u.hostname in LOOPBACK:
        return uri                                   # an app on the person's own computer (RFC 8252)
    if scheme and scheme not in BAD_SCHEMES and scheme != "http" and re.match(r"^[a-z][a-z0-9+.-]*$", scheme):
        return uri                                   # an app's own address scheme (e.g. cursor://)
    raise OAuthError("invalid_redirect_uri", f"{uri} is not allowed: use https, or http on this computer")


def register(meta: dict) -> dict:
    """An app registers itself: it gets a client_id (and a secret when it asks for client_secret_post/basic)."""
    uris = meta.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= 10:
        raise OAuthError("invalid_redirect_uri", "give 1 to 10 redirect_uris")
    uris = [_check_redirect(u) for u in uris]
    method = meta.get("token_endpoint_auth_method") or "none"
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        raise OAuthError("invalid_client_metadata", f"token_endpoint_auth_method {method!r} is not supported")
    grants = meta.get("grant_types") or ["authorization_code", "refresh_token"]
    if not set(grants) <= {"authorization_code", "refresh_token"}:
        raise OAuthError("invalid_client_metadata", "only authorization_code and refresh_token are supported")
    name = str(meta.get("client_name") or "An unnamed app").strip()[:80]
    client_id = "kbc_" + secrets.token_urlsafe(18)
    secret = "kbcs_" + secrets.token_urlsafe(32) if method != "none" else None
    now = _now()
    rec = {"client_name": name, "redirect_uris": uris, "token_endpoint_auth_method": method,
           "grant_types": grants, "client_uri": str(meta.get("client_uri") or "")[:300] or None,
           "created_at": timeutil.iso(now), "secret_hash": _hash(secret) if secret else None}
    with _lock():
        data = _load()
        data["clients"][client_id] = rec
        _save(data)
    out = {"client_id": client_id, "client_id_issued_at": int(now.timestamp()), "client_name": name,
           "redirect_uris": uris, "token_endpoint_auth_method": method, "grant_types": grants,
           "response_types": ["code"], "scope": SCOPE}
    if secret:
        out |= {"client_secret": secret, "client_secret_expires_at": 0}
    return out


def client(client_id: str | None) -> dict | None:
    return _load()["clients"].get(client_id or "")


def redirect_matches(registered: list[str], given: str | None) -> bool:
    """Exact match, except that an address on this computer may use any port (RFC 8252 7.3)."""
    if not given:
        return False
    if given in registered:
        return True
    g = urlparse(given)
    if g.scheme != "http" or g.hostname not in LOOPBACK:
        return False
    for r in registered:
        u = urlparse(r)
        if (u.scheme, u.hostname, u.path, u.query) == (g.scheme, g.hostname, g.path, g.query):
            return True
    return False


# ----------------------------------------------------------------------------------------------- codes and keys
def issue_code(client_id: str, redirect_uri: str, user_id: str, email: str, contexts: list[str],
               challenge: str, resource: str | None) -> str:
    code = "kbo_" + secrets.token_urlsafe(32)
    with _lock():
        data = _load()
        data["codes"][_hash(code)] = {
            "client_id": client_id, "redirect_uri": redirect_uri, "user_id": user_id, "email": email,
            "contexts": contexts, "challenge": challenge, "resource": resource, "used": False,
            "expires_at": timeutil.iso(_now() + timedelta(minutes=CODE_MINUTES))}
        _save(data)
    return code


def _new_keys(data: dict, gid: str) -> dict:
    access, refresh = "kba_" + secrets.token_urlsafe(32), "kbr_" + secrets.token_urlsafe(32)
    now = _now()
    g = data["grants"][gid]
    if g.get("refresh_hash"):
        g.setdefault("old_refresh", []).append(g["refresh_hash"])
        g["old_refresh"] = g["old_refresh"][-20:]
    g["refresh_hash"] = _hash(refresh)
    g["refresh_expires_at"] = timeutil.iso(now + timedelta(days=refresh_days()))
    data["access"][_hash(access)] = {"grant": gid, "expires_at": timeutil.iso(now + timedelta(minutes=access_minutes()))}
    return {"access_token": access, "token_type": "Bearer", "expires_in": access_minutes() * 60,
            "refresh_token": refresh, "scope": SCOPE}


def _check_client(c: dict | None, client_id: str, secret: str | None) -> dict:
    if c is None:
        raise OAuthError("invalid_client", "unknown client_id", 401)
    if c["token_endpoint_auth_method"] != "none":
        if not secret or not hmac.compare_digest(_hash(secret), c.get("secret_hash") or ""):
            raise OAuthError("invalid_client", "the client secret is wrong", 401)
    return c


def _pkce(verifier: str | None, challenge: str) -> bool:
    if not verifier or not re.match(r"^[A-Za-z0-9._~-]{43,128}$", verifier):
        return False
    made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(made, challenge)


def exchange_code(client_id: str, secret: str | None, code: str | None, redirect_uri: str | None,
                  verifier: str | None, resource: str | None = None) -> dict:
    """grant_type=authorization_code: a one-time code (with the PKCE verifier) for keys. A code used twice revokes
    the grant made from it."""
    with _lock():
        data = _load()
        c = _check_client(data["clients"].get(client_id), client_id, secret)
        rec = data["codes"].get(_hash(code or ""))
        if rec is None or rec["client_id"] != client_id or timeutil.parse(rec["expires_at"]) <= _now():
            raise OAuthError("invalid_grant", "the sign-in code is unknown or expired")
        if rec["used"]:
            if rec.get("grant") in data["grants"]:
                data["grants"][rec["grant"]]["revoked_at"] = timeutil.iso(_now())
                data["grants"][rec["grant"]]["revoked_by"] = "code used twice"
            _save(data)
            raise OAuthError("invalid_grant", "the sign-in code was already used")
        if redirect_uri != rec["redirect_uri"]:
            raise OAuthError("invalid_grant", "redirect_uri does not match the sign-in")
        if not _pkce(verifier, rec["challenge"]):
            raise OAuthError("invalid_grant", "the PKCE code_verifier does not match")
        if resource and rec.get("resource") and resource.rstrip("/") != rec["resource"].rstrip("/"):
            raise OAuthError("invalid_target", "resource does not match the sign-in")
        gid = "kbg_" + secrets.token_urlsafe(12)
        now = timeutil.iso(_now())
        data["grants"][gid] = {"client_id": client_id, "client_name": c["client_name"], "user_id": rec["user_id"],
                               "email": rec["email"], "contexts": rec["contexts"], "created_at": now,
                               "last_used": now, "revoked_at": None}
        rec["used"], rec["grant"] = True, gid
        out = _new_keys(data, gid)
        _save(data)
    return out


def refresh(client_id: str, secret: str | None, token: str | None) -> dict:
    """grant_type=refresh_token: new keys, the refresh key rotated. An old refresh key used again revokes the
    grant (someone copied it)."""
    h = _hash(token or "")
    with _lock():
        data = _load()
        _check_client(data["clients"].get(client_id), client_id, secret)
        gid, g = next(((i, g) for i, g in data["grants"].items() if g.get("refresh_hash") == h), (None, None))
        if g is None:
            old = next((i for i, g in data["grants"].items() if h in g.get("old_refresh", [])), None)
            if old and not data["grants"][old].get("revoked_at"):
                data["grants"][old]["revoked_at"] = timeutil.iso(_now())
                data["grants"][old]["revoked_by"] = "old refresh key used again"
                _save(data)
            raise OAuthError("invalid_grant", "the refresh key is unknown, used already, or revoked")
        if g["client_id"] != client_id:
            raise OAuthError("invalid_grant", "the refresh key belongs to another app")
        if g.get("revoked_at") or timeutil.parse(g["refresh_expires_at"]) <= _now():
            raise OAuthError("invalid_grant", "this app's access ended: connect it again")
        from kb.api import accounts
        if accounts.for_email(g["email"]) is None:
            raise OAuthError("invalid_grant", "this account can no longer sign in")
        g["last_used"] = timeutil.iso(_now())
        out = _new_keys(data, gid)
        _save(data)
    return out


def revoke_token(token: str | None) -> None:
    """RFC 7009: revoking an app's access or refresh key ends its whole grant. Unknown keys are ignored."""
    h = _hash(token or "")
    with _lock():
        data = _load()
        gid = (data["access"].get(h) or {}).get("grant") or next(
            (i for i, g in data["grants"].items() if g.get("refresh_hash") == h), None)
        if gid and not data["grants"][gid].get("revoked_at"):
            data["grants"][gid]["revoked_at"] = timeutil.iso(_now())
            data["grants"][gid]["revoked_by"] = "the app"
            _save(data)


def lookup(token: str) -> dict:
    """The grant an access key belongs to: {grant, user_id, email, contexts, client_name}. Unknown, expired or
    revoked → unauthorized (the app should refresh or connect again)."""
    from kb.api import accounts
    data = _load()
    a = data["access"].get(_hash(token))
    now = _now()
    if a is None or timeutil.parse(a["expires_at"]) <= now:
        raise KbError("unauthorized", "this app's key is unknown or expired", "refresh it, or connect the app again")
    g = data["grants"].get(a["grant"])
    if g is None or g.get("revoked_at"):
        raise KbError("unauthorized", "this app's access was revoked", "connect the app again")
    acct = accounts.for_email(g["email"])
    if acct is None or acct.user_id != g["user_id"]:
        raise KbError("unauthorized", "this account can no longer sign in", "ask the owner for an invite")
    if now - timeutil.parse(g["last_used"]) >= LAST_USED_EVERY:
        with _lock():
            d = _load()
            if a["grant"] in d["grants"]:
                d["grants"][a["grant"]]["last_used"] = timeutil.iso(now)
                _save(d)
    return {"grant": a["grant"], "user_id": g["user_id"], "email": g["email"], "contexts": g["contexts"],
            "client_name": g["client_name"]}


# ------------------------------------------------------------------------------------------ the Access page (step 5)
def grants_for(user_id: str) -> list[dict]:
    """The apps this user has connected and not revoked, newest first: {id, name, contexts, created_at, last_used}."""
    return sorted(({"id": gid, "name": g["client_name"], "contexts": g["contexts"], "created_at": g["created_at"],
                    "last_used": g.get("last_used")}
                   for gid, g in _load()["grants"].items() if g["user_id"] == user_id and not g.get("revoked_at")),
                  key=lambda g: g["created_at"], reverse=True)


def _own_grant(data: dict, user_id: str, gid: str) -> dict:
    g = data["grants"].get(gid)
    if g is None or g["user_id"] != user_id or g.get("revoked_at"):
        raise KbError("not_found", "no such connected app", "the Access page lists them")
    return g


def revoke_grant(user_id: str, gid: str) -> None:
    """Disconnect an app: its keys stop at once; it has to be connected again."""
    with _lock():
        data = _load()
        g = _own_grant(data, user_id, gid)
        g["revoked_at"], g["revoked_by"] = timeutil.iso(_now()), "the owner"
        _save(data)


def set_contexts(user_id: str, gid: str, contexts: list[str]) -> None:
    """Change which contexts an app reaches: from its next request."""
    with _lock():
        data = _load()
        _own_grant(data, user_id, gid)["contexts"] = list(contexts)
        _save(data)
