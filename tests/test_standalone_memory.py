"""Phase 5 of SPEC-COMPANION-STANDALONE-MODE-001: built-in memory in
standalone (isolated Qdrant, on-device embeddings, file brain offline)."""
import asyncio
import hashlib
import os
import sys

import httpx
import numpy as np
import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import standalone  # noqa: E402
from farm_addons import ingest, local_embed, memory_brain, qdrant  # noqa: E402


@pytest.fixture
def standalone_on(monkeypatch):
    monkeypatch.setattr(standalone, "enabled", lambda: True)


@pytest.fixture
def farm_on(monkeypatch):
    monkeypatch.setattr(standalone, "enabled", lambda: False)


def test_standalone_qdrant_never_uses_the_farm_container(standalone_on, monkeypatch):
    monkeypatch.setattr(qdrant, "_rag", lambda: {})
    s = qdrant.settings()
    assert s["container"] == qdrant.STANDALONE_CONTAINER != qdrant.DEFAULT_CONTAINER
    assert s["http_port"] == 6433 and s["grpc_port"] == 6434
    assert s["url"] == "http://127.0.0.1:6433"


def test_farm_qdrant_defaults_unchanged(farm_on, monkeypatch):
    monkeypatch.setattr(qdrant, "_rag", lambda: {})
    s = qdrant.settings()
    assert s["container"] == qdrant.DEFAULT_CONTAINER
    assert s["http_port"] == qdrant.DEFAULT_HTTP_PORT


def test_standalone_explicit_qdrant_config_wins(standalone_on, monkeypatch):
    monkeypatch.setattr(qdrant, "_rag", lambda: {"qdrant": {
        "container": "mine", "http_port": 7000, "grpc_port": 7001}})
    s = qdrant.settings()
    assert (s["container"], s["http_port"]) == ("mine", 7000)


class _Enc:
    def __init__(self, ids, mask):
        self.ids, self.attention_mask = ids, mask


class _Tok:
    def encode_batch(self, texts):
        # two real tokens + one pad for every text
        return [_Enc([1, 2, 0], [1, 1, 0]) for _ in texts]


class _In:
    def __init__(self, name):
        self.name = name


class _Session:
    def get_inputs(self):
        return [_In("input_ids"), _In("attention_mask"), _In("token_type_ids")]

    def run(self, _out, feeds):
        assert set(feeds) == {"input_ids", "attention_mask", "token_type_ids"}
        b = feeds["input_ids"].shape[0]
        h = np.zeros((b, 3, 4), dtype=np.float32)
        h[:, 0] = [3, 0, 0, 0]
        h[:, 1] = [0, 4, 0, 0]
        h[:, 2] = [100, 100, 100, 100]  # padding must be ignored
        return [h]


def test_embed_mean_pools_over_the_mask_and_normalizes(monkeypatch):
    monkeypatch.setattr(local_embed, "_ensure", lambda: (_Session(), _Tok()))
    out = local_embed.embed(["a", "b"])
    assert len(out) == 2
    # mean of [3,0,0,0] and [0,4,0,0] = [1.5,2,0,0] -> normalized [0.6,0.8,0,0]
    assert np.allclose(out[0], [0.6, 0.8, 0, 0])
    assert abs(np.linalg.norm(out[1]) - 1) < 1e-6


def test_embed_without_a_model_says_how_to_get_one(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_EMBED_MODEL", str(tmp_path))
    local_embed.reset()
    assert local_embed.available() is False
    with pytest.raises(RuntimeError, match="Download local embedding model"):
        local_embed.embed(["x"])


def _mock_download(monkeypatch, bodies):
    real = httpx.AsyncClient

    def handler(req):
        name = "model.onnx" if req.url.path.endswith(".onnx") else "tokenizer.json"
        return httpx.Response(200, content=bodies[name])

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(
        transport=httpx.MockTransport(handler)))


