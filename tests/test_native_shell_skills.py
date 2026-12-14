"""A chat on the farm (or a companion) machine gets a shell there and runs
skill scripts there, never through the Open Terminal sandbox."""
import os
import types

from routes import assistant


def _c(terminal=False):
    return types.SimpleNamespace(terminal_enabled=terminal, collection="",
                                 embedding_model="", mcp_servers=[], skills=None)


def _names(tools):
    return {t["function"]["name"] for t in tools}


def test_farm_machine_gets_run_terminal_with_toggle_off():
    ctx = {"terminal_installed": True, "mcp": []}
    tools, dispatch = assistant._assistant_tool_specs(ctx, _c(False), farm_native=True)
    assert "run_terminal" in _names(tools)
    assert dispatch["run_terminal"]["farm_native"] is True


def test_companion_gets_run_terminal_with_toggle_off():
    ctx = {"terminal_installed": False, "mcp": []}
    tools, _ = assistant._assistant_tool_specs(ctx, _c(False), companion=True)
    assert "run_terminal" in _names(tools)


def test_sandbox_still_needs_toggle():
    ctx = {"terminal_installed": True, "mcp": []}
    off, _ = assistant._assistant_tool_specs(ctx, _c(False))
    on, _ = assistant._assistant_tool_specs(ctx, _c(True))
    assert "run_terminal" not in _names(off)
    assert "run_terminal" in _names(on)


def test_native_shell_helper():
    assert assistant._native_shell({"terminal_target": "farm",
                                    "farm_native_admin": True}) == "farm"
    assert assistant._native_shell({"terminal_target": "farm"}) == ""
    assert assistant._native_shell({"terminal_target": "companion",
                                    "desktop_agent_connected": True}) == "companion"
    assert assistant._native_shell({"terminal_target": "sandbox",
                                    "farm_native_admin": True}) == ""


def test_farm_prompt_names_backend_and_skills_store(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant.skills, "store_dir", lambda: str(tmp_path))
    c = types.SimpleNamespace(collection="", embedding_model="", skills=[],
                              mcp_servers=[], pinned_docs=[],
                              terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False,
         "terminal_target": "farm", "farm_native_admin": True}, c, None)
    assert "Active terminal backend: farm native shell" in out
    assert "Farm Skills store on this host: " + str(tmp_path) in out


def test_subagent_prompt_names_farm_not_sandbox():
    c = types.SimpleNamespace(terminal_enabled=True, collection="",
                              embedding_model="", mcp_servers=[], skills=[])
    agent = {"task": "x", "name": "a"}
    out = assistant._agent_system_prompt(
        agent, {"farm_native": True, "terminal_installed": True}, c)
    assert "run_terminal on the farm host" in out
    assert "Open Terminal sandbox" not in out


def test_skill_note_points_at_store(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.skills, "store_dir", lambda: str(tmp_path))
    files = ["SKILL.md", "scripts/check.sh"]
    farm = assistant._skill_run_note("homelab", files, "farm")
    assert "cwd=" + os.path.join(str(tmp_path), "homelab") in farm
    sb = assistant._skill_run_note("homelab", files, "sandbox")
    assert "machine_select" in sb and "does not have them" in sb
    assert assistant._skill_run_note("homelab", ["SKILL.md"], "farm") == ""


def test_subagent_on_farm_does_not_start_sandbox():
    src = open(os.path.join(os.path.dirname(__file__), "..", "src", "routes",
                            "assistant.py"), encoding="utf-8").read()
    assert ('(not companion) and not ctx.get("farm_native")\n'
            '            and c.terminal_enabled') in src
    assert 'and not (ctx or {}).get("farm_native")):' in src
