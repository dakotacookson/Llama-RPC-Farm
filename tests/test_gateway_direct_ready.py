"""Gateway direct route for READY models + stuck-stop watchdog.

llama-swap serializes loads/stops across groups, so a ready model in one
group waited while another group loaded. The gateway now sends requests for
ready, no-TTL models straight to the model's own server, drains busy models
before a load that would stop them, and ends a model's scripts when its stop
hangs.
"""
import asyncio
import os
import subprocess
import sys
import time
import types

import httpx
import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import swap_gateway as gw

SWAP_YAML = """
models:
  a1: {cmd: x}
  a2: {cmd: x}
  b1: {cmd: x}
  p1: {cmd: x}
  loose1: {cmd: x}
  loose2: {cmd: x}
groups:
  ga:
    swap: true
    exclusive: false
    members: [a1, a2]
  gb:
    swap: false
    exclusive: false
    members: [b1]
  gp:
    swap: false
    exclusive: false
    persistent: true
    members: [p1]
"""


class _Swap:
    """Fake llama-swap client: /running + send."""
    def __init__(self, running=()):
        self.running = list(running)
        self.sent = []
        self.gate = None

    async def get(self, path, timeout=None):
        return types.SimpleNamespace(
            status_code=200, json=lambda: {"running": self.running})

    def build_request(self, method, path, **kw):
        return httpx.Request(method, "http://127.0.0.1:8080" + path, **kw)

    async def send(self, req, stream=True):
        if self.gate is not None:
            await self.gate.wait()
        self.sent.append(str(req.url))
        return httpx.Response(200, json={"via": "swap"}, request=req)


def _row(model, proxy="http://10.9.9.9:5000", ttl=0, state="ready"):
    return {"model": model, "state": state, "proxy": proxy, "ttl": ttl}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(SWAP_YAML)
    monkeypatch.setattr(gw, "_SWAP_CONFIG", str(cfg))
    monkeypatch.setattr(gw, "_DIRECT_ON", True)
    gw._swap_cfg_cache.update(mtime=None, cfg=None)
    for d in (gw._warm_cache, gw._ready_info, gw._states, gw._inflight,
              gw._stopping_since):
        d.clear()
    gw._draining.clear()
    gw._ready_ts = 0.0
    gw._cold_load_lock = asyncio.Lock()
    yield


def _direct(monkeypatch, handler):
    seen = []

    def h(req):
        seen.append(req)
        return handler(req)
    monkeypatch.setattr(gw, "direct_client",
                        httpx.AsyncClient(transport=httpx.MockTransport(h)))
    return seen


def _req(model="a1", path="/v1/chat/completions"):
    return httpx.Request(
        "POST", "http://127.0.0.1:8080" + path,
        headers={"authorization": "Bearer up-key", "host": "127.0.0.1:8080"},
        content=b'{"model":"%s"}' % model.encode())


# ---- victims ---------------------------------------------------------------

def test_victims_swap_group_only_same_group():
    assert gw._swap_victims("a1") == {"a2"}
    assert gw._swap_victims("b1") == set()   # swap:false, not exclusive
    assert gw._swap_victims("p1") == set()


def test_victims_ungrouped_default_is_swap_and_exclusive():
    v = gw._swap_victims("loose1")
    assert "loose2" in v and "a1" in v and "b1" in v
    assert "p1" not in v       # persistent group survives exclusive loads
    assert "loose1" not in v


def test_victims_none_when_config_unreadable(monkeypatch):
    monkeypatch.setattr(gw, "_SWAP_CONFIG", "/nonexistent/x.yaml")
    gw._swap_cfg_cache.update(mtime=None, cfg=None)
    assert gw._swap_victims("a1") is None


# ---- direct route ----------------------------------------------------------

def test_ready_model_goes_direct(monkeypatch):
    swap = _Swap([_row("a1", "http://10.9.9.9:5000")])
    monkeypatch.setattr(gw, "client", swap)
    seen = _direct(monkeypatch, lambda r: httpx.Response(200, json={"ok": 1}))

    async def run():
        resp = await gw._cold_send(_req(), "a1")
        assert gw._inflight.get("a1") == 1
        await resp.aread()
        await resp.aclose()     # the proxy closes every response it relays
        return resp
    resp = asyncio.run(run())
    assert resp.status_code == 200
    assert swap.sent == []
    assert str(seen[0].url) == "http://10.9.9.9:5000/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer up-key"
    assert seen[0].headers["host"] == "10.9.9.9:5000"
    assert seen[0].content == b'{"model":"a1"}'
    assert "a1" not in gw._inflight   # released on close


