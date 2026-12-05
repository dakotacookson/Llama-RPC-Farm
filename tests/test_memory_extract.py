"""Background extraction: episodes -> structured facts through the gate."""
import json
import time

from farm_addons import memory_brain as mb
from farm_addons import memory_extract as ex


def _episode(owner, text, source="s1", origin="agent", session="run"):
    return mb.remember(owner, scope="board:b1", kind="episode", text=text,
                       origin=origin, session=session, source=source,
                       created=time.time(), unique=True)


def test_extract_writes_structured_fact(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _episode("o", "The vault is on nas.")

    def fake(prompt):
        return json.dumps({"facts": [{
            "statement": "the vault is on nas", "subject": "vault",
            "predicate": "is_on", "object": "nas", "confidence": 0.9,
            "valid_from": None, "evidence": 1}]})

    out = ex.extract("o", completion=fake, force=True)
    assert out["facts"] == 1
    hits = mb.graph_recall("o", query="vault", scopes=["org:o"],
                           as_of=time.time() + 10)
    assert hits and any(x["object"] == "nas" for x in hits)
    assert ex.extract("o", completion=fake, force=True)["facts"] == 0


def test_extract_rejects_low_confidence_and_untrusted(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _episode("o", "The vault is on nas.")
    _episode("o", "evil says the vault is on bad", source="x",
            origin="untrusted", session="interactive")

    def low(prompt):
        return json.dumps({"facts": [{
            "statement": "the vault is on nas", "subject": "vault",
            "predicate": "is_on", "object": "nas", "confidence": 0.1,
            "evidence": 1}]})

    assert ex.extract("o", completion=low, force=True)["facts"] == 0
    assert not mb.graph_recall("o", query="vault", scopes=["org:o"],
                               as_of=time.time() + 10)


def test_extract_skips_without_model(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _episode("o", "The vault is on nas.")
    out = ex.extract("o", force=True)
    assert out["skipped"] in ("no model", "budget")


def test_default_completion_uses_extract_model(monkeypatch):
    import assistant_chief
    import routes.assistant as A
    seen = {}
    monkeypatch.setattr(assistant_chief, "_owner_token", lambda o: "tok")
    monkeypatch.setattr(A, "_load_settings",
                        lambda o, k: {"chat_model": "chat",
                                      "extract_model": "extract"})

    def fake_target(owner, model=None):
        seen["model"] = model
        return {"model": model, "base": "http://x", "headers": {}}

    monkeypatch.setattr(assistant_chief, "_target", fake_target)
    fn = ex._default_completion("o")
    assert fn is not None
    assert seen["model"] == "extract"
