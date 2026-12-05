"""Memory Visualize drill-down routes: point detail, Obsidian note, brain record."""
import asyncio
from types import SimpleNamespace

import pytest

from farm_addons import ingest, memory_brain, qdrant
from routes import addons_graph, addons_qdrant, assistant


def test_point_detail_reconstructs_document(monkeypatch):
    monkeypatch.setattr(addons_qdrant, "_allow", lambda request: None)
    payload = {
        "text": "chunk two", "doc_id": "doc1", "start": 10, "end": 19,
        "chunk_index": 1, "chunk_count": 2, "headings": ["H1"],
    }

    def fake_request(method, path, body=None, timeout=20, track=True):
        assert method == "GET"
        assert "/points/p1" in path
        return 200, {"result": {"id": "p1", "payload": payload,
                                "vector": [0.1, 0.2]}}

    async def fake_reconstruct(name, doc_id):
        assert (name, doc_id) == ("c1", "doc1")
        return {"doc_id": "doc1", "source": "f.md", "title": "T",
                "chunks": 2, "text": "0123456789chunk twoABCDE"}

    monkeypatch.setattr(qdrant, "request", fake_request)
    monkeypatch.setattr(ingest, "reconstruct", fake_reconstruct)

    out = asyncio.run(addons_qdrant.point_detail("c1", "p1", None))
    assert out["vector_dim"] == 2
    assert out["payload"]["doc_id"] == "doc1"
    assert out["document"]["chunks"] == 2
    assert out["highlight"]["start"] == 10
    assert out["highlight"]["end"] == 19
    assert out["highlight"]["text"] == "chunk two"


def test_point_detail_without_doc_id(monkeypatch):
    monkeypatch.setattr(addons_qdrant, "_allow", lambda request: None)
    monkeypatch.setattr(
        qdrant, "request",
        lambda *a, **k: (200, {"result": {"id": "p2",
                                          "payload": {"text": "solo"},
                                          "vector": {}}}))

    async def boom(*a, **k):
        raise AssertionError("reconstruct must not run without doc_id")

    monkeypatch.setattr(ingest, "reconstruct", boom)
    out = asyncio.run(addons_qdrant.point_detail("c1", "p2", None))
    assert out["document"] is None
    assert out["highlight"] is None


def test_obsidian_note_reads_inside_vault(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# hi\nbody", encoding="utf-8")
    monkeypatch.setattr(addons_graph, "_require_provider",
                        lambda request, provider: None)
    monkeypatch.setattr(addons_graph, "_entry", lambda pid: {"module": "x"})
    monkeypatch.setattr(
        addons_graph, "_mod",
        lambda e: SimpleNamespace(settings=lambda: {"vault_dir": str(vault)}))

    out = asyncio.run(addons_graph.obsidian_note(None, "note.md"))
    assert out["path"] == "note.md"
    assert out["text"].startswith("# hi")


def test_obsidian_note_rejects_traversal(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(addons_graph, "_require_provider",
                        lambda request, provider: None)
    monkeypatch.setattr(addons_graph, "_entry", lambda pid: {"module": "x"})
    monkeypatch.setattr(
        addons_graph, "_mod",
        lambda e: SimpleNamespace(settings=lambda: {"vault_dir": str(vault)}))

    with pytest.raises(Exception):
        asyncio.run(addons_graph.obsidian_note(None, "../escape.md"))


def test_brain_record_core_and_episode(monkeypatch):
    monkeypatch.setattr(assistant, "_owner", lambda request: "owner1")
    monkeypatch.setattr(
        memory_brain, "core_get",
        lambda owner, label: "charter text" if label == "charter" else "")
    monkeypatch.setattr(
        memory_brain, "active_records",
        lambda owner: [{"id": "r1", "text": "hello", "kind": "note",
                        "scope": "private:x", "origin": "agent",
                        "created": 1.0}])
    monkeypatch.setattr(memory_brain, "iter_records", lambda owner: [])

    core = asyncio.run(assistant.brain_record(None, "core:charter"))
    assert core["text"] == "charter text"
    rec = asyncio.run(assistant.brain_record(None, "r1"))
    assert rec["text"] == "hello"
    with pytest.raises(Exception):
        asyncio.run(assistant.brain_record(None, "missing"))


def test_reconstruct_reads_direct_not_through_proxy(monkeypatch):
    """Regression: reconstruct used track=True, which routes through the app's
    own proxy and deadlocks the event loop for the full timeout."""
    seen = []

    def fake_request(method, path, body=None, timeout=20, track=True):
        seen.append(track)
        return 200, {"result": {"points": [{
            "id": "p", "payload": {"doc_id": "d1", "start": 0, "end": 5,
                                   "text": "hello", "chunk_index": 0,
                                   "source": "f.md"}}],
            "next_page_offset": None}}

    monkeypatch.setattr(qdrant, "request", fake_request)
    out = asyncio.run(ingest.reconstruct("c1", "d1"))
    assert out["chunks"] == 1
    assert out["text"] == "hello"
    assert seen and all(t is False for t in seen)
