"""Upstream MCP connection actor.

Each upstream server is owned by ONE long-lived asyncio task. anyio task
groups (stdio / Streamable HTTP / SSE transports + ClientSession) must be
entered, used, and exited in the same task, so all operations for a server
are serialized through that task's command queue. Callers (web requests,
health loop, aggregator) only submit commands and await results.
"""
import asyncio
import os
from contextlib import AsyncExitStack

from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
try:  # mcp 2.x
    from mcp.client.streamable_http import streamable_http_client as _streamable_http
except ImportError:  # mcp 1.x
    from mcp.client.streamable_http import streamablehttp_client as _streamable_http


# Environment variables safe to forward to a spawned MCP server. Everything
# else (FARM_SECRET_KEY, HF_TOKEN_ENC, agent tokens, access keys, ...) stays
# in the farm process and is NEVER visible to third-party server code.
_ENV_ALLOW_EXACT = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE",
    "TMPDIR", "TMP", "TEMP", "PWD", "TERM", "TZ", "HOSTNAME",
    # Windows essentials
    "SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    # proxy config (needed for servers that fetch through a proxy)
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
}
_ENV_ALLOW_PREFIX = ("LC_", "XDG_")


def sanitized_env(declared=None) -> dict:
    """Minimal environment for a spawned server: a safe base allowlist plus
    explicitly configured/declared values only."""
    out = {}
    for key, val in os.environ.items():
        if key in _ENV_ALLOW_EXACT or any(
                key.startswith(p) for p in _ENV_ALLOW_PREFIX):
            out[key] = val
    try:
        from . import config
        extra = set(config.env_allowlist())
    except Exception:
        extra = set()
    for key in extra:
        if key in os.environ:
            out[key] = os.environ[key]
    for key, val in (declared or {}).items():
        if key:
            out[str(key)] = "" if val is None else str(val)
    # A server always needs a PATH; fall back to a sane default.
    out.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return out



class UpstreamConnection:
    def __init__(self, server, launch, env, errlog=None):
        self.server = server
        self.launch = launch
        self.env = env or {}
        self.errlog = errlog
        self.tools = []
        self.resources = []
        self.prompts = []
        self.instructions = ""
        self.status = "starting"
        self.error = ""
        self._queue = asyncio.Queue()
        self._ready = asyncio.Event()
        self._task = None
        self._inflight = 0   # requests queued or running on this connection

    @property
    def busy(self):
        """True while a request is queued or running. Requests run one at a time, so a
        health check sent now would wait behind a long tool call."""
        return self._inflight > 0

    @property
    def alive(self):
        """The connection task is still running (the server process did not exit)."""
        return self._task is not None and not self._task.done()

    @property
    def id(self):
        return str(self.server.get("id") or "")

    @property
    def namespace(self):
        return str(self.server.get("namespace") or self.id or "server")

    async def start(self):
        self._task = asyncio.create_task(
            self._run(), name=f"mcp:{self.namespace}")
        await self._ready.wait()
        if self.status != "connected":
            raise RuntimeError(self.error or "failed to start")

    def _build_transport(self, stack):
        transport = (self.launch.get("transport") or "stdio").lower()
        if transport in ("http", "streamable-http", "streamable_http"):
            return stack.enter_async_context(
                _streamable_http(self.launch["url"]))
        if transport == "sse":
            return stack.enter_async_context(sse_client(self.launch["url"]))
        args = list(self.launch.get("args") or [])
        runtime = (self.server.get("runtime") or "").lower()
        if runtime == "docker" and self.env:
            injected = []
            for k in self.env:
                injected += ["-e", k]
            if "--rm" in args:
                idx = args.index("--rm") + 1
                args = args[:idx] + injected + args[idx:]
            else:
                args = args[:1] + injected + args[1:]
        params = StdioServerParameters(
            command=self.launch["command"],
            args=[str(a) for a in args],
            env=sanitized_env(self.env),
            cwd=self.launch.get("cwd") or None,
        )
        if self.errlog:
            return stack.enter_async_context(
                stdio_client(params, errlog=self.errlog))
        return stack.enter_async_context(stdio_client(params))

    async def _run(self):
        try:
            async with AsyncExitStack() as stack:
                streams = await self._build_transport(stack)
                read, write = streams[0], streams[1]  # 1.x HTTP also yields a session-id getter
                session = await stack.enter_async_context(
                    ClientSession(read, write))
                init = await session.initialize()
                try:
                    self.instructions = str(
                        getattr(init, "instructions", "") or "")[:8000]
                except Exception:
                    self.instructions = ""
                self.tools = list((await session.list_tools()).tools or [])
                self.resources, self.prompts = await self._load_extras(session)
                self.status = "connected"
                self.error = ""
                self._ready.set()
                while True:
                    op, args, fut = await self._queue.get()
                    if op == "close":
                        if not fut.done():
                            fut.set_result(True)
                        break
                    try:
                        if op == "refresh":
                            self.tools = list(
                                (await session.list_tools()).tools or [])
                            self.resources, self.prompts = \
                                await self._load_extras(session)
                            fut.set_result(self.tools)
                        elif op == "call_tool":
                            fut.set_result(
                                await session.call_tool(args[0], args[1]))
                        elif op == "read_resource":
                            fut.set_result(
                                await session.read_resource(args[0]))
                        elif op == "get_prompt":
                            fut.set_result(
                                await session.get_prompt(args[0], args[1]))
                        else:
                            fut.set_exception(
                                RuntimeError(f"unknown op {op}"))
                    except Exception as e:
                        if not fut.done():
                            fut.set_exception(e)
        except asyncio.CancelledError:
            self.status = "stopped"
            self._ready.set()
        except Exception as e:
            self.status = "error"
            self.error = str(e)[:500]
            self._ready.set()
        finally:
            self._ready.set()
            while not self._queue.empty():
                _op, _args, fut = self._queue.get_nowait()
                if not fut.done():
                    fut.set_exception(
                        RuntimeError(self.error or "connection closed"))
            if self.errlog:
                try:
                    self.errlog.close()
                except Exception:
                    pass

    async def _load_extras(self, session):
        resources, prompts = [], []
        try:
            resources = list((await session.list_resources()).resources or [])
        except Exception:
            resources = []
        try:
            prompts = list((await session.list_prompts()).prompts or [])
        except Exception:
            prompts = []
        return resources, prompts

    async def _request(self, op, *args):
        if self.status != "connected":
            raise RuntimeError(self.error or f"not connected ({self.status})")
        fut = asyncio.get_running_loop().create_future()
        self._inflight += 1
        try:
            await self._queue.put((op, args, fut))
            return await fut
        finally:
            self._inflight -= 1

    async def refresh_tools(self):
        return await self._request("refresh")

    async def call_tool(self, name, arguments):
        return await self._request("call_tool", name, arguments)

    async def read_resource(self, uri):
        return await self._request("read_resource", uri)

    async def get_prompt(self, name, arguments):
        return await self._request("get_prompt", name, arguments)

    async def close(self):
        if self._task is None:
            return
        try:
            fut = asyncio.get_running_loop().create_future()
            await asyncio.wait_for(self._queue.put(("close", (), fut)), 5)
            await asyncio.wait_for(fut, 5)
        except Exception:
            pass
        try:
            await asyncio.wait_for(self._task, 5)
        except Exception:
            self._task.cancel()
        self._task = None
