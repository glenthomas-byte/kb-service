"""WebSocket /ws (plan 2.1, 2.8): run any tool and watch its trace live; or subscribe to every traced request.

Client → {"id": "r1", "op": "<tool name>", "args": {...}}          run a tool (same route, auth and tracing as REST)
         {"op": "subscribe"} | {"op": "unsubscribe"} | {"op": "ping"}
Server → {"type": "hello", "user": ...}
         {"id", "type": "event", "event": {...}}                    trace events of that call, as they happen
         {"id", "type": "result", "data": {...}} | {"id", "type": "error", "error": {code, message, hint}}
         {"type": "live", "event": {...}}                           after subscribe: every request of this user
Auth: local mode — loopback only (`?user=` picks a user); token mode — `?token=` or an `Authorization: Bearer` header; google mode — those, or the web's session
cookie (D-057)."""
import asyncio
import os

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from kb import config, trace
from kb.api import mcp_bridge, tokens
from kb.services.errors import KbError


def _who(ws: WebSocket) -> tuple[str, dict]:
    """(user, headers to forward on in-process calls)."""
    mode = os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")
    if mode == "local":
        host = ws.client.host if ws.client else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise KbError("forbidden", "local mode only accepts connections from this computer")
        from kb.api.deps import USER_HEADER, local_user
        asked = ws.query_params.get("user")
        return local_user(asked), ({USER_HEADER: asked.strip()} if asked and asked.strip() else {})
    tok = ws.query_params.get("token") or ws.headers.get("authorization", "").partition(" ")[2]
    if mode == "google" and not tok:                  # the web's session cookie (D-057)
        from kb.api import sessions
        sid = ws.cookies.get(sessions.COOKIE)
        s = sessions.lookup(sid)
        if s is None:
            raise KbError("unauthorized", "please sign in", "sign in with Google at /auth/google/start")
        return s["user_id"], {"Cookie": f"{sessions.COOKIE}={sid}"}
    if not tok:
        raise KbError("unauthorized", "an access token is required", "connect with ?token=<token>")
    from kb.api.deps import resolve_key
    return resolve_key(tok.strip()), {"Authorization": f"Bearer {tok.strip()}"}


def mount(app: FastAPI) -> None:
    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        try:
            user, auth_headers = _who(websocket)
        except KbError as e:
            await websocket.send_json({"type": "error", "error": e.to_dict()})
            await websocket.close(code=4401 if e.code == "unauthorized" else 4403)
            return
        loop = asyncio.get_running_loop()
        out: asyncio.Queue = asyncio.Queue()
        tools = mcp_bridge.build_tools(app)
        client = (websocket.client.host, websocket.client.port) if websocket.client else ("127.0.0.1", 0)
        pending: set[str] = set()

        def on_event(ev):                               # from worker threads
            if ev.get("user_id") != user:
                return
            rid = ev.get("request_id")
            if rid in pending:
                loop.call_soon_threadsafe(out.put_nowait, {"id": rid, "type": "event", "event": ev})
            if live["on"]:
                loop.call_soon_threadsafe(out.put_nowait, {"type": "live", "event": ev})
        live = {"on": False}
        trace.subscribe(on_event)

        async def sender():
            while True:
                await websocket.send_json(await out.get())

        async def run(rid: str, name: str, args: dict):
            pending.add(rid)
            try:
                headers = {**auth_headers, "X-KB-Channel": "ws", "X-KB-Request-Id": rid}
                status, data = await mcp_bridge.dispatch(app, tools, name, args, headers, client)
                if status >= 400:
                    err = data.get("error") if isinstance(data, dict) else None
                    msg = {"id": rid, "type": "error", "error": err or {"code": "internal", "message": str(data)}}
                else:
                    msg = {"id": rid, "type": "result", "data": data}
                # same FIFO as the trace events scheduled from threads, so the result always comes after them
                loop.call_soon(out.put_nowait, msg)
            finally:
                await asyncio.sleep(0)
                pending.discard(rid)

        send_task = asyncio.create_task(sender())
        tasks: set = set()
        await out.put({"type": "hello", "user": user, "tools": sorted(tools)})
        try:
            while True:
                msg = await websocket.receive_json()
                op = msg.get("op")
                if op == "subscribe":
                    live["on"] = True
                elif op == "unsubscribe":
                    live["on"] = False
                elif op == "ping":
                    out.put_nowait({"type": "pong"})
                elif op in tools:
                    t = asyncio.create_task(run(str(msg.get("id") or op), op, msg.get("args") or {}))
                    tasks.add(t)
                    t.add_done_callback(tasks.discard)
                else:
                    out.put_nowait({"id": msg.get("id"), "type": "error",
                                    "error": {"code": "validation", "message": f"unknown op {op!r}",
                                              "hint": "use a tool name, subscribe, unsubscribe or ping"}})
        except WebSocketDisconnect:
            pass
        finally:
            trace.unsubscribe(on_event)
            send_task.cancel()
