"""Phase 0 shared run board + contract coordination."""
import base64
import json
import os
import subprocess
import sys
import types

from routes import assistant

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _b64(s):
    return base64.b64encode(s.encode()).decode()


def test_board_script_init_post_read(tmp_path):
    script = tmp_path / "board.py"
    script.write_text(assistant._BOARD_SCRIPT, encoding="utf-8")
    contract = assistant._default_contract(
        "run1", "build a thing", [{"name": "a", "task": "do a"}])

    def run(*args):
        r = subprocess.run([sys.executable, str(script), *args],
                           capture_output=True, text=True, check=True)
        return r.stdout

    run("init", "--contract-b64", _b64(contract))
    posted = json.loads(run(
        "post", "--agent", "a1", "--type", "plan",
        "--text-b64", _b64("scope: x"), "--files-b64", _b64('["x.py"]')))
    assert posted["seq"] == 1
    out = json.loads(run("read", "--since", "0", "--limit", "10",
                         "--include-contract"))
    assert out["contract"] == contract
    assert out["events"][0]["agent"] == "a1"
    assert out["events"][0]["text"] == "scope: x"
    assert out["events"][0]["files"] == ["x.py"]


def test_default_contract_has_goal_and_tasks():
    c = assistant._default_contract("r", "make pie", [
        {"name": "chef", "task": "bake"}, {"name": "critic", "task": "taste"}])
    assert "make pie" in c and "chef" in c and "critic" in c
    assert "board_post" in c


def test_board_tools_scoped():
    c = types.SimpleNamespace(terminal_enabled=False, collection="",
                              embedding_model="", mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": []}
    main, _ = assistant._assistant_tool_specs(ctx, c)
    sub, _ = assistant._assistant_tool_specs(
        ctx, c, allow_agents=False, for_subagent=True)
    main_names = {t["function"]["name"] for t in main}
    sub_names = {t["function"]["name"] for t in sub}
    for n in ("board_post", "board_read"):
        assert n in main_names and n in sub_names
    assert "contract_set" in main_names
    assert "contract_set" not in sub_names


def test_board_route_and_ui_contract():
    paths = [getattr(r, "path", "") for r in assistant.router.routes]
    assert "/api/assistant/agents/board" in paths
    with open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8") as f:
        js = f.read()
    assert "_asstOpenBoard" in js
    assert "/api/assistant/agents/board" in js
    with open(os.path.join(HERE, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        tpl = f.read()
    assert 'id="asst-agents-board"' in tpl


def test_board_bulk_select_ui():
    with open(os.path.join(HERE, "ui", "static", "board.js"),
              encoding="utf-8") as f:
        js = f.read()
    for marker in ('data-kb-act="select-all"', "deleteSelectedCards",
                   "/cards/bulk-delete", "kb-selbox", "updateBulk"):
        assert marker in js
    with open(os.path.join(HERE, "ui", "static", "style.css"),
              encoding="utf-8") as f:
        assert ".kb-card.selected" in f.read()


def test_board_menu_bulk_ui():
    with open(os.path.join(HERE, "ui", "static", "board.js"),
              encoding="utf-8") as f:
        js = f.read()
    for marker in ('data-kb-act="board-select-all"',
                   "deleteSelectedBoards",
                   "/boards/bulk-delete",
                   "kb-bm-selbox", "updateBoardBulk"):
        assert marker in js
    with open(os.path.join(HERE, "ui", "static", "style.css"),
              encoding="utf-8") as f:
        assert ".kb-bm-row.selected" in f.read()


def test_board_tools_opt_in_for_subagent():
    granted = types.SimpleNamespace(terminal_enabled=False, collection="",
                                    embedding_model="", mcp_servers=[],
                                    agent_capabilities={"kanban": True})
    ctx = {"terminal_installed": False, "mcp": []}
    sub, _ = assistant._assistant_tool_specs(
        ctx, granted, allow_agents=False, for_subagent=True)
    assert "contract_set" in {t["function"]["name"] for t in sub}


def test_agent_file_grants_kanban():
    from farm_addons import agents
    assert agents.default_capabilities()["kanban"] is False
    assert agents.file_capabilities({"capabilities": ["kanban"]}) == {"kanban": True}
    assert agents.file_capabilities({"capabilities": {"kanban": "false"}}) == {"kanban": False}
