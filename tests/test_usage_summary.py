import asyncio
import json
import os

import pytest
from starlette.requests import Request

import usage_summary as us
from routes import assistant

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Resp:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class _Client:
    def __init__(self, router):
        self.router = router
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, params=None):
        self.calls.append((url, headers, params))
        return self.router(url)


def _provider(pid, base, key="sk-secret"):
    return {"id": pid, "name": pid.title(), "base_url": base,
            "api_key": key, "models": ["m"]}


def test_openrouter_reads_key_remaining():
    us.reset_cache()

    def router(url):
        assert url == "https://openrouter.ai/api/v1/key"
        return _Resp(200, {"data": {
            "limit": 20, "limit_remaining": 12.5, "usage": 7.5,
            "is_free_tier": False}})

    client = _Client(router)
    out = asyncio.run(us._openrouter(
        _provider("openrouter", "https://openrouter.ai/api/v1"), client))
    assert out["status"] == "ok"
    assert out["limit_remaining"] == 12.5
    assert out["limit"] == 20
    assert out["usage"] == 7.5
    assert client.calls[0][1]["Authorization"] == "Bearer sk-secret"


def test_openrouter_auth_and_bad_status_are_clean():
    us.reset_cache()
    out = asyncio.run(us._openrouter(
        _provider("openrouter", "https://openrouter.ai/api/v1"),
        _Client(lambda url: _Resp(401, {}))))
    assert out["status"] == "error"
    assert out["reason"] == "auth_rejected"
    assert "sk-secret" not in json.dumps(out)
    out = asyncio.run(us._openrouter(
        _provider("openrouter", "https://openrouter.ai/api/v1"),
        _Client(lambda url: _Resp(500, {}))))
    assert out["status"] == "error"
    assert out["http_status"] == 500


def test_deepseek_reads_balances():
    us.reset_cache()

    def router(url):
        assert url == "https://api.deepseek.com/user/balance"
        return _Resp(200, {"is_available": True, "balance_infos": [{
            "currency": "USD", "total_balance": "12.34",
            "granted_balance": "2.00", "topped_up_balance": "10.34"}]})

    out = asyncio.run(us._deepseek(
        _provider("deepseek", "https://api.deepseek.com"), _Client(router)))
    assert out["status"] == "ok"
    assert out["is_available"] is True
    assert out["balances"][0] == {
        "currency": "USD", "total": 12.34, "granted": 2.0, "topped_up": 10.34}


def test_unsupported_provider_is_explicit_and_does_not_call_network():
    us.reset_cache()
    client = _Client(lambda url: pytest.fail("unexpected HTTP call"))
    out = asyncio.run(us._provider_row(_provider("openai", "https://api.openai.com/v1"), client))
    assert out["status"] == "not_exposed"
    assert out["reason"] == "admin_key_required"
    assert "Admin API key" in out["message"]


def _fake_network(monkeypatch):
    def router(url):
        if "openrouter.ai" in url:
            return _Resp(200, {"data": {
                "limit": 20, "limit_remaining": 12.5, "usage": 7.5}})
        if "deepseek" in url:
            return _Resp(200, {"is_available": True, "balance_infos": [{
                "currency": "USD", "total_balance": "12.34",
                "granted_balance": "2.00", "topped_up_balance": "10.34"}]})
        return _Resp(404, {})

    client = _Client(router)
    monkeypatch.setattr(us.httpx, "AsyncClient", lambda *a, **k: client)
    return client


def _patch_farm(monkeypatch):
    monkeypatch.setattr(us.usage_collector, "quota_state", lambda name, limits: {
        "identity": name,
        "limits": limits,
        "windows": {
            "day": {"used": 3, "limit": 10, "remaining": 7,
                    "reset_at": 1000, "reset_in": 3600},
            "week": {"used": 3, "limit": 50, "remaining": 47,
                     "reset_at": 2000, "reset_in": 86400},
            "month": {"used": 3, "limit": 0, "remaining": None,
                      "reset_at": 3000, "reset_in": 86400},
        },
    })
    monkeypatch.setattr(us.assistant_budget, "usage", lambda owner: {
        "day": "2026-12-06", "used": 1200, "limit": 5000,
        "remaining": 3800, "calls": 4, "models": {"x": {}},
    })


