"""Tests for the main-chat kanban tools, scheduler and notifier."""
import asyncio

import assistant_board
import assistant_board_scheduler
import assistant_notify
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
    ids = [c["id"] for c in board["cards"]]
    out = asyncio.run(run("board_list", {}))
    assert "A" in out and "B" in out
    out = asyncio.run(run("board_update", {"id": ids[0], "priority": 3}))
    assert "updated" in out
    a = assistant_board.claim_card(owner, ids[0], "x")
    assistant_board.complete_card(owner, ids[0], "x", summary="ok")
    assert assistant_board.get_card(owner, ids[1])["status"] == "ready"
    # review + land
    assistant_board.update_card(owner, ids[1], status="review")
    out = asyncio.run(run("board_land", {"id": ids[1]}))
    assert "landed" in out
    assert assistant_board.get_card(owner, ids[1])["status"] == "done"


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


def test_notifier_without_webhook_is_noop():
    assert asyncio.run(assistant_notify.emit("nobody", {"type": "card_completed"})) is False


def test_loop_limits_defaults():
    rounds, same = asst._loop_limits("nobody", "")
    assert rounds >= 1 and same >= 1
