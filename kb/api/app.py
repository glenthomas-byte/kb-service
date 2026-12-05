"""The application (plan 2.1, D-023): REST under /api, MCP at /mcp (generated from REST), WebSocket at /ws."""
import json
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from kb import __version__, config
from kb.api import mcp_bridge
from kb.api.deps import current_operator
from kb.api.tracing import TraceMiddleware
from kb.api import ws
from kb.api.routes import (access, admin, auth, connectors, contexts, keys, messages, never_store, oauth, priors,
                           read, requests, review, sources, tasks, timeline, traces)
from kb.jobs import scheduler
from kb.logging import get_logger
from kb.services.errors import KbError

log = get_logger(__name__)


def _www_authenticate() -> str:
    """With app sign-in on (google mode), a refused key points the app at where to sign in (RFC 9728)."""
    from kb.api.deps import auth_mode
    if auth_mode() == "google":
        from kb.api.routes.oauth import resource_metadata_url
        return f'Bearer resource_metadata="{resource_metadata_url()}"'
    return "Bearer"


class KeyContexts:
    """D-057 step 4: a request with an AI app's key (kba_…), or a program key limited to some contexts (step 5),
    runs with that key's contexts in force
    (kb.contexts.key_limit), so every search, list and check below sees only them. Plain ASGI, so the limit holds
    for the whole request (and a WebSocket's whole connection) in every thread it uses."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
            scheme, _, key = auth.partition(" ")
            if scope["type"] == "websocket" and not key:
                from urllib.parse import parse_qs
                key = (parse_qs(scope.get("query_string", b"").decode()).get("token") or [""])[0]
                scheme = "bearer"
            key = key.strip()
            if scheme.lower() == "bearer" and key.startswith(("kba_", "kb_")):
                from starlette.concurrency import run_in_threadpool
                from kb import contexts
                from kb.api import oauth, tokens
                try:
                    limit = (await run_in_threadpool(oauth.lookup, key))["contexts"] if key.startswith("kba_") \
                        else (await run_in_threadpool(tokens.lookup, key)).get("contexts")
                except KbError:
                    limit = None                   # refused by the route's own check, with the right status
                if limit is not None:              # an app's key, or a program key limited to some contexts
                    with contexts.key_limit(limit):
                        return await self.app(scope, receive, send)
        return await self.app(scope, receive, send)


def create_app() -> FastAPI:
    app = FastAPI(title="kb-service", version=__version__,
                  description="Personal knowledge base: REST /api, MCP /mcp, WebSocket /ws")

    @app.exception_handler(KbError)
    async def kb_error(_: Request, e: KbError):
        headers = {"Retry-After": str(e.retry_after)} if getattr(e, "retry_after", None) else None
        if e.code == "unauthorized":
            headers = {**(headers or {}), "WWW-Authenticate": _www_authenticate()}
        return JSONResponse(status_code=e.status, content={"error": e.to_dict()}, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, e: RequestValidationError):
        reasons = "; ".join(f"{'.'.join(str(x) for x in err['loc'][1:])}: {err['msg']}" for err in e.errors())
        return JSONResponse(status_code=422, content={"error": {"code": "validation", "message": reasons}})

    @app.exception_handler(Exception)
    async def internal_error(_: Request, e: Exception):
        log.error("unhandled error", error=f"{type(e).__name__}: {e}")
        return JSONResponse(status_code=500, content={"error": {"code": "internal", "message": f"{type(e).__name__}"}})

    @app.get("/health", include_in_schema=False)
    def health():
        from kb.api.deps import auth_mode
        return {"status": "ready", "version": __version__, "auth": auth_mode()}

    @app.get("/ready", include_in_schema=False)
    def ready():
        """Can it serve (plan 13.5): data folder writable, base schema loaded. 503 if not. One user's stores not
        opening is reported ("ready, with problems") but never makes the whole service unready, so an orchestrator
        does not restart everyone over one user (D-040 item 8); encryption likewise (13.6)."""
        checks = readiness()
        ok = all(v == "ok" for k, v in checks.items() if k not in ("encryption", "users"))
        status = "not ready" if not ok else "ready" if checks["users"] == "ok" else "ready, with problems"
        return JSONResponse(status_code=200 if ok else 503, content={"status": status, "checks": checks})

    @app.get("/metrics", include_in_schema=False)
    def prometheus(_: str = Depends(current_operator)):
        """Prometheus text (plan 13.4)."""
        from kb import metrics
        from kb.jobs.scheduler import users
        return PlainTextResponse(metrics.render(users()), media_type="text/plain; version=0.0.4")

    origins = config.get("server", "cors_origins", default=[]) or []
    if origins:                                 # off by default: the web app comes from this server
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=list(origins), allow_methods=["*"],
                           allow_headers=["Authorization", "Content-Type"])

    app.add_middleware(TraceMiddleware)

    @app.middleware("http")
    async def mcp_sign_in(request: Request, call_next):
        """google mode (D-057 step 3): /mcp needs a key before anything else, so an AI app without one (or with an
        expired one) is told, by a plain 401, where to sign in — that is how MCP clients find the sign-in."""
        from kb.api.deps import auth_mode
        if request.url.path.rstrip("/") == "/mcp" and auth_mode() == "google":
            scheme, _, key = request.headers.get("authorization", "").partition(" ")
            try:
                if scheme.lower() != "bearer" or not key.strip():
                    raise KbError("unauthorized", "sign in to use this memory", "connect the app to start signing in")
                from starlette.concurrency import run_in_threadpool
                from kb.api.deps import resolve_key
                await run_in_threadpool(resolve_key, key.strip())
            except KbError as e:
                return JSONResponse(status_code=e.status, content={"error": e.to_dict()},
                                    headers={"WWW-Authenticate": _www_authenticate()} if e.status == 401 else None)
        return await call_next(request)

    @app.middleware("http")
    async def waiting_work(request: Request, call_next):
        """MCP calls (D-049 item 2): tell the MCP layer how many AI tasks wait for this caller, so its reply can say
        so. Only for the caller's own user, after the route has worked out who that is."""
        response = await call_next(request)
        user = getattr(request.state, "kb_user", None)
        if user and request.headers.get("x-kb-channel") == "mcp" and response.status_code < 400:
            from starlette.concurrency import run_in_threadpool
            from kb.services.tasks import waiting_by_kind
            try:
                response.headers[mcp_bridge.WAITING_HEADER] = json.dumps(await run_in_threadpool(waiting_by_kind, user))
            except Exception as e:                       # never fail a call over the note
                log.warning("waiting-work note failed", error=f"{type(e).__name__}: {e}")
        return response

    app.add_middleware(KeyContexts)             # outermost: the app's contexts hold for everything above
    app.include_router(read.router)
    app.include_router(tasks.router)
    app.include_router(review.router)
    app.include_router(messages.router)
    app.include_router(connectors.router)
    app.include_router(timeline.router)
    app.include_router(traces.router)
    app.include_router(admin.router)
    app.include_router(priors.router)
    app.include_router(contexts.router)
    app.include_router(requests.router)
    app.include_router(sources.router)
    app.include_router(never_store.router)          # suggest_never_store first: before the web's /{rule_id}
    app.include_router(never_store.web)
    app.include_router(access.router)
    app.include_router(keys.router)
    app.include_router(auth.router)
    app.include_router(oauth.router)
    ws.mount(app)
    mount_web(app)                              # the web app at / (D-037 item 3)
    mcp_bridge.mount(app)                       # last: MCP is generated from the routes above
    scheduler.mount(app)                        # sweep every user on a timer when KB_SCHEDULER=1 (kb serve)
    return app


