"""Memory-pool access grants: flat pools + legacy compatibility."""
import yaml
from starlette.requests import Request

import access


def _settings(tmp_path, keys):
    p = tmp_path / "settings.yaml"
    yaml.safe_dump({"access_keys": keys}, open(p, "w"))
    return str(p)


def _req(token):
    return Request({"type": "http", "method": "GET", "path": "/",
                    "headers": [(b"authorization",
                                 ("Bearer " + token).encode())],
                    "client": ("127.0.0.1", 0)})


def test_pools_specific(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": [],
        "memory_pools": ["qdrant:c1", "obsidian:v"]}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    rec = access.access_keys()["k"]
    assert rec["memory_pools"] == ["obsidian:v", "qdrant:c1"]
    assert rec["memory"]["qdrant"] == {"c1"}
    assert rec["memory"]["obsidian"] == {"v"}
    assert rec["memory_all"] is False
    assert access.request_memory_allow(_req("k"), "qdrant") == {"c1"}


def test_pools_all(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": [],
                                   "memory_pools": ["*"]}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    rec = access.access_keys()["k"]
    assert rec["memory_pools"] == ["*"]
    assert rec["memory_all"] is True
    assert access.request_memory_allow(_req("k"), "qdrant") is None
    assert access.request_memory_allow(_req("k"), "obsidian") is None


def test_pools_absent_is_none(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": []}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    rec = access.access_keys()["k"]
    assert rec["memory_pools"] == []
    assert rec["memory_all"] is False
    assert access.request_memory_allow(_req("k"), "qdrant") == set()


def test_legacy_memory_map(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": [],
        "memory": {"qdrant": ["c1"], "obsidian": ["*"]}}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    rec = access.access_keys()["k"]
    assert rec["memory_all"] is True
    assert rec["memory_pools"] == ["*"]


def test_legacy_qdrant_field(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": [],
                                   "qdrant": ["c1"]}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    rec = access.access_keys()["k"]
    assert rec["memory"]["qdrant"] == {"c1"}
    assert rec["memory_pools"] == ["qdrant:c1"]
    assert access.request_memory_allow(_req("k"), "qdrant") == {"c1"}


def test_admin_sees_all(monkeypatch, tmp_path):
    p = _settings(tmp_path, {"k": {"name": "k", "models": [],
                                   "admin": True}})
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    assert access.request_memory_allow(_req("k"), "qdrant") is None