def test_streamed_body_read_to_end_releases_inflight(monkeypatch):
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)

    async def chunks():
        yield b"data: 1\n\n"
        yield b"data: [DONE]\n\n"
    _direct(monkeypatch, lambda r: httpx.Response(200, content=chunks()))

    async def run():
        resp = await gw._cold_send(_req(), "a1")
        assert gw._inflight.get("a1") == 1
        async for _ in resp.aiter_bytes():
            pass
    asyncio.run(run())
    assert "a1" not in gw._inflight


def test_dropped_unclosed_response_releases_inflight(monkeypatch):
    """Client hung up: Starlette (ASGI >= 2.4) skips the background close."""
    import gc
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)

    async def chunks():
        yield b"data: 1\n\n"
    _direct(monkeypatch, lambda r: httpx.Response(200, content=chunks()))

    async def run():
        resp = await gw._cold_send(_req(), "a1")
        assert gw._inflight.get("a1") == 1
        del resp
        gc.collect()
    asyncio.run(run())
    assert "a1" not in gw._inflight


def test_ttl_model_stays_on_llama_swap(monkeypatch):
    swap = _Swap([_row("a1", ttl=300)])
    monkeypatch.setattr(gw, "client", swap)
    seen = _direct(monkeypatch, lambda r: httpx.Response(200))
    asyncio.run(gw._cold_send(_req(), "a1"))
    assert seen == [] and len(swap.sent) == 1


def test_direct_off_switch(monkeypatch):
    monkeypatch.setattr(gw, "_DIRECT_ON", False)
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)
    seen = _direct(monkeypatch, lambda r: httpx.Response(200))
    asyncio.run(gw._cold_send(_req(), "a1"))
    assert seen == [] and len(swap.sent) == 1


def test_unreadable_swap_config_disables_direct(monkeypatch):
    monkeypatch.setattr(gw, "_SWAP_CONFIG", "/nonexistent/x.yaml")
    gw._swap_cfg_cache.update(mtime=None, cfg=None)
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)
    seen = _direct(monkeypatch, lambda r: httpx.Response(200))
    asyncio.run(gw._cold_send(_req(), "a1"))
    assert seen == [] and len(swap.sent) == 1


def test_connect_failure_falls_back_to_llama_swap(monkeypatch):
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)

    def boom(req):
        raise httpx.ConnectError("refused", request=req)
    _direct(monkeypatch, boom)
    resp = asyncio.run(gw._cold_send(_req(), "a1"))
    assert resp.status_code == 200 and len(swap.sent) == 1
    assert "a1" not in gw._inflight


def test_draining_model_goes_via_llama_swap(monkeypatch):
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)
    seen = _direct(monkeypatch, lambda r: httpx.Response(200))
    gw._draining.add("a1")
    asyncio.run(gw._cold_send(_req(), "a1"))
    assert seen == [] and len(swap.sent) == 1


def test_ready_model_not_blocked_by_cold_load(monkeypatch):
    """The 2026-12-28 bug: b1 ready, a2 loading -> b1 must not wait."""
    swap = _Swap([_row("b1", "http://10.9.9.8:5001")])
    swap.gate = asyncio.Event()     # the cold load hangs until released
    monkeypatch.setattr(gw, "client", swap)
    _direct(monkeypatch, lambda r: httpx.Response(200, json={"ok": 1}))

    async def run():
        cold = asyncio.create_task(gw._cold_send(_req("a2"), "a2"))
        await asyncio.sleep(0.05)
        warm = await asyncio.wait_for(gw._cold_send(_req("b1"), "b1"), 1)
        assert warm.status_code == 200 and not cold.done()
        await warm.aread()
        swap.gate.set()
        await cold
    asyncio.run(run())


