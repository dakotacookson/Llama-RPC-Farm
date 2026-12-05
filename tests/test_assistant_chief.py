"""Chief of Staff: deterministic oversight, directives, escalations."""
import assistant_board as b
import assistant_chief as ch
import assistant_notifications as notes


def _blocked(owner, board):
    card = b.create_card(owner, board, "Broken card", "do the thing",
                         status="ready")
    b.claim_card(owner, card["id"], "a1")
    b.complete_card(owner, card["id"], "a1", summary="ready for review",
                    review_required=True)
    b.apply_verdict(owner, card["id"], "fail", text="boom")
    return card


def test_status_and_render(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    owner = "chief-o"
    board = b.create_board(owner, "Ops")["id"]
    _blocked(owner, board)
    s = ch.status(owner)
    assert s["counts"].get("blocked") == 1
    assert any(a["status"] == "blocked" for a in s["attention"])
    assert s["memory"]["db"].endswith("index.sqlite3")
    assert "Chief of Staff" in ch.render(owner)


def test_directive_records_decision_and_standing_order(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    out = ch.directive("chief-o2", "Keep the gateway on loopback.")
    assert "recorded" in out.lower()
    from farm_addons import memory_brain as mb
    hits = mb.recall("chief-o2", scopes=["private:chief-o2"],
                     query="gateway", kinds=["decision"])
    assert hits and hits[0]["kind"] == "decision"
    assert "loopback" in mb.core_get("chief-o2", "standing_orders")


def test_tick_notifies_blocked_once(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    owner = "chief-o3"
    board = b.create_board(owner, "Ops")["id"]
    _blocked(owner, board)
    first = ch.tick(owner)
    second = ch.tick(owner)
    assert any(x["status"] == "blocked" for x in first)
    assert second == []
    assert notes.count(owner) >= 1


def test_routes_registered():
    import routes.assistant as a
    paths = [getattr(r, "path", "") for r in a.router.routes]
    assert "/api/assistant/chief" in paths
    assert "/api/assistant/chief/directive" in paths
