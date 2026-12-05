"""Request dependencies: who the caller is (plan 2.2): local, token or google mode (D-057)."""
import os

from fastapi import Request

from kb import config
from kb.api.tracing import name_trace
from kb.services.errors import KbError


USER_HEADER = "x-kb-user"


def resolve_key(token: str, request: Request | None = None) -> str:
    """The user a key belongs to: an AI app's key from signing in (kba_…, D-057 step 3; its contexts go on
    request.state.kb_contexts) or a program key (kb_…)."""
    from kb.api import oauth, tokens
    if token.startswith("kba_"):
        g = oauth.lookup(token)
        if request is not None:
            request.state.kb_contexts = g["contexts"]
            request.state.kb_app = g["grant"]
            app_may_call(request, g)
        return g["user_id"]
    user = tokens.resolve(token)
    limit = tokens.lookup(token).get("contexts")
    if limit is not None and request is not None:     # a program key limited to some contexts (D-057 step 5)
        request.state.kb_contexts = limit
        app_may_call(request, {"user_id": user, "contexts": limit})
    return user


def app_may_call(request: Request, grant: dict) -> None:
    """An AI app's key (D-057 step 4), or a program key limited to some contexts (step 5), calls the memory's AI
    tools only (what /mcp offers), and when limited not those that do not follow contexts yet
    (key_reach.LIMITED_REFUSED)."""
    from kb.api import mcp_bridge
    from kb.services import key_reach
    op = getattr(request.scope.get("route"), "operation_id", None)
    if op is None or op in mcp_bridge.HIDDEN_FROM_AI:
        raise KbError("forbidden", "this key works only with the memory's AI tools (/mcp)",
                      "the web pages use their own sign-in")
    if (err := key_reach.refused(grant["user_id"], grant["contexts"], op)) is not None:
        raise err


def auth_mode() -> str:
    """local | token | google: KB_AUTH_MODE, else auth.mode."""
    return os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")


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
    `Authorization: Bearer <token>` (X-KB-User is ignored). google (D-057): a key as in token mode, else the web's
    session cookie from Sign in with Google."""
    from kb.api import ratelimit, tokens
    mode = auth_mode()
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
    if mode in ("token", "google"):
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if mode == "google" and not token.strip():      # the web: the session cookie from Sign in with Google
            from kb.api import sessions
            s = sessions.lookup(request.cookies.get(sessions.COOKIE))
            if s is None:
                raise KbError("unauthorized", "please sign in", "sign in with Google at /auth/google/start")
            user = s["user_id"]
            ratelimit.check(f"session:{user}")
        else:                                           # programs and AI apps: a key
            if scheme.lower() != "bearer" or not token.strip():
                raise KbError("unauthorized", "an access token is required",
                              "send `Authorization: Bearer <token>`; create one with `kb tokens create <user>`")
            user = resolve_key(token.strip(), request)
            ratelimit.check(f"token:{token.strip()[:tokens.PREFIX_LEN]}")
        name_trace(request, user)
        request.state.kb_user = user        # for the waiting-work note on MCP replies
        return user
    raise KbError("internal", f"unknown auth.mode {mode!r}", "use local, token or google")


def mcp(read_only: bool, destructive: bool = False, idempotent: bool = True, open_world: bool = False) -> dict:
    """MCP tool annotations for a route (plan 2.1), read by the bridge."""
    return {"x-mcp": {"readOnlyHint": read_only, "destructiveHint": destructive, "idempotentHint": idempotent,
                      "openWorldHint": open_world}}


def current_operator(request: Request) -> str:
    """Who may read /metrics and /api/admin (plan 13.3, D-038 item 6): in local mode this computer (the owner runs
    it); in token mode an operator token only — a user's token is refused, and an operator token reads nothing
    else."""
    from kb.api import tokens
    mode = auth_mode()
    if mode == "local":
        host = request.client.host if request.client else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise KbError("forbidden", "local mode only accepts connections from this computer",
                          "set auth.mode: token and use an operator token")
        return "local"
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if mode == "google" and not token.strip():          # a signed-in account with the operator flag (D-057)
        from kb.api import accounts, sessions
        s = sessions.lookup(request.cookies.get(sessions.COOKIE))
        if s is None:
            raise KbError("unauthorized", "please sign in", "sign in with Google at /auth/google/start")
        a = accounts.for_user(s["user_id"])
        if not (a and a.operator):
            raise KbError("forbidden", "this needs an operator", "ask the owner of this memory service")
        return a.email
    if scheme.lower() != "bearer" or not token.strip():
        raise KbError("unauthorized", "an operator token is required",
                      "send `Authorization: Bearer <token>`; create one with `kb tokens create <name> --operator`")
    t = tokens.lookup(token.strip())
    if t.get("role", "user") != "operator":
        raise KbError("forbidden", "this needs an operator token", "`kb tokens create <name> --operator`")
    return t["label"]


def current_web_user(request: Request) -> str:
    """The Access page (D-057 step 5): managing apps and keys needs the person themself — signed in on the web
    (google), this computer (local), or a full key typed into the web (token mode). An app's key, a key limited to
    some contexts, and in google mode any key, are refused: a key cannot make or change keys."""
    from kb import contexts
    if auth_mode() == "google" and request.headers.get("authorization"):
        raise KbError("forbidden", "apps and keys are managed on the web, signed in", "open the Access page")
    user = current_user(request)
    if contexts.key_contexts() is not None or getattr(request.state, "kb_contexts", None) is not None:
        raise KbError("forbidden", "a key limited to some contexts cannot manage keys", "open the Access page")
    return user


def current_owner(request: Request) -> str:
    """A caller who may invite and withdraw (D-057): in local mode this computer's user (the laptop's owner);
    otherwise a signed-in account with the owner role."""
    from kb.api import accounts
    user = current_web_user(request)                 # the person themself, never a key (step 5)
    mode = auth_mode()
    if mode != "local" and not accounts.is_owner(user):
        raise KbError("forbidden", "only an owner can manage access", "ask the owner of this memory service")
    return user
