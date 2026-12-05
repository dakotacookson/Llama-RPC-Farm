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
    board = assistant_board.get_board(owner, chat)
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


def test_board_is_owner_global_across_chats():
    owner = "owner-g"

    async def run(tool, args, chat="chat-A"):
        return await asst._handle_kanban_tool(tool, args, None, owner, chat)

    asyncio.run(run("board_create", {"chat_id": "chat-A", "cards": [{"title": "Card A"}]}))
    asyncio.run(run("board_create", {"chat_id": "chat-B", "cards": [{"title": "Card B"}]}))
    out = asyncio.run(run("board_list", {}, "chat-B"))
    assert "all chats" in out and "Card A" in out and "Card B" in out

    # Legacy board_post/read now use the same global Kanban store.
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
