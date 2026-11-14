"""Request dependencies: who the caller is (plan 2.2). Step 2 implements local mode; token mode arrives in step 4."""
import os

from fastapi import Request

from kb import config
from kb.api.tracing import name_trace
from kb.services.errors import KbError


USER_HEADER = "x-kb-user"


def local_user(asked: str | None) -> str:
    """Local mode: the user asked for (the web page's picker: X-KB-User, or ?user= on the socket) when it exists,
    else the configured one. This computer's owner can read every user's folder anyway (D-047 item 1)."""
    if asked and asked.strip():
        from kb.jobs.scheduler import users
        if asked.strip() not in users():
            from kb.services.errors import not_found
            raise not_found(f"user {asked.strip()}", "the users are listed at /api/users")
        return asked.strip()
    user = os.environ.get("KB_LOCAL_USER") or config.get("auth", "local_user")
    if not user:
        raise KbError("internal", "auth.local_user is not set in config.yaml")
    return user


def current_user(request: Request) -> str:
    """Who the caller is. local: the configured user (or the one the page picked), loopback only. token: from
    `Authorization: Bearer <token>` (X-KB-User is ignored)."""
    from kb.api import ratelimit, tokens
    mode = os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")
    if mode == "local":
        host = request.client.host if request.client else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise KbError("forbidden", "local mode only accepts connections from this computer",
                          "set auth.mode: token to allow remote clients")
        user = local_user(request.headers.get(USER_HEADER))
        ratelimit.check(f"local:{user}")
        name_trace(request, user)
        request.state.kb_user = user        # for the waiting-work note on MCP replies
        return user
    if mode == "token":
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise KbError("unauthorized", "an access token is required",
                          "send `Authorization: Bearer <token>`; create one with `kb tokens create <user>`")
        user = tokens.resolve(token.strip())
        ratelimit.check(f"token:{token.strip()[:tokens.PREFIX_LEN]}")
        name_trace(request, user)
        request.state.kb_user = user        # for the waiting-work note on MCP replies
        return user
    raise KbError("internal", f"unknown auth.mode {mode!r}", "use local or token")


def mcp(read_only: bool, destructive: bool = False, idempotent: bool = True, open_world: bool = False) -> dict:
    """MCP tool annotations for a route (plan 2.1), read by the bridge."""
    return {"x-mcp": {"readOnlyHint": read_only, "destructiveHint": destructive, "idempotentHint": idempotent,
                      "openWorldHint": open_world}}


def current_operator(request: Request) -> str:
    """Who may read /metrics and /api/admin (plan 13.3, D-038 item 6): in local mode this computer (the owner runs
    it); in token mode an operator token only — a user's token is refused, and an operator token reads nothing
    else."""
    from kb.api import tokens
    mode = os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")
    if mode == "local":
        host = request.client.host if request.client else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise KbError("forbidden", "local mode only accepts connections from this computer",
                          "set auth.mode: token and use an operator token")
        return "local"
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise KbError("unauthorized", "an operator token is required",
                      "send `Authorization: Bearer <token>`; create one with `kb tokens create <name> --operator`")
    t = tokens.lookup(token.strip())
    if t.get("role", "user") != "operator":
        raise KbError("forbidden", "this needs an operator token", "`kb tokens create <name> --operator`")
    return t["label"]
