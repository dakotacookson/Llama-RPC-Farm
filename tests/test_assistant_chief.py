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
    b.update_card(owner, card["id"], status="blocked")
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
    assert "budget" in s and s["decisions"] == []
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


def test_review_lane_writes_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    owner = "chief-review"
    board = b.create_board(owner, "Ops")["id"]
    _blocked(owner, board)
    monkeypatch.setattr(ch, "_target", lambda o: {
        "model": "m", "base": "http://x", "headers": {}})
    monkeypatch.setattr(ch, "_review_completion",
                        lambda p, m, base, h: "plan: retry the blocked card")
    text = ch.review(owner, force=True)
    assert text and "retry" in text
    assert notes.count(owner) >= 1


def test_review_respects_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    import assistant_budget
    owner = "chief-review-broke"
    assistant_budget.set_limit(owner, 1)
    assistant_budget.record(owner, prompt=10)
    monkeypatch.setattr(ch, "_owner_token", lambda o: "tok")
    called = []
    monkeypatch.setattr(ch, "_review_completion",
                        lambda *a: called.append(1) or "should not run")
    assert ch.review(owner, force=True) is None
    assert called == []


def test_review_target_gateway(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(ch, "_owner_token", lambda o: "tok")
    import routes.assistant as A
    monkeypatch.setattr(A, "_load_settings",
                        lambda o, k: {"chat_model": "m"})
    monkeypatch.setattr(A, "_gateway_url", lambda base: "http://gw")
    t = ch._target("o")
    assert t["model"] == "m" and t["base"] == "http://gw"


def test_review_target_cloud(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(ch, "_owner_token", lambda o: "tok")
    import routes.assistant as A
    import secrets_vault
    monkeypatch.setattr(A, "_load_settings",
                        lambda o, k: {"chat_model": "ollama:glm-5.2"})
    monkeypatch.setattr(secrets_vault, "get_ollama_api_key", lambda o: "ck")
    t = ch._target("o")
    assert t["model"] == "glm-5.2"
    assert t["base"] == A.OLLAMA_CLOUD_BASE
    assert "ck" in t["headers"]["authorization"]


def test_review_target_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(ch, "_owner_token", lambda o: "tok")
    import routes.assistant as A
    monkeypatch.setattr(A, "_load_settings",
                        lambda o, k: {"chat_model": "prov:p1:m"})
    monkeypatch.setattr(A, "_provider_for_model", lambda o, k, m: {
        "model": "m", "base_url": "http://p", "api_key": "pk"})
    t = ch._target("o")
    assert t["base"] == "http://p"
    assert "pk" in t["headers"]["authorization"]
