"""Tests for the main-chat kanban tools, scheduler and notifier."""
import asyncio

import assistant_board
import assistant_board_scheduler
import routes.assistant as asst


def test_kanban_tools_create_list_update_land():
    owner, chat = "owner-k", "chat-k"

    async def run(tool, args):
        return await asst._handle_kanban_tool(tool, args, None, owner, chat)

    out = asyncio.run(run("board_create", {
        "chat_id": chat,
        "cards": [
            {"title": "A", "status": "ready", "body": "a"},
            {"title": "B", "depends_on": [0], "body": "b"},
        ],
    }))
    assert "created" in out
    board = assistant_board.get_board(
        owner, assistant_board.current_board(owner))
    assert len(board["cards"]) == 2
    by_title = {c["title"]: c for c in board["cards"]}
    a = by_title["A"]
    b = by_title["B"]
    out = asyncio.run(run("board_list", {}))
    assert "A" in out and "B" in out
    out = asyncio.run(run("board_update", {"id": a["id"], "priority": 3}))
    assert "updated" in out
    assistant_board.claim_card(owner, a["id"], "x")
    assistant_board.complete_card(owner, a["id"], "x", summary="ok")
    assert assistant_board.get_card(owner, b["id"])["status"] == "ready"
    # review + land
    assistant_board.update_card(owner, b["id"], status="review")
    out = asyncio.run(run("board_land", {"id": b["id"]}))
    assert "landed" in out
    assert assistant_board.get_card(owner, b["id"])["status"] == "done"


def test_scheduler_dispatches_ready_cards():
    owner, chat = "owner-s", "chat-s"
    assistant_board.set_setting(owner, chat, "auto_dispatch", True)
    card = assistant_board.create_card(owner, chat, "Scheduled", status="ready")
    called = {}

    async def fake(c, model, o, ch):
        called["id"] = c["id"]
        assistant_board.claim_card(o, c["id"], agent_id="auto-agent")

    assistant_board.set_owner_dispatcher(owner, fake, ttl=60)
    asyncio.run(assistant_board_scheduler.tick())
    assert called.get("id") == card["id"]
    got = assistant_board.get_card(owner, card["id"])
    assert got["status"] == "in_progress"
    assert got["assignee_agent_id"] == "auto-agent"


def test_board_alert_uses_builtin_inbox():
    import assistant_notifications
    asyncio.run(asst._board_alert("owner-n", "card-1", "Card", "done", "summary"))
    notes = assistant_notifications.list_for("owner-n")
    assert notes and notes[0].get("card_id") == "card-1"
    assert notes[0].get("target") == "board"


def test_loop_limits_defaults():
    rounds, same = asst._loop_limits("nobody", "")
    assert rounds >= 1 and same >= 1


def test_boards_scope_tools_and_owner_global():
    owner = "owner-g"

    async def run(tool, args, chat="chat-A"):
        return await asst._handle_kanban_tool(tool, args, None, owner, chat)

    first = assistant_board.create_board(owner, "Work")
    assistant_board.set_current_board(owner, first["id"])
    asyncio.run(run("board_create", {"cards": [{"title": "Card A"}]}))
    out = asyncio.run(run("board_list", {}))
    assert first["id"] in out and "Card A" in out

    second = assistant_board.create_board(owner, "Personal")
    assistant_board.set_current_board(owner, second["id"])
    asyncio.run(run("board_create", {"cards": [{"title": "Card B"}]}))
    out = asyncio.run(run("board_list", {}))
    assert second["id"] in out and "Card B" in out and "Card A" not in out
    out = asyncio.run(run("board_list", {"board_id": "all"}))
    assert "Card A" in out and "Card B" in out

    # Legacy board_post/read follow the current board.
    asyncio.run(asst._handle_board_tool(
        "board_post", {"type": "plan", "text": "global note"},
        owner, "", "u", "s", agent_name="agent-g"))
    out = asyncio.run(asst._handle_board_tool(
        "board_read", {"include_contract": True}, owner, "", "u", "s"))
    assert "global note" in out

    asyncio.run(run("board_contract", {"text": "global contract"}, "chat-A"))
    out = asyncio.run(asst._handle_board_tool(
        "board_read", {"include_contract": True}, owner, "", "u", "s"))
    assert "global contract" in out

    assistant_board.set_current_board(owner, first["id"])
    out = asyncio.run(asst._handle_board_tool(
        "board_read", {"include_contract": True}, owner, "", "u", "s"))
    assert "global note" not in out and "global contract" not in out
    out = asyncio.run(run("board_list", {}))
    assert "Card A" in out and "Card B" not in out


def test_dynamic_round_budget_scales_with_task():
    small = asst._dynamic_round_budget("unknown-model", "hi")
    big = asst._dynamic_round_budget("unknown-model", "x" * 6000)
    assert 12 <= small < big <= 160


