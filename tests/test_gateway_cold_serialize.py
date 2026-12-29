"""Gateway cold-load serialization: cold starts of the SAME model wait for
one load; different models load in parallel; warm models never wait.
"""
import asyncio
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import swap_gateway as gw


class _FakeClient:
    def __init__(self, ready=(), status=200, fail_probe=False):
        self.ready = set(ready)
        self.status = status
        self.fail_probe = fail_probe
        self.active = 0
        self.max_active = 0
        self.calls = 0

    async def get(self, path, timeout=None):
        if self.fail_probe:
            raise RuntimeError("probe down")
        running = [{"model": m, "state": "ready"} for m in self.ready]
        return types.SimpleNamespace(
            status_code=200, json=lambda: {"running": running})

    async def send(self, req, stream=True):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)
        finally:
            self.active -= 1
        self.calls += 1
        self.ready.add(getattr(req, "key", "m1"))
        return types.SimpleNamespace(status_code=self.status)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    gw._warm_cache.clear()
    gw._cold_locks.clear()
    yield
    gw._warm_cache.clear()


def _race(fake, n=4, key="m1"):
    async def run():
        return await asyncio.gather(
            *[gw._cold_send(object(), key) for _ in range(n)])
    return asyncio.run(run())


def test_cold_starts_serialize(monkeypatch):
    fake = _FakeClient()
    monkeypatch.setattr(gw, "client", fake)
    _race(fake, n=4)
    assert fake.calls == 4
    assert fake.max_active == 1


def test_warm_models_do_not_wait(monkeypatch):
    fake = _FakeClient(ready={"m1"})
    monkeypatch.setattr(gw, "client", fake)
    _race(fake, n=4)
    assert fake.calls == 4
    assert fake.max_active == 4


def test_5xx_not_cached_warm(monkeypatch):
    fake = _FakeClient(status=503)
    monkeypatch.setattr(gw, "client", fake)
    asyncio.run(gw._cold_send(object(), "m1"))
    assert "m1" not in gw._warm_cache


def test_probe_failure_bypasses_serialization(monkeypatch):
    fake = _FakeClient(fail_probe=True)
    monkeypatch.setattr(gw, "client", fake)
    assert asyncio.run(gw._is_warm("m1")) is True


def test_different_models_cold_load_in_parallel(monkeypatch):
    fake = _FakeClient()
    monkeypatch.setattr(gw, "client", fake)

    async def run():
        reqs = [types.SimpleNamespace(key=k) for k in ("m1", "m2", "m3")]
        return await asyncio.gather(*[gw._cold_send(r, r.key) for r in reqs])
    asyncio.run(run())
    assert fake.calls == 3
    assert fake.max_active == 3
