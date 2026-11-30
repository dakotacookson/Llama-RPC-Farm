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
from mcp.client.streamable_http import streamablehttp_client


class UpstreamConnection:
    def __init__(self, server, launch, env, errlog=None):
        self.server = server
        self.launch = launch
        self.env = env or {}
        self.errlog = errlog
        self.tools = []
        self.status = "starting"
        self.error = ""
        self._queue = asyncio.Queue()
        self._ready = asyncio.Event()
        self._task = None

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
                streamablehttp_client(self.launch["url"]))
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
            env={**os.environ, **self.env},
            cwd=self.launch.get("cwd") or None,
        )
        if self.errlog:
            return stack.enter_async_context(
                stdio_client(params, errlog=self.errlog))
        return stack.enter_async_context(stdio_client(params))

    async def _run(self):
        try:
            async with AsyncExitStack() as stack:
                read, write = await self._build_transport(stack)
                session = await stack.enter_async_context(
                    ClientSession(read, write))
                await session.initialize()
                self.tools = list((await session.list_tools()).tools or [])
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
                            fut.set_result(self.tools)
                        elif op == "call_tool":
                            fut.set_result(
                                await session.call_tool(args[0], args[1]))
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

    async def _request(self, op, *args):
        if self.status != "connected":
            raise RuntimeError(self.error or f"not connected ({self.status})")
        fut = asyncio.get_running_loop().create_future()
        await self._queue.put((op, args, fut))
        return await fut

    async def refresh_tools(self):
        return await self._request("refresh")

    async def call_tool(self, name, arguments):
        return await self._request("call_tool", name, arguments)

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
