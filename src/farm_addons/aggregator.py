"""MCP aggregator: one Server that proxies many upstreams as ``ns__tool``."""
import base64
import json
from urllib.parse import urlparse

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from pydantic import AnyUrl

from . import config, scoping

_RES_SCHEME = "farm-resource"


def _encode_resource_uri(namespace: str, uri) -> str:
    token = base64.urlsafe_b64encode(str(uri).encode("utf-8")).decode("ascii")
    return f"{_RES_SCHEME}://{namespace}/{token.rstrip('=')}"


def _decode_resource_uri(uri) -> tuple:
    p = urlparse(str(uri))
    namespace = p.netloc
    token = p.path.lstrip("/")
    if not namespace or not token:
        raise ValueError("not a farm resource uri")
    pad = "=" * (-len(token) % 4)
    original = base64.urlsafe_b64decode(token + pad).decode("utf-8")
    return namespace, original


def _server_allowed(conn, allowed) -> bool:
    return (allowed is None or conn.namespace in allowed or conn.id in allowed)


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


def _error(message: str, code: str = "error", **extra) -> "types.CallToolResult":
    """Structured tool error — clients see isError=True, not fake success."""
    payload = {"error": {"code": code, "message": message}}
    if extra:
        payload["error"].update({k: v for k, v in extra.items() if v is not None})
    return types.CallToolResult(
        content=[types.TextContent(type="text",
                                   text=json.dumps(payload, default=str))],
        structuredContent=payload,
        isError=True)


def _glob_match(pattern: str, value: str) -> bool:
    import fnmatch
    return fnmatch.fnmatchcase(value, pattern)


def tool_is_destructive(namespace: str, tool) -> bool:
    """Destructive if the upstream marks destructiveHint, or an admin policy
    pattern matches ``<namespace>__<name>`` / ``<namespace>::<name>``."""
    ann = getattr(tool, "annotations", None)
    if ann is not None and getattr(ann, "destructiveHint", None) is True:
        return True
    name = getattr(tool, "name", str(tool))
    full = f"{namespace}__{name}"
    alt = f"{namespace}::{name}"
    for pat in config.destructive_patterns():
        if _glob_match(pat, full) or _glob_match(pat, alt):
            return True
    return False


