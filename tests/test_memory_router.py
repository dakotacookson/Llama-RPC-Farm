"""Federated memory router: capabilities, lane policy, and notes search."""
import asyncio

from farm_addons import memory_router as mr


def test_capabilities_notes_only(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(mr, "_vault", lambda *_a: str(vault))
    caps = mr.capabilities()
    assert caps["brain"]["available"] is True
    assert caps["notes"]["available"] is True
    assert caps["code"]["available"] is False


def test_deterministic_routes_by_content(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(mr, "_vault", lambda *_a: str(vault))
    caps = mr.capabilities()
    caps["code"]["available"] = True
    assert mr.deterministic("fix the function bug in this repo", caps,
                            workspace="/repo")["lanes"] == ["code"]
    assert mr.deterministic("find the research notes about the paper",
                            caps)["lanes"] == ["notes"]
    assert mr.deterministic("I prefer dark mode and remember my style",
                            caps)["lanes"] == ["brain"]


def test_plan_uses_decision_model_only_when_ambiguous(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(mr, "_vault", lambda *_a: str(vault))
    caps = mr.capabilities()
    calls = []

    async def decide(query, available):
        calls.append((query, available))
        return {"choice": "notes", "confidence": 0.86}

    route = asyncio.run(mr.plan("what is this thing", caps, decision=decide))
    assert route["lanes"] == ["notes"]
    assert route["source"] == "decision-model"
    assert calls
    calls.clear()
    route = asyncio.run(mr.plan("I prefer dark mode", caps, decision=decide))
    assert route["lanes"] == ["brain"]
    assert not calls


def test_plan_low_confidence_falls_back_to_available(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(mr, "_vault", lambda *_a: str(vault))
    caps = mr.capabilities()

    async def decide(query, available):
        return {"choice": "notes", "confidence": 0.2}

    route = asyncio.run(mr.plan("what is this thing", caps, decision=decide))
    assert set(route["lanes"]) == {"brain", "notes"}
    assert route["source"] == "decision-fallback"


def test_search_notes_and_merge(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Vault.md").write_text("The vault is on the NAS.\n", encoding="utf-8")
    (vault / "Other.md").write_text("A pie recipe with apples.\n", encoding="utf-8")
    hits = mr.search_notes("o", "vault nas", vault=str(vault), k=4)
    assert hits and hits[0]["source"] == "obsidian:Vault.md"
    merged = mr.merge_notes([{"id": "brain"}], hits, k=2)
    assert len(merged) == 2


def test_save_note_under_owner_folder(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    res = mr.save_note("o", "Vault research", "NAS notes", vault=str(vault))
    path = vault / res["path"]
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert "NAS notes" in text and "owner: o" in text
    again = mr.save_note("o", "Vault research", "Another note",
                         vault=str(vault))
    assert "## Update" in (vault / again["path"]).read_text(encoding="utf-8")


def test_save_note_rejects_traversal_title(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    res = mr.save_note("o", "../../escape", "x", vault=str(vault))
    path = (vault / res["path"]).resolve()
    assert vault.resolve() in path.parents
