"""MCP aggregator: one Server that proxies many upstreams as ``ns__tool``."""
import json

from mcp import types
from mcp.server.lowlevel import Server

from . import scoping


def _schema(tool):
    s = getattr(tool, "inputSchema", None)
    if not isinstance(s, dict) or not s:
        return {"type": "object", "properties": {}}
    return s


def _text(payload) -> list:
    if isinstance(payload, str):
        body = payload
    else:
        body = json.dumps(payload, indent=2, default=str)
    return [types.TextContent(type="text", text=body)]


def build_server(manager) -> Server:
    server = Server("farm-addons", version="0.1.0",
                    instructions=(
                        "Farm Addons aggregates MCP servers hosted by the "
                        "Llama-RPC-Farm box. Upstream tools are namespaced as "
                        "'<server>__<tool>'. Use addons_* meta-tools to discover "
                        "what is available and which servers you may access."))

    def _visible():
        return manager.connections_allowed()

    @server.list_tools()
    async def list_tools() -> list:
        tools = [
            types.Tool(
                name="addons_list_servers",
                description="List MCP servers hosted by Farm Addons that you may use.",
                inputSchema={"type": "object", "properties": {}},
            ),
            types.Tool(
                name="addons_list_tools",
                description="List every tool exposed by your allowed MCP servers.",
                inputSchema={"type": "object", "properties": {}},
            ),
            types.Tool(
                name="addons_search_tools",
                description="Search tool names/descriptions across your allowed servers.",
                inputSchema={"type": "object", "properties": {
                    "query": {"type": "string", "description": "substring to match"}},
                    "required": ["query"]},
            ),
        ]
        for conn in _visible():
            for t in conn.tools:
                tools.append(types.Tool(
                    name=f"{conn.namespace}__{t.name}",
                    description=(t.description or "")[:1024],
                    inputSchema=_schema(t),
                ))
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list:
        arguments = arguments or {}
        if name == "addons_list_servers":
            rows = [{
                "id": c.id,
                "namespace": c.namespace,
                "status": c.status,
                "tools": len(c.tools),
                "display_name": c.server.get("display_name") or c.namespace,
            } for c in _visible()]
            return _text(rows)
        if name == "addons_list_tools":
            rows = [{
                "server": c.namespace,
                "tool": t.name,
                "description": (t.description or "")[:200],
            } for c in _visible() for t in c.tools]
            return _text(rows)
        if name == "addons_search_tools":
            q = str(arguments.get("query") or "").lower()
            rows = [{
                "server": c.namespace,
                "tool": f"{c.namespace}__{t.name}",
                "description": (t.description or "")[:200],
            } for c in _visible() for t in c.tools
                if q in t.name.lower() or q in (t.description or "").lower()]
            return _text(rows)

        namespace, sep, tool = name.partition("__")
        if not sep:
            return _text(f"unknown tool '{name}'")
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None:
            return _text(f"unknown server namespace '{namespace}'")
        if allowed is not None and conn.namespace not in allowed and conn.id not in allowed:
            return _text(f"access denied: server '{namespace}' is not allowed for this key")
        try:
            result = await manager.call_tool(conn.id, tool, arguments)
        except Exception as e:
            return _text(f"upstream call failed: {e}")
        content = list(getattr(result, "content", []) or [])
        if getattr(result, "isError", False) and not content:
            return _text("upstream returned an error")
        return content or _text("")

    return server
