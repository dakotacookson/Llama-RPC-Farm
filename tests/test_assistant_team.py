"""Developer software-team registry and staged board pipeline."""
import asyncio
import types

import assistant_board
import assistant_team
import routes.assistant as asst


def test_team_files_load_with_aliases():
    roles = assistant_team.team_profiles()
    ids = {r["id"] for r in roles}
    assert {"project-manager", "developer", "qe", "secops",
            "docs-site-writer", "web-designer", "code-reviewer"} <= ids
    pm = assistant_team.team_profile("pm")
    tester = assistant_team.team_profile("tester")
    security = assistant_team.team_profile("security_expert")
    assert pm and pm["id"] == "project-manager" and pm["system"]
    assert tester and tester["id"] == "qe"
    assert security and security["id"] == "secops"
    assert any(r["action"] == "edit" and r["effect"] == "deny"
               for r in pm["permissions"])
    assert [r["id"] for r in assistant_team.pipeline_roles()] == [
        "project-manager", "developer", "qe", "secops",
        "project-manager"]


def test_team_profiles_are_opt_in(monkeypatch):
    owner = "team-owner-profiles"
    monkeypatch.setattr(asst, "_control_identity", lambda: False)
    plain = {p["id"] for p in asst._agent_profiles(owner, "")}
    assert "project-manager" not in plain
    gated = {p["id"] for p in asst._agent_profiles(owner, "", include_team=True)}
    assert "project-manager" in gated and "qe" in gated


def test_software_team_seeds_staged_board(monkeypatch):
    owner = "team-owner-pipeline"
    board = assistant_board.create_board(owner, "Pipeline")
    spawned = []

    async def fake_spawn(card, request, model=""):
        spawned.append(card["id"])
        return "agent-pm"

    monkeypatch.setattr(asst, "_control_identity", lambda: True)
    monkeypatch.setattr(asst, "_board_spawn_for_request", fake_spawn)

    out = asyncio.run(asst._handle_kanban_tool(
        "software_team",
        {"goal": "Ship a tested login flow", "board_id": board["id"]},
        None, owner, "chat-x"))
    assert "Started software team" in out
    cards = sorted(
        assistant_board.get_board(owner, board["id"])["cards"],
        key=lambda c: c["order_idx"])
    assert len(cards) == 5
    assert [c["agent_profile"] for c in cards] == [
        "project-manager", "developer", "qe", "secops",
        "project-manager"]
    assert cards[0]["status"] == "ready"
    assert all(c["status"] == "backlog" for c in cards[1:])
    for prev, cur in zip(cards, cards[1:]):
        assert cur["depends_on"] == [prev["id"]]
    assert spawned == [cards[0]["id"]]
    assert assistant_board.get_settings(
        owner, board["id"])["auto_dispatch"] is True
    assert all("Project goal" in c["body"] for c in cards)


def test_card_agent_profile_round_trips():
    owner = "team-owner-card"
    card = assistant_board.create_card(
        owner, "default", "Test card", agent_profile="qe")
    assert card["agent_profile"] == "qe"
    got = assistant_board.get_card(owner, card["id"])
    assert got["agent_profile"] == "qe"


def test_spawn_agents_mirrors_role_to_board(monkeypatch):
    owner = "team-owner-spawn"
    board = assistant_board.create_board(owner, "Spawn")
    c = types.SimpleNamespace(model="chat-model", chat_id="chat-x", messages=[])
    spawned = []

    monkeypatch.setattr(asst, "_owner", lambda request: owner)
    monkeypatch.setattr(asst, "_store_key", lambda request: "")
    monkeypatch.setattr(asst, "_control_identity", lambda: True)
    monkeypatch.setattr(asst, "_board_get", lambda o, ch: None)
    monkeypatch.setattr(asst, "_resolve_agent_model",
                        lambda override, default, o: (override or default, ""))
    monkeypatch.setattr(asst, "_check_cloud_model", lambda model, o: None)
    monkeypatch.setattr(asst.assistant_agents, "subagent_capacity", lambda m: 5)
    monkeypatch.setattr(asst.assistant_agents, "active_ids", lambda o: [])
    monkeypatch.setattr(asst.assistant_agents, "create",
                        lambda o, k, name, model, task, parent_chat="": {
                            "id": "agent-role", "name": name, "model": model,
                            "task": task, "parent_chat": parent_chat})
    monkeypatch.setattr(asst.assistant_agents, "spawn",
                        lambda a, fn: spawned.append(a["id"]))
    monkeypatch.setattr(asst.assistant_board, "current_board", lambda o: board["id"])

    out = asyncio.run(asst._handle_agent_tool(
        "spawn_agents",
        {"tasks": [{"task": "verify the login flow", "agent": "tester"}]},
        {}, c, None, {}, "user", "session"))
    assert "started 1 sub-agent" in out
    cards = assistant_board.get_board(owner, board["id"])["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["agent_profile"] == "qe"
    assert card["assignee_model"] == "chat-model"
    assert card["assignee_agent_id"] == "agent-role"
    assert card["status"] == "in_progress"
    assert spawned == ["agent-role"]


def test_spawn_agents_without_board_runs_unmirrored(monkeypatch):
    owner = "team-owner-no-board"
    c = types.SimpleNamespace(model="chat-model", chat_id="chat-y", messages=[])
    spawned = []

    monkeypatch.setattr(asst, "_owner", lambda request: owner)
    monkeypatch.setattr(asst, "_store_key", lambda request: "")
    monkeypatch.setattr(asst, "_control_identity", lambda: True)
    monkeypatch.setattr(asst, "_board_get", lambda o, ch: None)
    monkeypatch.setattr(asst, "_resolve_agent_model",
                        lambda override, default, o: (override or default, ""))
    monkeypatch.setattr(asst, "_check_cloud_model", lambda model, o: None)
    monkeypatch.setattr(asst.assistant_agents, "subagent_capacity", lambda m: 5)
    monkeypatch.setattr(asst.assistant_agents, "active_ids", lambda o: [])
    monkeypatch.setattr(asst.assistant_agents, "create",
                        lambda o, k, name, model, task, parent_chat="": {
                            "id": "agent-noboard", "name": name, "model": model,
                            "task": task, "parent_chat": parent_chat})
    monkeypatch.setattr(asst.assistant_agents, "spawn",
                        lambda a, fn: spawned.append(a["id"]))
    monkeypatch.setattr(asst.assistant_board, "current_board", lambda o: "")

    out = asyncio.run(asst._handle_agent_tool(
        "spawn_agents",
        {"tasks": [{"task": "run without a board"}]},
        {}, c, None, {}, "mcp", "session"))
    assert "started 1 sub-agent" in out
    assert "board:" not in out
    assert spawned == ["agent-noboard"]