def readiness() -> dict[str, str]:
    import uuid
    from kb import encryption
    from kb.jobs.scheduler import users
    from kb.schema import registry
    from kb.services.context import ctx
    out: dict[str, str] = {}
    root = config.users_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".ready-{uuid.uuid4().hex}"
        probe.write_text("ok")
        probe.unlink()
        out["data_folder"] = "ok"
    except OSError as e:
        out["data_folder"] = f"not writable: {e}"
    try:
        registry.load_base()
        out["schema"] = "ok"
    except Exception as e:
        out["schema"] = f"failed: {type(e).__name__}"
    bad = []
    try:
        names = users()
    except OSError as e:                          # the data folder itself: already reported above
        names, bad = [], [f"cannot be listed: {type(e).__name__}"]
    for u in names:
        try:
            c = ctx(u)
            c.manifest, c.schema                  # noqa: B018 — opening them is the check
        except Exception as e:
            bad.append(f"{u}: {type(e).__name__}")
    out["users"] = "ok" if not bad else "; ".join(bad)
    out["encryption"] = encryption.warning(str(root)) or "ok"
    return out


def web_dist() -> Path:
    return Path(config.get("web", "dist", default=str(config.ROOT / "web" / "dist")))


def mount_web(app: FastAPI) -> None:
    """The built web app (`kb web build`) at /: index.html at /, each top-level folder (assets, fonts) and file of
    the build at its own path. Registered before MCP, which takes everything else. Its pages call /api and /ws like
    any client, with the same checks; nothing is served when it has not been built."""
    d = web_dist()
    if not (d / "index.html").exists():
        return
    for p in sorted(d.iterdir()):
        if p.is_dir():
            app.mount(f"/{p.name}", StaticFiles(directory=p), name=f"web-{p.name}")
        elif p.name != "index.html":
            app.add_api_route(f"/{p.name}", _file(p), methods=["GET"], include_in_schema=False)
    app.add_api_route("/", _file(d / "index.html", no_cache=True), methods=["GET"], include_in_schema=False)


def _file(p: Path, no_cache: bool = False):
    def serve():
        return FileResponse(p, headers={"Cache-Control": "no-cache"} if no_cache else None)
    return serve


app = create_app()
