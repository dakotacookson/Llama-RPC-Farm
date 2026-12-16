"""Auth review regressions: endpoints any signed-in key can read must not hand out identities or secrets,
and a key's own settings must not reach models or services its grants do not cover."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

import settings_store

ADMIN = "sk-admin-review-000000000000000000000000"
USER = "sk-user-review-0000000000000000000000000"
SCOPED = "sk-scoped-review-00000000000000000000000"


@pytest.fixture
def client(tmp_path, monkeypatch):
    s = tmp_path / "settings.yaml"
    s.write_text(
        "skills_token_secret: 0123456789abcdef0123456789abcdef\n"
        "some_service_api_key: hunter2hunter2\n"
        "access_groups:\n  users:\n    models: ['*']\n"
        "sso:\n  enabled: false\n  providers: []\n"
        "access_keys:\n"
        f"  {ADMIN}:\n    name: admin\n    admin: true\n"
        f"  {USER}:\n    name: user\n    admin: false\n    groups: [users]\n"
        f"  {SCOPED}:\n    name: scoped\n    admin: false\n    models: [m1]\n    admin_unrestricted: false\n")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(s))
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", str(s))
    import app as app_module
    from fastapi.testclient import TestClient
    return TestClient(app_module.app)


@pytest.mark.parametrize("key", [USER, ADMIN])
def test_settings_never_returns_keys_or_secrets(client, key):
    r = client.get("/api/settings", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    body = r.json()
    for k in ("access_keys", "access_groups", "sso", "skills_token_secret", "some_service_api_key"):
        assert k not in body
    assert ADMIN not in r.text and USER not in r.text
    assert "hf_token_set" in body          # set-state flags stay


@pytest.mark.parametrize("base", ["http://127.0.0.1:8080/v1", "http://localhost:8090",
                                  "http://[::1]:8080", "http://169.254.169.254/latest"])
def test_a_non_admin_provider_cannot_point_at_this_farm(client, base):
    p = {"id": "mine", "name": "mine", "base_url": base, "models": ["x"]}
    r = client.put("/api/assistant/providers", json={"providers": [p]},
                   headers={"Authorization": f"Bearer {USER}"})
    assert r.status_code == 400 and "farm" in r.json()["detail"]
    # claiming to be the internal bridge changes nothing
    r = client.put("/api/assistant/providers", json={"providers": [dict(p, internal=True)]},
                   headers={"Authorization": f"Bearer {USER}"})
    assert r.status_code == 400
    r = client.post("/api/assistant/providers/discover", json={"base_url": base},
                    headers={"Authorization": f"Bearer {USER}"})
    assert r.status_code == 400


def test_a_farm_machine_address_is_refused_too(client, monkeypatch):
    from routes import assistant as A
    monkeypatch.setitem(A._FARM_ADDR_CACHE, "at", 10 ** 12)
    monkeypatch.setitem(A._FARM_ADDR_CACHE, "ips", frozenset({"192.0.2.36"}))
    assert A._provider_target_refused("http://192.0.2.36:52258/v1", USER)
    assert not A._provider_target_refused("http://192.0.2.99:11434/v1", USER)


def test_admins_and_the_console_may_use_local_providers(client):
    from routes import assistant as A
    assert A._provider_target_refused("http://127.0.0.1:1234/v1", ADMIN) == ""
    assert A._provider_target_refused("http://127.0.0.1:1234/v1", "") == ""


def test_a_saved_provider_is_checked_again_when_used(client, monkeypatch):
    from routes import assistant as A
    stored = [{"id": "p", "base_url": "http://127.0.0.1:8080/v1", "models": ["m"], "internal": True}]
    monkeypatch.setattr(A, "_load_providers", lambda owner, key="": stored)
    assert A._provider_for_model("o", USER, "prov:p:m") is None
    assert A._provider_for_model("o", ADMIN, "prov:p:m")["base_url"] == "http://127.0.0.1:8080/v1"


def test_the_anthropic_bridge_ignores_routing_fields(monkeypatch):
    import provider_bridge
    from fastapi.testclient import TestClient
    seen = {}

    async def fake(**kw):
        seen.update(kw)
        return {"ok": True}
    monkeypatch.setattr(provider_bridge.litellm, "acompletion", fake)
    r = TestClient(provider_bridge.app).post(
        "/v1/chat/completions", headers={"Authorization": "Bearer k"},
        json={"model": "claude-x", "messages": [], "api_base": "http://127.0.0.1:8080",
              "base_url": "http://x", "custom_llm_provider": "openai", "api_key": "other", "temperature": 0.1})
    assert r.status_code == 200
    assert seen["api_key"] == "k" and seen["temperature"] == 0.1
    for k in ("api_base", "base_url", "custom_llm_provider"):
        assert k not in seen


@pytest.mark.parametrize("path", ["/ws/flow", "/ws/flow/upstream", "/ws/flow/sched", "/ws/logs/stream"])
def test_a_key_scoped_to_some_models_cannot_watch_farm_wide_traffic(client, path):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(path, headers={"Authorization": f"Bearer {SCOPED}"}) as ws:
            ws.receive_text()
    assert e.value.code == 1008


def test_who_may_watch_farm_wide_traffic():
    import access
    from routes import flow
    t1, t2 = access._restricted.set(True), access._view_allow.set({"m1"})
    try:
        assert not flow._sees_all_traffic()
    finally:
        access._restricted.reset(t1)
        access._view_allow.reset(t2)
    t1, t2 = access._restricted.set(False), access._view_allow.set(None)
    try:
        assert flow._sees_all_traffic()
    finally:
        access._restricted.reset(t1)
        access._view_allow.reset(t2)
