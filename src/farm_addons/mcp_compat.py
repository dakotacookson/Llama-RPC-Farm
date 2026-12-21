"""Run the Farm Addons MCP code on the mcp SDK 1.x and 2.x.

2.x renamed model fields to snake_case (camelCase stays the JSON alias and
is still accepted by constructors) and replaced the lowlevel Server's
decorators with on_* handlers that take (ctx, params) and return full
result objects. Everything that reads an mcp object or builds the server
goes through here, so the rest of the addon code stays version-neutral.
"""
import base64
import re

from mcp import types

_MISSING = object()


def field(obj, name: str, default=None):
    """An mcp model field by its camelCase name, on either SDK version."""
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    v = getattr(obj, snake, _MISSING)
    if v is _MISSING:
        v = getattr(obj, name, _MISSING)
    return default if v is _MISSING else v


def _call_result(r):
    """A 1.x-style call_tool return (content list or CallToolResult) as a CallToolResult."""
    if isinstance(r, types.CallToolResult):
        return r
    if isinstance(r, (list, tuple)):
        return types.CallToolResult(content=list(r), isError=False)
    return types.CallToolResult(content=[types.TextContent(type="text", text=str(r))], isError=False)


def _read_result(uri, items):
    """1.x ReadResourceContents items as a ReadResourceResult."""
    out = []
    for it in items or []:
        mime = getattr(it, "mime_type", None)
        content = getattr(it, "content", "")
        if isinstance(content, (bytes, bytearray)):
            out.append(types.BlobResourceContents(uri=str(uri), mimeType=mime,
                                                  blob=base64.b64encode(bytes(content)).decode()))
        else:
            out.append(types.TextResourceContents(uri=str(uri), mimeType=mime, text=str(content)))
    return types.ReadResourceResult(contents=out)


def build(Server, name, version, instructions, *, list_tools, call_tool, list_resources,
          read_resource, list_prompts, get_prompt):
    """A lowlevel Server with these 1.x-style handlers, on either SDK version."""
    if hasattr(Server, "list_tools"):  # 1.x: decorators
        server = Server(name, version=version, instructions=instructions)
        server.list_tools()(list_tools)
        server.call_tool()(call_tool)
        server.list_resources()(list_resources)
        server.read_resource()(read_resource)
        server.list_prompts()(list_prompts)
        server.get_prompt()(get_prompt)
        return server

    async def on_list_tools(ctx, params):
        return types.ListToolsResult(tools=await list_tools())

    async def on_call_tool(ctx, params):
        return _call_result(await call_tool(params.name, params.arguments or {}))

    async def on_list_resources(ctx, params):
        return types.ListResourcesResult(resources=await list_resources())

    async def on_read_resource(ctx, params):
        return _read_result(params.uri, await read_resource(params.uri))

    async def on_list_prompts(ctx, params):
        return types.ListPromptsResult(prompts=await list_prompts())

    async def on_get_prompt(ctx, params):
        return await get_prompt(params.name, params.arguments or {})

    return Server(name, version=version, instructions=instructions,
                  on_list_tools=on_list_tools, on_call_tool=on_call_tool,
                  on_list_resources=on_list_resources, on_read_resource=on_read_resource,
                  on_list_prompts=on_list_prompts, on_get_prompt=on_get_prompt)


async def dispatch(server, request):
    """Run one request through a built server's handler and return its result object (tests, in-process callers)."""
    handlers = getattr(server, "request_handlers", None)
    if handlers is not None:  # 1.x: keyed by request class, result wrapped in ServerResult
        r = await handlers[type(request)](request)
        return getattr(r, "root", r)
    entry = server.get_request_handler(request.method)
    params = getattr(request, "params", None)
    if params is None:
        params = entry.params_type()
    return await entry.handler(None, params)
