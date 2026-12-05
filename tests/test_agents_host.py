"""Serve private agents to external tools with key-scoped access."""
import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import access
import routes.agents_host as host
from farm_addons import agents


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    token = "sk-agents"
    rec = {"admin": False, "name": "A", "addons": ["agents"]}
    monkeypatch.setattr(access, "key_record", lambda tok: rec if tok == token else None)
    monkeypatch.setattr(access, "access_keys", lambda: {token: rec})
    monkeypatch.setattr(access, "first_run", lambda: False)
    monkeypatch.setattr(access, "features_for_record",
                        lambda r: {"addons": {"agents": True}})
    monkeypatch.setattr(host.skills_host, "_secret", lambda: "test-secret")
    slug = agents.create_agent("Fetched Helper", "For other tools", "# Fetched\n\nBody.")
    agents.set_owner(slug, token, "A")
    app = FastAPI()
    app.include_router(host.router)
    with TestClient(app) as c:
        c.token = token  # type: ignore[attr-defined]
        c.slug = slug  # type: ignore[attr-defined]
        yield c


def test_manifest_and_markdown_with_header(client):
    h = {"Authorization": "Bearer " + client.token}
    r = client.get("/agents", headers=h)
    assert r.status_code == 200
    rows = r.json()["agents"]
    assert any(x["id"] == client.slug and not x["builtin"] for x in rows)
    r = client.get(f"/agents/{client.slug}.md", headers=h)
    assert r.status_code == 200 and "Body." in r.text


def test_key_in_path_manifest_and_export_zip(client):
    tok = host.derive(client.token)
    r = client.get(f"/agents/k/{tok}/index.json")
    assert r.status_code == 200 and any(
        x["id"] == client.slug for x in r.json()["agents"])
    r = client.get(f"/agents/k/{tok}/export.zip")
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert client.slug + ".md" in zf.namelist()


def test_other_key_cannot_fetch(client, monkeypatch):
    other = "sk-other"
    monkeypatch.setattr(access, "key_record",
                        lambda tok: {"admin": False, "addons": ["agents"]}
                        if tok == other else None)
    r = client.get(f"/agents/{client.slug}.md",
                   headers={"Authorization": "Bearer " + other})
    assert r.status_code == 404
