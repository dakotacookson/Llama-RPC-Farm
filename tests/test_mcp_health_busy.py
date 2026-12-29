"""MCP health check vs long tool calls.

Requests on one upstream connection run one at a time. A health-check refresh
sent during a long tool call queued behind it, timed out after 10 s and marked
the server "error" for good (every later call failed with "not connected").
"""
import asyncio

import pytest

from src.farm_addons import manager as manager_mod
from src.farm_addons.manager import Manager
from src.farm_addons.upstream import UpstreamConnection


class _Session:
    """Stands in for ClientSession: call_tool can be made slow."""

    def __init__(self, call_seconds=0.0):
        self.call_seconds = call_seconds
        self.refreshes = 0

    async def call_tool(self, name, args):
        await asyncio.sleep(self.call_seconds)
        return {"ok": name}

    async def list_tools(self):
        self.refreshes += 1
        return type("T", (), {"tools": ["t"]})()


def _conn_with_fake_session(session):
    """An UpstreamConnection whose actor loop runs against a fake session."""
    conn = UpstreamConnection({"id": "s1", "namespace": "s1"}, {"transport": "stdio"}, {})

    async def run():
        conn.status = "connected"
        conn._ready.set()
        while True:
            op, args, fut = await conn._queue.get()
            if op == "close":
                fut.set_result(True)
                break
            try:
                if op == "call_tool":
                    fut.set_result(await session.call_tool(*args))
                elif op == "refresh":
                    conn.tools = list((await session.list_tools()).tools)
                    fut.set_result(conn.tools)
            except Exception as e:  # noqa: BLE001
                if not fut.done():
                    fut.set_exception(e)

    conn._run = run
    return conn


@pytest.fixture
def fast_health(monkeypatch):
    monkeypatch.setattr(manager_mod, "HEALTH_TIMEOUT", 0.2)


def test_long_call_survives_health_check(fast_health):
    async def go():
        session = _Session(call_seconds=0.6)          # longer than the health timeout
        conn = _conn_with_fake_session(session)
        await conn.start()
        m = Manager()
        m._connections["s1"] = conn
        call = asyncio.create_task(conn.call_tool("slow", {}))
        await asyncio.sleep(0.05)
        assert conn.busy
        await m._health_check("s1", conn)             # used to time out and mark "error"
        assert conn.status == "connected"
        assert await call == {"ok": "slow"}
        assert not conn.busy
        assert await conn.call_tool("next", {}) == {"ok": "next"}   # still usable
        await m._health_check("s1", conn)             # idle: a normal refresh runs
        assert session.refreshes == 1 and conn.status == "connected"
    asyncio.run(go())


def test_idle_timeout_still_marks_error(fast_health):
    async def go():
        conn = _conn_with_fake_session(_Session())

        async def hang():
            await asyncio.sleep(5)

        conn.refresh_tools = hang                      # a genuinely stuck server
        await conn.start()
        m = Manager()
        m._connections["s1"] = conn
        await m._health_check("s1", conn)
        assert conn.status == "error"
        assert "timed out" in conn.error
    asyncio.run(go())


def test_errored_server_is_reconnected(monkeypatch):
    async def go():
        conn = _conn_with_fake_session(_Session())
        await conn.start()
        conn.status, conn.error = "error", ""
        m = Manager()
        m._connections["s1"] = conn
        seen = []

        async def fake_connect(server):
            seen.append(server["id"])
            return True

        monkeypatch.setattr(manager_mod.config, "get_server",
                            lambda sid: {"id": sid, "enabled": True})
        monkeypatch.setattr(m, "_safe_connect", fake_connect)
        await m._health_check("s1", conn)
        assert seen == ["s1"]
    asyncio.run(go())


def test_disabled_errored_server_is_left_alone(monkeypatch):
    async def go():
        conn = _conn_with_fake_session(_Session())
        await conn.start()
        conn.status = "error"
        m = Manager()
        seen = []

        async def fake_connect(server):
            seen.append(server)

        monkeypatch.setattr(manager_mod.config, "get_server",
                            lambda sid: {"id": sid, "enabled": False})
        monkeypatch.setattr(m, "_safe_connect", fake_connect)
        await m._health_check("s1", conn)
        assert seen == []
    asyncio.run(go())


def test_busy_counter_released_on_error():
    async def go():
        class Boom(_Session):
            async def call_tool(self, name, args):
                raise RuntimeError("tool failed")

        conn = _conn_with_fake_session(Boom())
        await conn.start()
        with pytest.raises(RuntimeError):
            await conn.call_tool("x", {})
        assert not conn.busy
    asyncio.run(go())
