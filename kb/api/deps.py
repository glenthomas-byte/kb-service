"""Request dependencies: who the caller is (plan 2.2). Step 2 implements local mode; token mode arrives in step 4."""
import os

from fastapi import Request

from kb import config
from kb.api.tracing import name_trace
from kb.services.errors import KbError


def current_user(request: Request) -> str:
    """Who the caller is. local: the configured user, loopback only. token: from `Authorization: Bearer <token>`."""
    from kb.api import ratelimit, tokens
    mode = os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")
    if mode == "local":
        host = request.client.host if request.client else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise KbError("forbidden", "local mode only accepts connections from this computer",
                          "set auth.mode: token to allow remote clients")
        user = os.environ.get("KB_LOCAL_USER") or config.get("auth", "local_user")
        if not user:
            raise KbError("internal", "auth.local_user is not set in config.yaml")
        ratelimit.check(f"local:{user}")
        name_trace(request, user)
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
        return user
    raise KbError("internal", f"unknown auth.mode {mode!r}", "use local or token")


def mcp(read_only: bool, destructive: bool = False, idempotent: bool = True, open_world: bool = False) -> dict:
    """MCP tool annotations for a route (plan 2.1), read by the bridge."""
    return {"x-mcp": {"readOnlyHint": read_only, "destructiveHint": destructive, "idempotentHint": idempotent,
                      "openWorldHint": open_world}}
