"""Tests for the durable Kanban board store and decomposition helpers."""
import time

import assistant_board as b
import assistant_board_decompose as d


def _card(owner="o", chat="c", title="Task", **kw):
    return b.create_card(owner, chat, title, kw.pop("body", ""), **kw)


def test_crud_and_owner_isolation():
    c = _card(title="A")
    assert c["status"] == "backlog"
    assert b.get_card("o", c["id"])["title"] == "A"
    assert b.get_card("other", c["id"]) == {}
    b.update_card("o", c["id"], title="B", status="ready", priority=3)
    got = b.get_card("o", c["id"])
    assert got["title"] == "B" and got["status"] == "ready" and got["priority"] == 3
    assert b.delete_card("o", c["id"]) is True
    assert b.get_card("o", c["id"]) == {}


def test_claim_busy_heartbeat_release():
    c = _card(status="ready")
    got = b.claim_card("o", c["id"], "a1")
    assert got["status"] == "in_progress" and got["assignee_agent_id"] == "a1"
    try:
        b.claim_card("o", c["id"], "a2")
        assert False, "expected busy"
    except b.BoardError as e:
        assert e.code == "busy"
    hb = b.heartbeat("o", c["id"], "a1")
    assert hb["heartbeat_at"] > 0
    rel = b.release_card("o", c["id"], "a1", "done with it")
    assert rel["status"] == "ready" and rel["assignee_agent_id"] == ""


def test_lease_expiry_reclaims():
    c = _card(status="ready")
    b.claim_card("o", c["id"], "a1", ttl=0.01)
    time.sleep(0.05)
    out = b.reclaim_stale("o")
    assert any(x["id"] == c["id"] for x in out)
    assert b.get_card("o", c["id"])["status"] == "ready"


def test_dependency_propagation_and_epic():
    a = _card(title="A", status="ready")
    bb = _card(title="B", body="", depends_on=[a["id"]])
    assert b.get_card("o", bb["id"])["status"] == "backlog"
    b.claim_card("o", a["id"], "x")
    b.complete_card("o", a["id"], "x", summary="ok")
    assert b.get_card("o", bb["id"])["status"] == "ready"

    epic = _card(title="Epic", body="# One\nA\n\n# Two\nB")
    out = b.decompose_card("o", epic["id"])
    assert out["ok"] and len(out["children"]) == 2
    for ch in out["children"]:
        b.claim_card("o", ch["id"], "x")
        b.complete_card("o", ch["id"], "x", summary="ok")
    assert b.get_card("o", epic["id"])["status"] == "done"


def test_fail_decomposes_after_max_attempts():
    b.set_setting("o", "c", "max_attempts", 1)
    c = _card(title="Big", body="# A\none\n\n# B\ntwo")
    b.set_setting("o", "c", "max_attempts", 3)
    b.fail_card("o", c["id"], "a", "boom")
    got = b.get_card("o", c["id"])
    assert got["status"] in ("in_progress", "blocked")
    kids = b.children("o", c["id"])
    assert kids


def test_activity_order_and_redaction():
    c = _card(title="secret", body="token sk-ABCDEFGHIJK")
    acts = b.list_activity("o", "c")
    assert acts and acts[-1]["action"] in ("card_created", "card_updated")
    assert "sk-ABCDEFGHIJK" not in b.get_card("o", c["id"])["body"]
    seqs = [a["seq"] for a in acts]
    assert seqs == sorted(seqs)


def test_dispatch_capacity_and_dispatcher():
    c = _card(status="ready")
    calls = {}

    def cap(owner, model):
        return 1

    def dispatch(card, model, owner, chat):
        calls["card"] = card["id"]
        return "agent-1"

    b.set_capacity_fn(cap)
    b.set_dispatcher(dispatch)
    out = b.dispatch_card("o", c["id"], model="m1")
    assert out["status"] == "in_progress" and out["assignee_agent_id"] == "agent-1"
    assert calls["card"] == c["id"]

    c2 = _card(status="ready")

    def cap0(owner, model):
        return 0

    b.set_capacity_fn(cap0)
    try:
        b.dispatch_card("o", c2["id"], model="m1")
        assert False, "expected no_capacity"
    except b.BoardError as e:
        assert e.code == "no_capacity"


def test_decompose_helpers():
    cfg = d.DecomposeConfig()
    assert d.should_decompose({"body": "x" * 7000, "decomposition_depth": 0},
                              {}, cfg) == "too_large"
    assert d.should_decompose({"body": ""}, {"attempts": 3}, cfg) == "max_attempts"
    tasks = d.fallback_subtasks({"title": "T", "body": "# one\na\n\n# two\nb"})
    assert len(tasks) >= 2
    assert all(t["title"] for t in tasks)
    seq = d.chain_sequential(tasks)
    assert seq[0]["depends_on"] == [] and seq[1]["depends_on"] == [0]
    steps = [("shell", "h")] * 9
    assert d.detect_loop(steps, cfg) == "loop_detected"
    assert d.detect_loop([("a", "1"), ("b", "2")], cfg) is None
    limited = d.validate_subtasks([{"title": str(i)} for i in range(100)],
                                  d.DecomposeConfig(max_children=5))
    assert len(limited) == 5


def test_review_request_then_pass_lands_card():
    c = _card(status="ready")
    b.claim_card("o", c["id"], "a1")
    b.request_review("o", c["id"], reviewer_agent="rev1",
                     files=["src/x.py"], actor="a1")
    got = b.get_card("o", c["id"])
    assert got["status"] == "review" and got["review_state"] == "pending"
    assert got["reviewer_agent"] == "rev1" and "src/x.py" in got["files"]
    done = b.apply_verdict("o", c["id"], "pass", text="looks good", actor="rev1")
    assert done["status"] == "done" and done["review_state"] == "passed"
    assert done["review_verdict"] == "pass" and done["reviewer_agent"] == ""


def test_review_fail_blocks_and_retry_clears_review():
    c = _card(status="ready")
    b.request_review("o", c["id"], reviewer_agent="rev1", files=["src/x.py"])
    got = b.apply_verdict("o", c["id"], "fail", text="missing test", actor="rev1")
    assert got["status"] == "blocked" and got["review_state"] == "failed"
    retry = b.retry_card("o", c["id"])
    assert retry["review_state"] == "" and retry["review_verdict"] == ""
    assert retry["status"] == "ready"


def test_agent_changed_files_detects_writes():
    from routes import assistant
    assert assistant._agent_changed_files({"steps": []}, {}) == []
    assert assistant._agent_changed_files(
        {"steps": [{"kind": "tool_call", "name": "edit"}]}, {}) != []
    assert assistant._agent_changed_files({}, {"files": ["a.py"]}) == ["a.py"]
