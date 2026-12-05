"""Board completions and the agent bus persist episodic memory."""
import assistant_agents as aa
import assistant_board as b
from farm_addons import memory_brain as mb


def test_complete_card_writes_board_episode(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    owner = "ep-owner"
    board = b.create_board(owner, "Episodes")["id"]
    card = b.create_card(owner, board, "Wire the widget", "do it",
                         status="ready")
    b.claim_card(owner, card["id"], "a1")
    b.complete_card(owner, card["id"], "a1", summary="widget wired")
    hits = mb.recall(owner, scopes=["board:" + board], query="widget")
    assert hits and hits[0]["kind"] == "episode"
    assert hits[0]["card_id"] == card["id"]
    assert "widget wired" in hits[0]["text"]


def test_review_and_land_write_episodes(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    owner = "ep-owner2"
    board = b.create_board(owner, "Episodes")["id"]
    c1 = b.create_card(owner, board, "Review flow", "", status="ready")
    b.claim_card(owner, c1["id"], "a1")
    b.complete_card(owner, c1["id"], "a1", summary="ready for review",
                    review_required=True)
    b.apply_verdict(owner, c1["id"], "pass", text="looks good")
    c2 = b.create_card(owner, board, "Land flow", "", status="ready")
    b.claim_card(owner, c2["id"], "a1")
    b.complete_card(owner, c2["id"], "a1", review_required=True)
    b.land_card(owner, c2["id"])
    texts = " ".join(h["text"] for h in
                      mb.recall(owner, scopes=["board:" + board],
                                query="flow", k=12))
    assert "review_pass" in texts
    assert "landed" in texts


def test_agent_bus_persists_run_episode(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    aa.send_message("bus-owner", "run1", "a1", "*", "hello team")
    hits = mb.recall("bus-owner", scopes=["run:run1"], query="hello")
    assert hits and hits[0]["kind"] == "note"
    assert "a1 -> *" in hits[0]["text"]
