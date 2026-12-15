"""Slow dashboard probes must leave the event loop free to serve other requests."""
import asyncio
import io
import json
import threading

from fastapi import FastAPI
import httpx
import pytest

import access
import routes.readiness as readiness_routes
import routes.swap as swap_routes


def _app(router):
    app = FastAPI()
    app.include_router(router)

    @app.get("/health")
    async def health():
        return {"ok": True}

    return app


@pytest.mark.parametrize("path", [
    "/api/swap/status", "/api/swap/loaded", "/api/readiness",
])
def test_slow_poll_does_not_block_other_requests(monkeypatch, path):
    entered = threading.Event()
    release = threading.Event()

    def slow_status():
        entered.set()
        assert release.wait(5), "test probe was not released"
        return {"running": False}

    def slow_readiness(machine, host):
        slow_status()
        return {"machine": machine["name"], "ready": False}

    monkeypatch.setattr(swap_routes.swap_manager, "status", slow_status)
    monkeypatch.setattr(readiness_routes, "_readiness_for", slow_readiness)
    monkeypatch.setattr(readiness_routes.cfg.machines, "all",
                        lambda: [{"name": "peer"}])
    monkeypatch.setattr(swap_routes.swap_manager, "get_host",
                        lambda: {"name": "peer"})
    monkeypatch.setattr(readiness_routes, "_READINESS_CACHE", {})
    router = readiness_routes.router if path == "/api/readiness" else swap_routes.router

    async def check():
        transport = httpx.ASGITransport(app=_app(router))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # The watchdog lets the broken implementation fail instead of hanging
            watchdog = threading.Timer(2, release.set)
            watchdog.start()
            poll = asyncio.create_task(client.get(path))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                health = await client.get("/health")
                assert health.json() == {"ok": True}
                assert not release.is_set(), "unrelated request waited for the slow probe"
            finally:
                release.set()
                watchdog.cancel()
                response = await poll
            assert response.status_code == 200

    asyncio.run(check())


def test_loaded_poll_preserves_each_callers_model_grants(monkeypatch):
    def status():
        assert access.raw_key_record() is not None
        return {"running": True, "host": "local", "port": 8080}

    payload = {"data": [{"id": mid, "status": {"value": "loaded"}}
                        for mid in ("alpha", "beta")]}

    def models(*args, **kwargs):
        assert access.raw_key_record() is not None
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(swap_routes.swap_manager, "status", status)
    monkeypatch.setattr(swap_routes.cfg.machines, "require", lambda name: {"name": name})
    monkeypatch.setattr(swap_routes.local_node, "is_local", lambda machine: True)
    monkeypatch.setattr(swap_routes.load_balance, "collapse", lambda ids: ids)
    monkeypatch.setattr(access, "gate_open", lambda: False)
    monkeypatch.setattr(access, "admin_sees_everything", lambda: False)
    monkeypatch.setattr("urllib.request.urlopen", models)

    async def check():
        transport = httpx.ASGITransport(app=_app(swap_routes.router))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def loaded_for(model):
                token = access._raw_key_record.set({"name": model, "models": {model}})
                try:
                    response = await client.get("/api/swap/loaded")
                    assert response.status_code == 200
                    assert response.json()["loaded"] == [model]
                finally:
                    access._raw_key_record.reset(token)

            await asyncio.gather(loaded_for("alpha"), loaded_for("beta"))

    asyncio.run(check())


def test_unreachable_peer_skips_more_remote_probes(monkeypatch):
    monkeypatch.setattr(readiness_routes.local_node, "is_local", lambda machine: False)
    monkeypatch.setattr(readiness_routes, "_ensure_agent_ready",
                        lambda machine: (None, "peer agent unreachable"))

    def unexpected(*args, **kwargs):
        pytest.fail("a failed agent check must skip further remote probes")

    monkeypatch.setattr("swap_installer.detect_on", unexpected)
    monkeypatch.setattr(readiness_routes.agent_client, "health", unexpected)
    monkeypatch.setattr(readiness_routes.agent_client, "install_verify", unexpected)
    result = readiness_routes._readiness_for({"name": "peer", "agent_tls": True}, "peer")
    assert result["ready"] is False
    assert result["agent"]["error"] == "peer agent unreachable"
    assert result["llama_swap"]["required"] is True
    assert result["llama_cpp"]["installed"] is False
