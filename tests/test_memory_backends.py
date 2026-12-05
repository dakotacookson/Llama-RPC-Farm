"""Optional Qdrant index/import and Obsidian mirror."""
import asyncio

from farm_addons import memory_backends as backends
from farm_addons import memory_brain as mb


def _seed(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    mb.remember("o", scope="private:o", kind="fact",
                text="the gateway listens on 8090", origin="owner")


def test_qdrant_sync(monkeypatch, tmp_path):
    _seed(monkeypatch, tmp_path)
    async def embed(model, texts):
        return [[0.1, 0.2] for _ in texts]
    monkeypatch.setattr(backends.ingest, "embed_texts", embed)
    monkeypatch.setattr(backends.qdrant, "collections", lambda: [])
    made = []
    monkeypatch.setattr(backends.qdrant, "create_collection",
                        lambda name, dim, dist="Cosine": made.append((name, dim)))
    calls = []

    def req(method, path, body=None, **kw):
        calls.append((method, path, body))
        return 200, {}

    monkeypatch.setattr(backends.qdrant, "request", req)
    out = asyncio.run(backends.qdrant_sync("o", model="embed"))
    assert out["synced"] >= 1
    assert made and made[0][1] == 2
    assert calls and calls[0][0] == "PUT"


def test_qdrant_import(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))

    def req(method, path, body=None, **kw):
        return 200, {"result": {"points": [
            {"id": "x", "payload": {"text": "legacy fact about ports"}}],
            "next_page_offset": None}}

    monkeypatch.setattr(backends.qdrant, "request", req)
    out = backends.qdrant_import("o", collection="old")
    assert out["imported"] == 1
    hits = mb.recall("o", scopes=None, query="legacy ports")
    assert hits and "legacy fact" in hits[0]["text"]


def test_obsidian_mirror(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(backends.obsidian, "settings",
                        lambda: {"vault_dir": str(vault)})
    rec = {"id": "abc", "owner": "o", "scope": "org:o", "kind": "fact",
           "origin": "owner", "session": "interactive", "created": 0,
           "text": "mirror me"}
    path = backends.obsidian_write("o", rec)
    assert path and path.endswith(".md")
    with open(path, encoding="utf-8") as f:
        assert "mirror me" in f.read()