def test_self_heal_splits_on_round_limit(monkeypatch):
    owner, key = "owner-h", ""
    card = assistant_board.create_card(
        owner, "chat-h", "Big", "# One\na\n\n# Two\nb\n\n# Three\nc",
        status="in_progress")
    agent = {"id": "agent-h", "owner": owner, "store_key": key,
             "board_card_id": card["id"], "name": "card"}
    spawned = []

    async def fake_planner(*a, **k):
        return ""

    async def fake_spawn(child, *a, **k):
        spawned.append(child["id"])
        return "child-agent"

    monkeypatch.setattr(asst, "_planner_chat", fake_planner)
    monkeypatch.setattr(asst, "_board_spawn_card", fake_spawn)
    ok = asyncio.run(asst._self_heal_card(
        agent, {}, None, {}, "u", "s", False,
        "tool_round_limit: agent exceeded its round budget"))
    assert ok is True
    kids = assistant_board.children(owner, card["id"])
    assert len(kids) >= 2
    assert spawned


def test_board_list_and_create_tools():
    owner = "owner-board-tools"

    async def run(tool, args):
        return await asst._handle_kanban_tool(tool, args, None, owner, "")

    out = asyncio.run(run("board_list_boards", {}))
    assert "Main" in out and "current board:" in out
    out = asyncio.run(run("board_new", {"name": "Payments"}))
    assert "created board" in out and "selected" in out
    boards = assistant_board.list_boards(owner)
    assert [b["name"] for b in boards] == ["Main", "Payments"]
    cur = assistant_board.current_board(owner)
    assert any(b["id"] == cur and b["name"] == "Payments" for b in boards)
    assert assistant_board.get_settings(owner, cur)["auto_dispatch"] is True
    out = asyncio.run(run("board_list_boards", {}))
    assert "Payments" in out and "current" in out


def test_scheduler_respects_card_dependencies():
    owner, chat = "owner-sched-dep", "board-sched-dep"
    assistant_board.set_setting(owner, chat, "auto_dispatch", True)
    a = assistant_board.create_card(owner, chat, "A", status="ready")
    b = assistant_board.create_card(owner, chat, "B", depends_on=[a["id"]])
    c = assistant_board.create_card(owner, chat, "C", status="ready")
    d = assistant_board.create_card(owner, chat, "D", depends_on=[c["id"]])
    called = []

    async def fake(card, model, o, ch):
        called.append(card["id"])
        assistant_board.claim_card(o, card["id"], agent_id="auto")

    assistant_board.set_owner_dispatcher(owner, fake, ttl=60)
    asyncio.run(assistant_board_scheduler.tick())
    assert set(called) == {a["id"], c["id"]}
    assert assistant_board.get_card(owner, b["id"])["status"] == "backlog"
    assert assistant_board.get_card(owner, d["id"])["status"] == "backlog"

    assistant_board.complete_card(owner, a["id"], "auto", summary="ok")
    assistant_board.complete_card(owner, c["id"], "auto", summary="ok")
    assert assistant_board.get_card(owner, b["id"])["status"] == "ready"
    assert assistant_board.get_card(owner, d["id"])["status"] == "ready"
    called.clear()
    asyncio.run(assistant_board_scheduler.tick())
    assert set(called) == {b["id"], d["id"]}


def test_resume_in_progress_after_restart():
    owner, chat = "owner-resume", "board-resume"
    card = assistant_board.create_card(owner, chat, "Interrupted", status="ready")
    assistant_board.claim_card(owner, card["id"], agent_id="old-agent")
    assert assistant_board.get_card(owner, card["id"])["status"] == "in_progress"
    assert assistant_board.resume_in_progress() >= 1
    got = assistant_board.get_card(owner, card["id"])
    assert got["status"] == "ready" and got["assignee_agent_id"] == ""


def test_owner_token_recovers_key_for_auto_dispatch(monkeypatch):
    import hashlib
    token = "sk-auto-resume"
    owner = hashlib.sha256(("assistant:" + token).encode()).hexdigest()[:16]
    monkeypatch.setattr(assistant_board_scheduler.access, "access_keys",
                        lambda: {token: {"name": "auto"}})
    assert assistant_board_scheduler._owner_token(owner) == token
    assert assistant_board_scheduler._owner_token("console") == ""
    assert assistant_board_scheduler._owner_token("missing") is None


def test_land_in_progress_card_when_lease_is_clear():
    owner, chat = "owner-land", "chat-land"
    card = assistant_board.create_card(owner, chat, "Ready to land",
                                       status="in_progress")
    out = asyncio.run(asst._handle_kanban_tool(
        "board_land", {"id": card["id"]}, None, owner, chat))
    assert "landed" in out
    assert assistant_board.get_card(owner, card["id"])["status"] == "done"
