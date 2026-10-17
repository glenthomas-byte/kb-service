"""The application (plan 2.1, D-023): REST under /api, MCP at /mcp (generated from REST), WebSocket at /ws."""
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from kb import __version__, config
from kb.api import mcp_bridge
from kb.api.tracing import TraceMiddleware
from kb.api import ws
from kb.api.routes import connectors, messages, read, review, tasks, timeline, traces
from kb.jobs import scheduler
from kb.logging import get_logger
from kb.services.errors import KbError

log = get_logger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(title="kb-service", version=__version__,
                  description="Personal knowledge base: REST /api, MCP /mcp, WebSocket /ws")

    @app.exception_handler(KbError)
    async def kb_error(_: Request, e: KbError):
        headers = {"Retry-After": str(e.retry_after)} if getattr(e, "retry_after", None) else None
        if e.code == "unauthorized":
            headers = {**(headers or {}), "WWW-Authenticate": "Bearer"}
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
        return {"status": "ready", "version": __version__, "auth": config.get("auth", "mode", default="local")}

    app.add_middleware(TraceMiddleware)
    app.include_router(read.router)
    app.include_router(tasks.router)
    app.include_router(review.router)
    app.include_router(messages.router)
    app.include_router(connectors.router)
    app.include_router(timeline.router)
    app.include_router(traces.router)
    ws.mount(app)
    mcp_bridge.mount(app)                       # last: MCP is generated from the routes above
    scheduler.mount(app)                        # sweep every user on a timer when KB_SCHEDULER=1 (kb serve)
    return app


app = create_app()
