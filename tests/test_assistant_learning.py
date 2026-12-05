"""Procedural learning: propose from episodes, structural gate, promote."""
import assistant_learning as learning
from farm_addons import memory_brain as mb
from farm_addons import skills


def _success_episode(owner, title="Add a health check"):
    mb.remember(
        owner, scope="board:b1", kind="episode",
        text=(f"card: {title}\nstatus: done\naction: landed\n"
              "summary: added /health and a test"),
        origin="agent", session="run", source="board-landed",
        card_id="c1")


def test_propose_list_promote(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _success_episode("o")
    candidates = learning.propose("o")
    assert candidates and candidates[0]["name"] == "add-a-health-check"
    assert learning.list_candidates("o")
    cid = candidates[0]["id"]
    out = learning.promote("o", cid)
    assert out["ok"] is True
    assert skills.get_skill("add-a-health-check")
    again = learning.promote("o", cid)
    assert again["ok"] is False


def test_propose_dedupes(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _success_episode("o", "Ship the widget")
    first = learning.propose("o")
    second = learning.propose("o")
    assert len(first) == len(second) == 1


def test_evaluate_rejects_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    ok, reason = learning.evaluate({
        "name": "x", "description": "d",
        "body": "token sk-ABCDEFGH12345678\n" + "step " * 20})
    assert ok is False
    assert "secret" in reason
