"""Expose a FastAPI app's /api endpoints as MCP tools at /mcp, on the same app and port.

Each endpoint is one tool: name = the route's operation_id, description = its summary and docstring,
inputs = path + query parameters + JSON body fields (from the app's OpenAPI schema). A tool call is
dispatched in-process to the endpoint itself, so the REST endpoint is the single definition of each action.
"""
import contextlib
import json

import httpx
import mcp_types as types
from fastapi import FastAPI
from mcp.server.lowlevel.server import Server


def _resolve(schema: dict, components: dict) -> dict:
    """Inline $ref and anyOf-with-null so MCP clients see plain JSON Schema."""
    if "$ref" in schema:
        return _resolve(components[schema["$ref"].split("/")[-1]], components)
    out = {k: v for k, v in schema.items() if k not in ("title",)}
    if "anyOf" in out:
        non_null = [s for s in out["anyOf"] if s.get("type") != "null"]
        if len(non_null) == 1:
            out.pop("anyOf")
            out.update(_resolve(non_null[0], components))
    if "items" in out:
        out["items"] = _resolve(out["items"], components)
    if "properties" in out:
        out["properties"] = {k: _resolve(v, components) for k, v in out["properties"].items()}
    return out


def _tools(app: FastAPI, prefix: str) -> dict[str, dict]:
    spec = app.openapi()
    components = spec.get("components", {}).get("schemas", {})
    tools = {}
    for path, ops in spec["paths"].items():
        if not path.startswith(prefix):
            continue
        for method, op in ops.items():
            props, required, where = {}, [], {}
            for p in op.get("parameters", []):
                props[p["name"]] = {**_resolve(p["schema"], components),
                                    **({"description": p["description"]} if p.get("description") else {})}
                where[p["name"]] = p["in"]
                if p.get("required"):
                    required.append(p["name"])
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if body:
                b = _resolve(body, components)
                for k, v in b.get("properties", {}).items():
                    props[k] = v
                    where[k] = "body"
                required += [k for k in b.get("required", []) if op["requestBody"].get("required")]
            desc = op.get("summary", "")
            if op.get("description"):
                desc += "\n\n" + op["description"]
            tools[op["operationId"]] = {
                "method": method.upper(), "path": path, "where": where, "description": desc.strip(),
                "schema": {"type": "object", "properties": props, "required": required},
            }
    return tools


def mount_mcp(app: FastAPI, name: str, instructions: str, prefix: str = "/api", path: str = "/mcp") -> None:
    """Add an MCP endpoint at `path` whose tools are the app's routes under `prefix`.
    Call after all routes are defined."""
    tools = _tools(app, prefix)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb", timeout=600,
                               headers={"X-KB-Channel": "mcp"})  # traces record which channel a request came from

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=[
            types.Tool(name=n, description=t["description"], input_schema=t["schema"]) for n, t in tools.items()])

    async def call_tool(ctx, params):
        t = tools.get(params.name)
        if not t:
            return types.CallToolResult(is_error=True, content=[types.TextContent(type="text", text=f"unknown tool {params.name}")])
        args = params.arguments or {}
        url = t["path"]
        query, body = {}, {}
        for k, v in args.items():
            if v is None:
                continue
            w = t["where"].get(k)
            if w == "path":
                url = url.replace("{" + k + "}", str(v))
            elif w == "query":
                query[k] = v
            elif w == "body":
                body[k] = v
        r = await client.request(t["method"], url, params=query,
                                 json=body if "body" in t["where"].values() else None)
        try:
            data = r.json()
        except ValueError:
            data = r.text
        if r.status_code >= 400:
            detail = data.get("detail", data) if isinstance(data, dict) else data
            return types.CallToolResult(is_error=True, content=[types.TextContent(type="text", text=f"HTTP {r.status_code}: {detail}")])
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))])

    server = Server(name, instructions=instructions, on_list_tools=list_tools, on_call_tool=call_tool)
    mcp_app = server.streamable_http_app(streamable_http_path=path)

    # the MCP session manager must run for the lifetime of the FastAPI app
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        async with server.session_manager.run(), inner(a) as state:
            yield state

    app.router.lifespan_context = lifespan
    app.mount("/", mcp_app)  # serves `path`; mounted last so the REST routes win