def test_build_includes_farm_budget_ollama_and_providers(monkeypatch):
    us.reset_cache()
    _patch_farm(monkeypatch)
    _fake_network(monkeypatch)
    calls = {"cloud": 0}

    async def cloud():
        calls["cloud"] += 1
        return {"configured": True,
                "balance": {"included_usd": 0, "allowance_usd": 60,
                            "purchased_usd": 14.92},
                "usage_24h": {"requests": 10, "usd": 1.5,
                              "input_tokens": 100, "output_tokens": 20}}

    providers = [
        _provider("openrouter", "https://openrouter.ai/api/v1"),
        _provider("deepseek", "https://api.deepseek.com"),
        _provider("openai", "https://api.openai.com/v1"),
    ]
    data = asyncio.run(us.build(
        "owner", "tester", {"day": 10}, providers,
        include_cloud=True, cloud_loader=cloud, now=100))
    assert data["farm"]["windows"]["day"]["remaining"] == 7
    assert data["assistant"]["used"] == 1200
    assert data["assistant"]["limit"] == 5000
    assert [p["id"] for p in data["providers"]] == [
        "ollama", "openrouter", "deepseek", "openai"]
    assert data["providers"][0]["status"] == "ok"
    assert data["providers"][1]["limit_remaining"] == 12.5
    assert data["providers"][2]["balances"][0]["total"] == 12.34
    assert data["providers"][3]["status"] == "not_exposed"
    assert "sk-secret" not in json.dumps(data)
    assert calls["cloud"] == 1


def test_cache_ttl_and_force(monkeypatch):
    us.reset_cache()
    _patch_farm(monkeypatch)
    _fake_network(monkeypatch)
    calls = {"cloud": 0}

    async def cloud():
        calls["cloud"] += 1
        return {"configured": True, "balance": {}, "usage_24h": {}}

    providers = [_provider("openrouter", "https://openrouter.ai/api/v1")]
    first = asyncio.run(us.build("o", "k", {}, providers, include_cloud=True,
                                 cloud_loader=cloud, now=100))
    second = asyncio.run(us.build("o", "k", {}, providers, include_cloud=True,
                                  cloud_loader=cloud, now=130))
    assert first == second
    assert calls["cloud"] == 1
    asyncio.run(us.build("o", "k", {}, providers, include_cloud=True,
                         cloud_loader=cloud, now=161))
    assert calls["cloud"] == 2
    asyncio.run(us.build("o", "k", {}, providers, include_cloud=True,
                         cloud_loader=cloud, now=162, force=True))
    assert calls["cloud"] == 3


def test_cloud_is_gated(monkeypatch):
    us.reset_cache()
    _patch_farm(monkeypatch)
    _fake_network(monkeypatch)

    async def cloud():
        raise AssertionError("cloud must not be read without admin")

    data = asyncio.run(us.build("o", "k", {}, [], include_cloud=False,
                                cloud_loader=cloud, now=100))
    assert data["admin"] is False
    assert not [p for p in data["providers"] if p["id"] == "ollama"]


def test_route_passes_admin_gate(monkeypatch):
    us.reset_cache()
    _patch_farm(monkeypatch)
    _fake_network(monkeypatch)
    monkeypatch.setattr(assistant, "_owner", lambda request: "owner")
    monkeypatch.setattr(assistant, "_store_key", lambda request: "")
    monkeypatch.setattr(assistant, "_load_providers", lambda owner, key: [])
    monkeypatch.setattr(assistant.access, "current_key_record",
                        lambda: {"limits": {"day": 10}})
    monkeypatch.setattr(assistant.access, "key_display_name", lambda: "tester")
    seen = {"cloud": 0}

    async def cloud(owner, force=False):
        seen["cloud"] += 1
        return {"configured": False}

    monkeypatch.setattr(assistant, "_cloud_status_data", cloud)
    req = Request({"type": "http", "method": "GET", "path": "/api/assistant/usage/summary"})
    monkeypatch.setattr(assistant, "_control_identity", lambda: False)
    out = asyncio.run(assistant.assistant_usage_summary(req, refresh=False))
    assert out["admin"] is False
    assert seen["cloud"] == 0
    monkeypatch.setattr(assistant, "_control_identity", lambda: True)
    us.reset_cache()
    out = asyncio.run(assistant.assistant_usage_summary(req, refresh=False))
    assert out["admin"] is True
    assert out["providers"][0]["id"] == "ollama"
    assert out["providers"][0]["status"] == "not_configured"
    assert seen["cloud"] == 1


def test_ui_contract_for_usage_at_a_glance():
    html = open(os.path.join(HERE, "ui", "templates", "index.html"), encoding="utf-8").read()
    js = open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8").read()
    assert 'id="asst-usage-chip"' not in html
    assert 'id="asst-cloud-models"' in html
    assert 'id="asst-provider-usage"' in html
    assert 'id="asst-provider-model-cards"' in html
    assert 'id="asst-usage-strip"' not in html
    assert 'id="endpoints-usage-card"' in html
    assert 'id="endpoints-usage-strip"' in html
    assert 'id="usage-modal"' in html
    assert 'id="asst-empty-usage"' not in js
    assert 'id="asst-input-usage"' in html
    assert "/api/assistant/usage/summary" in js
    assert "_usageRenderSelected" in js
    assert "_asstHarnessUsage" in js
    assert "ev.usage" in js
