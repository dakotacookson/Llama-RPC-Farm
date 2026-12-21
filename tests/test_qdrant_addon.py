import yaml

import pytest

import access
from farm_addons import qdrant
from routes import addons_qdrant


def _write_settings(tmp_path, keys):
    p = tmp_path / "settings.yaml"
    yaml.safe_dump({"access_keys": keys}, open(p, "w"))
    return str(p)


def test_legacy_qdrant_grants_are_ignored(monkeypatch, tmp_path):
    p = _write_settings(tmp_path, {
        "sk-a": {"name": "a", "models": [], "qdrant": ["c1"]},
        "sk-b": {"name": "b", "models": []},
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", p)
    ks = access.access_keys()
    # Legacy grants are ignored: memory is per person (memory_spaces).
    assert ks["sk-a"]["qdrant"] == set()
    assert ks["sk-b"]["qdrant"] == set()


def test_collection_from_path():
    assert addons_qdrant._collection_from_path("/collections/foo/points") == "foo"
    assert addons_qdrant._collection_from_path("collections/foo") == "foo"
    assert addons_qdrant._collection_from_path("/collections") is None
    assert addons_qdrant._collection_from_path("/cluster") is None


def test_scope_check():
    addons_qdrant._check(None, "anything")      # unrestricted
    addons_qdrant._check({"foo"}, "foo")        # granted
    with pytest.raises(Exception):
        addons_qdrant._check({"foo"}, "bar")    # not granted


def test_status_reports_docker_install_hint(monkeypatch):
    monkeypatch.setattr(qdrant, "docker_available", lambda: False)
    st = qdrant.status()
    assert st["docker"]["available"] is False
    assert st["docker"]["install"]["generic"]
    assert st["container"]["status"] == "no-docker"


def test_settings_defaults(monkeypatch):
    monkeypatch.setattr(qdrant, "_rag", lambda: {})
    s = qdrant.settings()
    assert s["container"] == qdrant.DEFAULT_CONTAINER
    assert s["http_port"] == qdrant.DEFAULT_HTTP_PORT
    assert s["url"].startswith("http://127.0.0.1:")
