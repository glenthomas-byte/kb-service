"""Every /api request is traced (plan 2.8): a pure-ASGI middleware opens the trace, the user dependency names it
(user + tool), and the response carries X-Trace-Id. Channel comes from X-KB-Channel (mcp, ws) — default rest."""
import time

from kb import trace

UNTRACED = ("/api/traces",)


class TraceMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api") or path.startswith(UNTRACED):
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        t, token = trace.begin(path, {"method": scope["method"], "path": path,
                                      "query": scope.get("query_string", b"").decode()[:500]},
                               headers.get("x-kb-channel", "rest"), headers.get("x-kb-request-id"))
        status = {"code": 500}

        async def send_wrapped(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (b"x-trace-id", t.id.encode())]
            await send(message)
        from kb import metrics
        try:
            await self.app(scope, receive, send_wrapped)
        except Exception as e:
            trace.finish(t, token, "error", f"{type(e).__name__}: {e}"[:500])
            metrics.observe_request(t.kind, t.channel, 500, time.perf_counter() - t.t0, t.user_id)
            raise
        ok = status["code"] < 400
        trace.finish(t, token, "ok" if ok else "error", None if ok else f"HTTP {status['code']}")
        # unnamed (refused before the caller was known): the path, not one series per id
        tool = t.kind if not t.kind.startswith("/") else "unidentified"
        metrics.observe_request(tool, t.channel, status["code"], time.perf_counter() - t.t0, t.user_id)


def name_trace(request, user_id: str) -> None:
    """From the user dependency: attach the user and the tool name (operation id) to the current trace."""
    t = trace.current()
    if t is None:
        return
    route = request.scope.get("route")
    if route is not None and getattr(route, "operation_id", None):
        t.kind = route.operation_id
    trace.set_user(user_id)
