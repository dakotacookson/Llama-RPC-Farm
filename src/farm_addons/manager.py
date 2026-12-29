"""MCP upstream lifecycle manager.

All MCP client sessions are owned by ONE dedicated asyncio loop running in
a background thread. anyio task groups (stdio/HTTP transports) must be
entered, used, and exited in the same task context; web requests run in
different tasks, so sessions must not be opened there. Routes submit
coroutines to this loop and await the result.
"""
import asyncio
import os
import threading

from . import config, runtimes, scoping
from .upstream import UpstreamConnection

HEALTH_INTERVAL = 30
HEALTH_TIMEOUT = 10
CONNECT_TIMEOUT = 30


class Manager:
    def __init__(self):
        self._connections = {}
        self.errors = {}
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._health_task = None
        self._started = False

    # ---------------- dedicated owner loop ----------------
    def _ensure_loop(self):
        if self._loop is not None:
            return
        def runner():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._ready.set()
            loop.run_forever()
        self._thread = threading.Thread(target=runner, daemon=True,
                                        name="farm-addons-mcp")
        self._thread.start()
        self._ready.wait(5)

    def _submit(self, coro):
        self._ensure_loop()
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _await(self, coro):
        return await asyncio.wrap_future(self._submit(coro))

    # ---------------- introspection (any thread) ----------------
    def get(self, server_id):
        return self._connections.get(str(server_id))

    def get_by_namespace(self, namespace):
        for conn in self._connections.values():
            if conn.namespace == namespace:
                return conn
        return None

    def connections(self):
        return list(self._connections.values())

    def connections_allowed(self):
        allowed = scoping.allowed_server_ids()
        if allowed is None:
            return self.connections()
        return [c for c in self._connections.values()
                if c.namespace in allowed or c.id in allowed]

    def status_list(self):
        allowed = scoping.allowed_server_ids()
        out = []
        for s in config.servers():
            sid = str(s.get("id") or "")
            conn = self._connections.get(sid)
            out.append({
                "id": sid,
                "namespace": s.get("namespace"),
                "enabled": bool(s.get("enabled", True)),
                "allowed": allowed is None or sid in allowed
                           or (s.get("namespace") in (allowed or [])),
                "status": conn.status if conn else "stopped",
                "error": conn.error if conn else (self.errors.get(sid) or ""),
                "tools": len(conn.tools) if conn else 0,
            })
        return out

    def pending_count(self):
        return len(self.errors)

    # ---------------- async API used by routes/aggregator ----------------
    async def connect(self, server):
        return await self._await(self._connect(server))

    async def disconnect(self, server_id):
        return await self._await(self._disconnect(server_id))

    async def restart(self, server_id):
        return await self._await(self._restart(server_id))

    async def call_tool(self, server_id, tool, arguments):
        return await self._await(self._call_tool(server_id, tool, arguments))

    async def read_resource(self, server_id, uri):
        return await self._await(self._read_resource(server_id, uri))

    async def get_prompt(self, server_id, name, arguments):
        return await self._await(self._get_prompt(server_id, name, arguments))

    async def start_all(self):
        return await self._await(self._start_all())

    async def startup(self):
        if self._started:
            return
        self._started = True
        self._ensure_loop()
        config.ensure_layout()
        await self._await(self._startup_impl())

    async def shutdown(self):
        self._started = False
        try:
            await self._await(self._shutdown_impl())
        except Exception:
            pass
        loop, thread = self._loop, self._thread
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
            if thread is not None:
                thread.join(timeout=5)
        self._loop = None
        self._thread = None
        self._ready.clear()

    # ---------------- implementations (owner loop only) ----------------
    async def _connect(self, server):
        sid = str(server.get("id") or "")
        if not sid:
            raise ValueError("server id required")
        launch = runtimes.resolve_launch(server)
        if not launch.get("ok"):
            self.errors[sid] = launch.get("error") or "launch resolution failed"
            old = self._connections.pop(sid, None)
            if old:
                await old.close()
            raise RuntimeError(self.errors[sid])
        env = config.server_env(server)
        errlog = None
        try:
            logdir = os.path.join(config.logs_dir(), "mcp")
            os.makedirs(logdir, exist_ok=True)
            errlog = open(os.path.join(logdir, f"{sid}.log"), "a",
                          encoding="utf-8", errors="replace")
        except Exception:
            errlog = None
        try:
            conn = UpstreamConnection(server, launch, env, errlog=errlog)
            await asyncio.wait_for(conn.start(), timeout=CONNECT_TIMEOUT)
        except Exception as e:
            if errlog:
                try:
                    errlog.close()
                except Exception:
                    pass
            self.errors[sid] = f"connect failed: {e}"
            raise
        old = self._connections.get(sid)
        if old:
            await old.close()
        self._connections[sid] = conn
        self.errors.pop(sid, None)
        return conn

    async def _disconnect(self, server_id):
        conn = self._connections.pop(str(server_id), None)
        if conn:
            await conn.close()

    async def _restart(self, server_id):
        sid = str(server_id)
        await self._disconnect(sid)
        server = config.get_server(sid)
        if not server:
            raise KeyError(sid)
        return await self._connect(server)

    async def _call_tool(self, server_id, tool, arguments):
        conn = self._connections.get(str(server_id))
        if not conn:
            raise KeyError(server_id)
        return await conn.call_tool(tool, arguments or {})

    async def _read_resource(self, server_id, uri):
        conn = self._connections.get(str(server_id))
        if not conn:
            raise KeyError(server_id)
        return await conn.read_resource(uri)

    async def _get_prompt(self, server_id, name, arguments):
        conn = self._connections.get(str(server_id))
        if not conn:
            raise KeyError(server_id)
        return await conn.get_prompt(name, arguments or {})

    async def _safe_connect(self, server):
        try:
            await self._connect(server)
            return True
        except Exception:
            return False

    async def _start_all(self):
        servers = [s for s in config.servers() if s.get("enabled", True)]
        await asyncio.gather(*(self._safe_connect(s) for s in servers))

    async def _health_loop(self):
        while True:
            try:
                await asyncio.sleep(HEALTH_INTERVAL)
                for sid, conn in list(self._connections.items()):
                    await self._health_check(sid, conn)
                for s in config.servers():
                    sid = str(s.get("id") or "")
                    if s.get("enabled", True) and sid not in self._connections:
                        await self._safe_connect(s)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(5)

    async def _health_check(self, sid, conn):
        """Check one server. A server busy with a tool call is alive by definition: its
        requests run one at a time, so a refresh would queue behind the call and time
        out, which used to mark long-running servers as dead for good. A server in
        error (or whose process exited) is reconnected instead of left dead."""
        if getattr(conn, "busy", False):
            return
        if conn.status != "connected" or not getattr(conn, "alive", True):
            server = config.get_server(sid)
            if server and server.get("enabled", True):
                await self._safe_connect(server)
            return
        try:
            await asyncio.wait_for(conn.refresh_tools(), timeout=HEALTH_TIMEOUT)
            conn.status = "connected"
            conn.error = ""
        except asyncio.TimeoutError:
            if getattr(conn, "busy", False):
                return                  # a call started meanwhile; check again next round
            conn.status = "error"
            conn.error = f"health check timed out after {HEALTH_TIMEOUT}s"
        except Exception as e:
            conn.status = "error"
            conn.error = (str(e) or type(e).__name__)[:300]

    async def _startup_impl(self):
        await self._start_all()
        self._health_task = asyncio.create_task(self._health_loop())

    async def _shutdown_impl(self):
        if self._health_task:
            self._health_task.cancel()
            try:
                await self._health_task
            except Exception:
                pass
            self._health_task = None
        for sid in list(self._connections):
            await self._disconnect(sid)


manager = Manager()
