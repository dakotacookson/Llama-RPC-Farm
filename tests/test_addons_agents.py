"""Farm Addons agents API: private custom roles, built-ins read-only."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes.addons_agents as api


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    who = {"token": "sk-test", "admin": False, "name": "Tester"}
    monkeypatch.setattr(api, "_actor", lambda request: who)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as c:
        c.who = who  # type: ignore[attr-defined]
        yield c


def test_create_list_get_update_delete(client):
    r = client.post("/api/addons/agents", json={
        "name": "Release Checker", "description": "Checks releases",
        "body": "Verify the release.", "edit": "deny", "terminal": "ask"})
    assert r.status_code == 200 and r.json()["slug"] == "release-checker"
    r = client.get("/api/addons/agents")
    ids = [a["id"] for a in r.json()["agents"]]
    assert "release-checker" in ids
    r = client.get("/api/addons/agents/release-checker")
    assert r.status_code == 200 and "Verify the release." in r.json()["content"]
    r = client.put("/api/addons/agents/release-checker", json={
        "content": "---\ndescription: Updated\nmode: subagent\n---\n\nBody\n"})
    assert r.status_code == 200
    r = client.delete("/api/addons/agents/release-checker")
    assert r.status_code == 200
    assert client.get("/api/addons/agents/release-checker").status_code == 404


def test_other_key_cannot_see_custom_agent(client):
    client.post("/api/addons/agents", json={
        "name": "Private", "description": "Mine", "body": "Body"})
    client.who["token"] = "sk-other"  # type: ignore[attr-defined]
    r = client.get("/api/addons/agents")
    assert all(a["id"] != "private" for a in r.json()["agents"])
    assert client.get("/api/addons/agents/private").status_code == 404


def test_builtin_agents_are_read_only(client):
    client.who["admin"] = True  # type: ignore[attr-defined]
    r = client.get("/api/addons/agents")
    assert any(a["id"] == "developer" and a["builtin"]
               for a in r.json()["agents"])
    r = client.delete("/api/addons/agents/developer")
    assert r.status_code == 200
    assert all(a["id"] != "developer"
               for a in client.get("/api/addons/agents").json()["agents"])


def test_agent_isolation_toggle_is_owner_scoped(client):
    client.post("/api/addons/agents", json={
        "name": "Private Memory", "description": "Isolated role",
        "body": "Body", "edit": "deny", "terminal": "deny"})
    r = client.post("/api/addons/agents/private-memory/isolation",
                    json={"isolated": False})
    assert r.status_code == 200 and r.json()["isolated"] is False
    row = next(a for a in client.get("/api/addons/agents").json()["agents"]
               if a["id"] == "private-memory")
    assert row["isolated"] is False
    client.who["token"] = "sk-other"  # type: ignore[attr-defined]
    r = client.post("/api/addons/agents/private-memory/isolation",
                    json={"isolated": True})
    assert r.status_code == 403


def test_agent_fields_and_isolation_are_editable(client):
    client.post("/api/addons/agents", json={
        "name": "Editable", "description": "Old", "body": "Old body"})
    r = client.patch("/api/addons/agents/editable", json={
        "name": "Editable Two", "description": "New description",
        "body": "New body", "edit": "deny", "terminal": "deny",
        "isolated": False})
    assert r.status_code == 200
    d = client.get("/api/addons/agents/editable").json()
    assert d["name"] == "Editable Two"
    assert d["description"] == "New description"
    assert d["body"] == "New body"
    assert d["edit"] == "deny" and d["terminal"] == "deny"
    assert d["isolated"] is False


def test_group_capabilities_inherit_and_agent_override(client):
    client.who["admin"] = True  # type: ignore[attr-defined]
    client.post("/api/addons/agents", json={
        "name": "Inherit Probe", "description": "probe", "body": "body",
        "edit": "deny", "terminal": "deny"})
    r = client.post("/api/addons/agent-groups", json={
        "id": "probe-group", "name": "Probe Group",
        "agents": ["inherit-probe"],
        "capabilities": {"memory": False, "board": False, "code": True}})
    assert r.status_code == 200
    d = client.get("/api/addons/agents/inherit-probe").json()
    assert d["capabilities"]["memory"] is False
    assert d["capabilities"]["board"] is False
    assert d["capabilities"]["code"] is True
    assert d["capability_overrides"] == {}
    assert d["capability_group_defaults"]["memory"] is False

    assert client.patch("/api/addons/agents/inherit-probe", json={
        "capabilities": {"memory": True}}).status_code == 200
    d = client.get("/api/addons/agents/inherit-probe").json()
    assert d["capabilities"]["memory"] is True
    assert d["capabilities"]["board"] is False
    assert d["capability_overrides"] == {"memory": True}

    # Removing the override falls back to the group value.
    assert client.patch("/api/addons/agents/inherit-probe", json={
        "capabilities": {}}).status_code == 200
    d = client.get("/api/addons/agents/inherit-probe").json()
    assert d["capabilities"]["memory"] is False