def _visible_tools(conn):
    return [t for t in conn.tools
            if scoping.tool_allowed(conn.namespace, getattr(t, "name", ""))]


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
            for t in _visible_tools(conn):
                tools.append(types.Tool(
                    name=f"{conn.namespace}__{t.name}",
                    description=(t.description or "")[:1024],
                    inputSchema=_schema(t),
                ))
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict):
        arguments = arguments or {}
        if name == "addons_list_servers":
            rows = [{
                "id": c.id,
                "namespace": c.namespace,
                "status": c.status,
                "tools": len(_visible_tools(c)),
                "display_name": c.server.get("display_name") or c.namespace,
            } for c in _visible()]
            return _text(rows)
        if name == "addons_list_tools":
            rows = [{
                "server": c.namespace,
                "tool": t.name,
                "description": (t.description or "")[:200],
                "destructive": tool_is_destructive(c.namespace, t),
            } for c in _visible() for t in _visible_tools(c)]
            return _text(rows)
        if name == "addons_search_tools":
            q = str(arguments.get("query") or "").lower()
            rows = [{
                "server": c.namespace,
                "tool": f"{c.namespace}__{t.name}",
                "description": (t.description or "")[:200],
                "destructive": tool_is_destructive(c.namespace, t),
            } for c in _visible() for t in _visible_tools(c)
                if q in t.name.lower() or q in (t.description or "").lower()]
            return _text(rows)

        namespace, sep, tool = name.partition("__")
        if not sep:
            return _error(f"unknown tool '{name}'", "unknown_tool", tool=name)
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None:
            return _error(f"unknown server namespace '{namespace}'",
                          "unknown_server", server=namespace)
        if allowed is not None and conn.namespace not in allowed and conn.id not in allowed:
            return _error(
                f"access denied: server '{namespace}' is not allowed for this key",
                "server_denied", server=namespace)
        if not scoping.tool_allowed(namespace, tool):
            return _error(
                f"access denied: tool '{tool}' is not allowed for this key",
                "tool_denied", server=namespace, tool=tool)
        target = next((t for t in conn.tools if getattr(t, "name", "") == tool),
                      None)
        if target is not None and tool_is_destructive(namespace, target) \
                and not scoping.destructive_allowed():
            return _error(
                f"tool '{tool}' is destructive and this key is not permitted to "
                "call destructive tools",
                "destructive_denied", server=namespace, tool=tool)
        try:
            result = await manager.call_tool(conn.id, tool, arguments)
        except Exception as e:
            return _error(f"upstream call failed: {e}", "upstream_error",
                          server=namespace, tool=tool)
        content = list(getattr(result, "content", []) or [])
        if getattr(result, "isError", False) and not content:
            return _error("upstream returned an error", "upstream_error",
                          server=namespace, tool=tool)
        if getattr(result, "isError", False):
            return types.CallToolResult(
                content=content,
                structuredContent=getattr(result, "structuredContent", None),
                isError=True)
        return content or _text("")

    @server.list_resources()
    async def list_resources():
        out = []
        for conn in _visible():
            for r in (getattr(conn, "resources", None) or []):
                try:
                    uri = _encode_resource_uri(conn.namespace, r.uri)
                except Exception:
                    continue
                out.append(types.Resource(
                    uri=uri,
                    name=f"{conn.namespace}: {getattr(r, 'name', '') or r.uri}",
                    description=getattr(r, "description", None),
                    mimeType=getattr(r, "mimeType", None),
                ))
        return out

    @server.read_resource()
    async def read_resource(uri):
        try:
            namespace, original = _decode_resource_uri(uri)
        except Exception:
            return [ReadResourceContents(content="invalid farm resource uri",
                                         mime_type="text/plain")]
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None:
            return [ReadResourceContents(
                content=f"unknown server namespace '{namespace}'",
                mime_type="text/plain")]
        if not _server_allowed(conn, allowed):
            return [ReadResourceContents(
                content=f"access denied: server '{namespace}' is not allowed "
                        "for this key",
                mime_type="text/plain")]
        try:
            result = await manager.read_resource(conn.id, AnyUrl(original))
        except Exception as e:
            return [ReadResourceContents(
                content=f"upstream read failed: {e}", mime_type="text/plain")]
        out = []
        for c in list(getattr(result, "contents", []) or []):
            if isinstance(c, types.TextResourceContents):
                out.append(ReadResourceContents(
                    content=c.text or "",
                    mime_type=getattr(c, "mimeType", None)))
            elif isinstance(c, types.BlobResourceContents):
                try:
                    data = base64.b64decode(c.blob or "")
                except Exception:
                    data = b""
                out.append(ReadResourceContents(
                    content=data,
                    mime_type=getattr(c, "mimeType", None)))
        return out or [ReadResourceContents(content="", mime_type="text/plain")]

    @server.list_prompts()
    async def list_prompts():
        out = []
        for conn in _visible():
            for p in (getattr(conn, "prompts", None) or []):
                args = []
                for a in (getattr(p, "arguments", None) or []):
                    args.append(types.PromptArgument(
                        name=getattr(a, "name", ""),
                        description=getattr(a, "description", None),
                        required=bool(getattr(a, "required", False))))
                out.append(types.Prompt(
                    name=f"{conn.namespace}__{getattr(p, 'name', '')}",
                    description=getattr(p, "description", None),
                    arguments=args or None,
                ))
        return out

    @server.get_prompt()
    async def get_prompt(name, arguments):
        namespace, sep, prompt = name.partition("__")
        if not sep:
            return types.GetPromptResult(description="unknown prompt",
                                         messages=[])
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None or not _server_allowed(conn, allowed):
            return types.GetPromptResult(
                description=f"prompt '{name}' is not available", messages=[])
        try:
            return await manager.get_prompt(conn.id, prompt, arguments or {})
        except Exception as e:
            return types.GetPromptResult(
                description=f"upstream get_prompt failed: {e}", messages=[])

    return server
