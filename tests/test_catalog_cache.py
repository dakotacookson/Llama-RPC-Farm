"""Phase 7 of SPEC-COMPANION-STANDALONE-MODE-001: signed, versioned,
offline-capable local catalog cache with atomic updates and rollback."""
import asyncio
import gzip
import hashlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import catalog_cache as C  # noqa: E402
from test_standalone import _auth, client, farm_mode, sa  # noqa: E402,F401


@pytest.fixture(autouse=True)
def cdir(monkeypatch, tmp_path):
    d = tmp_path / "addons-config"
    d.mkdir()
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(d))
    return d / "catalogs"


def test_save_load_round_trip_and_status(cdir):
    C.save("plugins", {"items": [1, 2]}, "https://example/registry.json")
    data, info = C.load("plugins")
    assert data == {"items": [1, 2]} and info["generation"] == "current"
    st = C.status_of("plugins")
    assert st["ok"] and st["status"] == "verified" and not st["can_rollback"]


def test_tampered_payload_is_refused_and_previous_generation_used(cdir):
    C.save("plugins", {"items": ["good"]})
    C.save("plugins", {"items": ["newer"]})
    cur = json.loads((cdir / "plugins.manifest.json").read_text())["current"]
    p = cdir / f"plugins.{cur['version']}.json.gz"
    p.write_bytes(gzip.compress(json.dumps({"items": ["evil"]}).encode()))
    data, info = C.load("plugins")
    assert data == {"items": ["good"]} and info["generation"] == "previous"
    assert C.status_of("plugins")["status"] == "tampered"


def test_forged_manifest_is_refused(cdir):
    C.save("skills", {"items": ["good"]})
    body = gzip.compress(json.dumps({"items": ["evil"]}).encode())
    (cdir / "skills.9999999999999.json.gz").write_bytes(body)
    m = json.loads((cdir / "skills.manifest.json").read_text())
    forged = dict(m["current"], version=9999999999999,
                  sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
    (cdir / "skills.manifest.json").write_text(json.dumps({"current": forged}))
    data, _ = C.load("skills")
    assert data is None, "an unsigned edit must not be served"


def test_rollback_swaps_generations_and_old_files_are_pruned(cdir):
    for n in range(4):
        C.save("mcp-registry", {"results": [n]})
    assert len(list(cdir.glob("mcp-registry.*.json.gz"))) == 2
    assert C.load("mcp-registry")[0] == {"results": [3]}
    st = C.rollback("mcp-registry")
    assert st["ok"] and st["can_rollback"]
    assert C.load("mcp-registry")[0] == {"results": [2]}
    C.rollback("mcp-registry")
    assert C.load("mcp-registry")[0] == {"results": [3]}


def test_rollback_without_a_previous_generation_fails(cdir):
    C.save("plugins", {"items": []})
    with pytest.raises(ValueError):
        C.rollback("plugins")


def test_stale_generation_only_served_offline(cdir):
    C.save("plugins", {"items": [1]}, created=1.0)
    assert C.load("plugins", max_age=60)[0] is None
    data, info = C.load("plugins", max_age=60, allow_stale=True)
    assert data == {"items": [1]} and info["stale"]


def test_bundled_snapshot_is_the_last_offline_fallback(cdir, monkeypatch, tmp_path):
    assets = tmp_path / "assets"
    (assets / "catalogs").mkdir(parents=True)
    body = gzip.compress(json.dumps({"items": ["bundled"]}).encode())
    (assets / "catalogs" / "plugins.json.gz").write_bytes(body)
    (assets / "catalogs" / "manifest.json").write_text(json.dumps(
        {"plugins": {"sha256": hashlib.sha256(body).hexdigest()}}))
    import runtime_paths
    monkeypatch.setattr(runtime_paths, "asset_dir", lambda: str(assets))
    assert C.load("plugins")[0] is None
    assert C.load("plugins", allow_stale=True)[0] == {"items": ["bundled"]}
    (assets / "catalogs" / "plugins.json.gz").write_bytes(
        gzip.compress(b'{"items":["swapped"]}'))
    assert C.load("plugins", allow_stale=True)[0] is None


def test_plugins_catalog_serves_verified_cache_offline(cdir, monkeypatch):
    from farm_addons import plugins_catalog as P
    P._CACHE.update({"ts": 0.0, "items": None})
    C.save("plugins", {"ts": 1.0, "items": [{"name": "x"}]}, created=1.0)

    class Boom:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            raise OSError("offline")

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(P.httpx, "AsyncClient", Boom)
    assert asyncio.run(P.fetch()) == [{"name": "x"}]


def test_legacy_plugin_cache_is_adopted_once(cdir):
    from farm_addons import plugins_catalog as P
    import time
    P._CACHE.update({"ts": 0.0, "items": None})
    legacy = P._cache_path()
    os.makedirs(os.path.dirname(legacy), exist_ok=True)
    with open(legacy, "w") as f:
        json.dump({"ts": time.time(), "items": [{"name": "old"}]}, f)
    assert asyncio.run(P.fetch()) == [{"name": "old"}]
    assert not os.path.exists(legacy)
    assert C.status_of("plugins")["ok"]


def test_registry_disk_catalog_is_signed(cdir):
    from farm_addons import registry
    assert registry.save_disk_catalog({"ts": 1, "results": [{"name": "a"}]})
    assert registry.load_disk_catalog()["results"] == [{"name": "a"}]
    assert not os.path.exists(registry._disk_path())


def test_catalog_api_status_and_rollback(client, cdir):
    C.save("plugins", {"items": [1]})
    C.save("plugins", {"items": [2]})
    r = client.get("/api/standalone/catalogs", headers=_auth()).json()
    assert r["ok"] and r["status"] == "verified"
    assert client.post("/api/standalone/catalogs/plugins/rollback",
                       headers=_auth()).json()["ok"]
    assert C.load("plugins")[0] == {"items": [1]}
    assert client.post("/api/standalone/catalogs/skills/rollback",
                       headers=_auth()).status_code == 409
    assert client.post("/api/standalone/catalogs/nope/rollback",
                       headers=_auth()).status_code == 404
    o = client.get("/api/standalone/overview", headers=_auth()).json()
    assert "available offline" in o["catalogs"]["summary"]
