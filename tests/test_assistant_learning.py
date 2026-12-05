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


def test_model_review_scores_and_promotes(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    import assistant_chief
    monkeypatch.setattr(assistant_chief, "_target", lambda owner: {
        "model": "m", "base": "http://x", "headers": {}})

    def good(prompt, model, base, headers):
        return "SCORE: 9\nREASON: clearly reusable"

    def bad(prompt, model, base, headers):
        return "SCORE: 3\nREASON: vague and unsafe"

    candidate = {"name": "x", "description": "d", "body": "step " * 20,
                 "source_excerpt": "episode"}
    assert learning.model_review("o", candidate, completion=good)["ok"] is True
    assert learning.model_review("o", candidate, completion=bad)["ok"] is False

    _success_episode("o2", "Add a model review gate")
    staged = learning.propose("o2")[0]
    out = learning.promote("o2", staged["id"], model_eval=True,
                           completion=good)
    assert out["ok"] is True


def test_model_review_skipped_falls_back_structural(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    import assistant_chief
    monkeypatch.setattr(assistant_chief, "_target", lambda owner: None)
    _success_episode("o3", "Add a fallback gate")
    staged = learning.propose("o3")[0]
    out = learning.promote("o3", staged["id"], model_eval=True)
    assert out["ok"] is True
    closed = learning.list_candidates("o3", include_closed=True)[0]
    assert closed["eval"] == "structural"


def test_auto_scan_is_throttled(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    calls = []
    monkeypatch.setattr(learning, "propose",
                        lambda owner: calls.append(owner) or [])
    learning.auto_scan("o", min_interval=3600, now=1000)
    learning.auto_scan("o", min_interval=3600, now=1001)
    assert calls == ["o"]
    learning.auto_scan("o", min_interval=3600, now=5000)
    assert calls == ["o", "o"]


def test_dismiss_candidate(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    _success_episode("o4", "Dismiss me")
    staged = learning.propose("o4")[0]
    assert learning.dismiss("o4", staged["id"]) is True
    assert learning.list_candidates("o4") == []
    assert learning.dismiss("o4", staged["id"]) is False