def test_cold_load_waits_for_busy_victim(monkeypatch):
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)
    _direct(monkeypatch, lambda r: httpx.Response(200, json={"ok": 1}))

    async def run():
        busy = await gw._cold_send(_req("a1"), "a1")   # direct, in flight
        assert gw._inflight.get("a1") == 1
        cold = asyncio.create_task(gw._cold_send(_req("a2"), "a2"))
        await asyncio.sleep(0.4)
        assert not cold.done() and swap.sent == []     # draining a1
        assert "a1" in gw._draining
        await busy.aclose()
        resp = await asyncio.wait_for(cold, 2)
        assert resp.status_code == 200 and len(swap.sent) == 1
        assert "a1" not in gw._draining
        assert "a1" not in gw._ready_info               # now likely stopped
    asyncio.run(run())


def test_cold_load_without_victims_does_not_wait(monkeypatch):
    swap = _Swap([_row("a1")])
    monkeypatch.setattr(gw, "client", swap)
    _direct(monkeypatch, lambda r: httpx.Response(200))

    async def run():
        busy = await gw._cold_send(_req("a1"), "a1")
        resp = await asyncio.wait_for(gw._cold_send(_req("b1"), "b1"), 1)
        assert resp.status_code == 200
        await busy.aclose()
    asyncio.run(run())


def test_drain_is_bounded(monkeypatch):
    monkeypatch.setattr(gw, "_DRAIN_MAX_S", 0.3)
    gw._inflight["a1"] = 1
    t = time.monotonic()
    asyncio.run(gw._drain({"a1"}))
    assert time.monotonic() - t < 2


# ---- stuck-stop watchdog ---------------------------------------------------

@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_script_pid_match_is_exact(tmp_path):
    s1 = tmp_path / "start-m.sh"
    s2 = tmp_path / "start-m--DAD.sh"
    for s in (s1, s2):
        s.write_text("sleep 30\n")
    p1 = subprocess.Popen(["bash", str(s1)])
    p2 = subprocess.Popen(["bash", str(s2)])
    try:
        time.sleep(0.2)
        assert gw._model_script_pids("m") == [p1.pid]
        assert gw._model_script_pids("m--DAD") == [p2.pid]
        assert gw._model_script_pids("x") == []
    finally:
        p1.kill(); p2.kill(); p1.wait(); p2.wait()


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_stuck_stop_ends_scripts_after_window(tmp_path, monkeypatch):
    s = tmp_path / "stop-hung.sh"
    s.write_text("trap '' TERM; sleep 30\n")    # ignores SIGTERM
    p = subprocess.Popen(["bash", str(s)])
    swap = _Swap([_row("hung", state="stopping")])
    monkeypatch.setattr(gw, "client", swap)
    monkeypatch.setattr(gw, "_STUCK_STOP_S", 0.2)
    real_end = gw._end_pids
    monkeypatch.setattr(gw, "_end_pids",
                        lambda pids: real_end(pids, grace_s=0.3))
    try:
        time.sleep(0.2)
        asyncio.run(gw._check_stuck_stops())     # first sighting only
        assert p.poll() is None
        time.sleep(0.3)
        asyncio.run(gw._check_stuck_stops())
        p.wait(timeout=5)                         # SIGKILL after grace
        assert gw.stuck_stop_events[-1]["model"] == "hung"
        assert gw.stuck_stop_events[-1]["pids"] == [p.pid]
    finally:
        if p.poll() is None:
            p.kill(); p.wait()


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="watchdog needs /proc")
def test_stuck_stop_waits_while_direct_inflight(monkeypatch):
    swap = _Swap([_row("busy", state="stopping")])
    monkeypatch.setattr(gw, "client", swap)
    monkeypatch.setattr(gw, "_STUCK_STOP_S", 0.0001)
    called = []
    monkeypatch.setattr(gw, "_model_script_pids",
                        lambda m: called.append(m) or [])
    gw._inflight["busy"] = 1
    asyncio.run(gw._check_stuck_stops())
    time.sleep(0.01)
    asyncio.run(gw._check_stuck_stops())
    assert called == []


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="watchdog needs /proc")
def test_stuck_stop_clears_when_model_leaves_stopping(monkeypatch):
    swap = _Swap([_row("m", state="stopping")])
    monkeypatch.setattr(gw, "client", swap)
    asyncio.run(gw._check_stuck_stops())
    assert "m" in gw._stopping_since
    swap.running = []
    asyncio.run(gw._check_stuck_stops())
    assert "m" not in gw._stopping_since