def test_download_checks_pinned_hashes(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_EMBED_MODEL", str(tmp_path))
    bodies = {"model.onnx": b"onnx-bytes", "tokenizer.json": b"{}"}
    monkeypatch.setattr(local_embed, "SHA256", {
        n: hashlib.sha256(b).hexdigest() for n, b in bodies.items()})
    _mock_download(monkeypatch, bodies)
    out = asyncio.run(local_embed.download())
    assert out["files"] == {"model.onnx": 10, "tokenizer.json": 2}
    assert (tmp_path / "model.onnx").read_bytes() == b"onnx-bytes"


def test_download_refuses_a_changed_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_EMBED_MODEL", str(tmp_path))
    _mock_download(monkeypatch, {"model.onnx": b"tampered", "tokenizer.json": b"{}"})
    with pytest.raises(RuntimeError, match="integrity"):
        asyncio.run(local_embed.download())
    assert not (tmp_path / "model.onnx").exists()
    assert not (tmp_path / "model.onnx.part").exists()


def test_ingest_routes_the_local_model_on_device(monkeypatch):
    seen = []
    monkeypatch.setattr(local_embed, "embed", lambda texts: seen.append(texts) or [[1.0]] * len(texts))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: pytest.fail("must not hit the network"))) as c:
            return await ingest._embed_batch(c, local_embed.MODEL_ID, ["a", "b"])
    assert asyncio.run(go()) == [[1.0], [1.0]]
    assert seen == [["a", "b"]]


def test_file_brain_works_without_qdrant_or_network(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path))
    owner = "standalone-owner"
    memory_brain.remember(owner, scope="private:" + owner, kind="fact",
                          text="The user's cat is named Miso", origin="owner",
                          session="interactive")
    hits = memory_brain.recall(owner, scopes=["private:" + owner], query="cat name")
    assert any("Miso" in (h.get("text") or "") for h in hits)
    assert str(tmp_path) in memory_brain.state_dir(owner)


def test_gui_offers_the_local_embedder_only_when_the_server_does():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "ui", "templates", "index.html"), encoding="utf-8").read()
    js = open(os.path.join(root, "ui", "static", "app.js"), encoding="utf-8").read()
    assert 'id="asst-embed-download" hidden' in html
    assert "edl.hidden = !le || !!le.available;" in js
    assert '"/api/assistant/brain/embed/download"' in js


SEEDED_RAG = {"qdrant_url": "http://127.0.0.1:6333", "qdrant": {
    "container": "farm-qdrant", "http_port": 6333, "grpc_port": 6334}}


def test_seeded_farm_qdrant_defaults_are_remapped_in_standalone(standalone_on, monkeypatch):
    # what config.py writes into every new profile's addons.yaml
    monkeypatch.setattr(qdrant, "_rag", lambda: SEEDED_RAG)
    s = qdrant.settings()
    assert s["container"] == qdrant.STANDALONE_CONTAINER
    assert s["url"] == "http://127.0.0.1:6433"
    assert SEEDED_RAG["qdrant"]["container"] == "farm-qdrant", "config not mutated"


def test_seeded_farm_qdrant_defaults_unchanged_on_a_farm(farm_on, monkeypatch):
    monkeypatch.setattr(qdrant, "_rag", lambda: SEEDED_RAG)
    s = qdrant.settings()
    assert (s["container"], s["url"]) == ("farm-qdrant", "http://127.0.0.1:6333")


def test_standalone_terminal_never_uses_the_farm_sandbox(monkeypatch):
    from farm_addons import terminal
    monkeypatch.setattr(terminal, "_cfg", lambda: {
        "container": "farm-open-terminal", "port": 8100})
    monkeypatch.setattr(standalone, "enabled", lambda: True)
    s = terminal.settings()
    assert (s["container"], s["port"]) == ("llama-farm-standalone-terminal", 8110)
    monkeypatch.setattr(standalone, "enabled", lambda: False)
    s = terminal.settings()
    assert (s["container"], s["port"]) == ("farm-open-terminal", 8100)
