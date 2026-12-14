"""Assistant settings: view the assembled system prompt and append to it.

The settings panel calls `POST /api/assistant/system-prompt` to show exactly
what the model receives for the user's current capabilities, and offers an
expanded editor for the user's appended instructions.
"""
import os
import types

from routes import assistant

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_prompt_preview_route_and_model():
    src = _src(os.path.join("src", "routes", "assistant.py"))
    assert "class PromptIn(pydantic.BaseModel)" in src
    assert '/api/assistant/system-prompt' in src
    assert "_dynamic_system_prompt(ctx, k, request)" in src
    assert "agent: str = \"\"" in src


def test_user_extra_instructions_are_appended(monkeypatch):
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False,
        system_prompt="ALWAYS ANSWER IN PIRATE SPEAK")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "User instructions:\nALWAYS ANSWER IN PIRATE SPEAK" in out
    # and the dynamic base is still there, before the user's add-on
    assert "Markdown is encouraged" in out
    assert out.index("Markdown is encouraged") < out.index("PIRATE")


def test_selected_agent_profile_owns_the_identity_block(monkeypatch):
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant, "_owner", lambda request: "owner")
    monkeypatch.setattr(assistant, "_store_key", lambda request: "key")
    monkeypatch.setattr(assistant, "_load_settings",
                        lambda owner, key: {"assistant_name": "Farm"})
    seen = {}

    def fake_profile(owner, key, agent_id, extra=None, include_team=False):
        seen["agent_id"] = agent_id
        return {"id": agent_id, "system": "You are a patient roleplay narrator."}

    monkeypatch.setattr(assistant, "_agent_profile", fake_profile)
    c = types.SimpleNamespace(
        agent="roleplay", collection="", embedding_model="", skills=[],
        mcp_servers=[], pinned_docs=[], terminal_enabled=False,
        system_prompt="Stay in character.")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert seen["agent_id"] == "roleplay"
    assert out.startswith("You are a patient roleplay narrator.")
    assert "User instructions:\nStay in character." in out
    assert "You are the Llama RPC Farm assistant." not in out


def test_frontend_prompt_inspector_contract():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "function _asstOpenSystemPrompt" in js
    assert "function _asstFetchSystemPrompt" in js
    assert "/api/assistant/system-prompt" in js
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    assert 'id="asst-system-expand"' in tpl
    assert 'id="asst-system"' in tpl
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".sp-modal" in css
    assert ".sp-preview" in css


def test_terminal_harness_gets_tui_specific_formatting(monkeypatch):
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    ctx = {"skills": [], "mcp": [], "terminal_installed": False}
    req = types.SimpleNamespace(headers={"user-agent": "llama-harness-tui/1"})
    out = assistant._dynamic_system_prompt(ctx, c, req)
    assert "terminal Harness" in out
    assert "avoid tables wider than three columns" in out
    assert "fenced code" in out


def test_context_prompt_is_selected_and_catalog_free(monkeypatch):
    monkeypatch.setattr(assistant.scoping, "tool_allowed", lambda ns, t: t != "blocked")
    ctx = {
        "skills": [
            {"slug": "s1", "name": "Skill One", "description": "does one"},
            {"slug": "s2", "name": "Skill Two", "description": "does two"},
        ],
        "mcp": [
            {"namespace": "alpha", "instructions": "Alpha instructions.",
             "tools": [{"name": "one"}, {"name": "blocked"}, {"name": "two"}]},
            {"namespace": "beta", "instructions": "",
             "tools": [{"name": "three"}]},
        ],
    }
    out = assistant._context_prompt(ctx, True, True, ["s1"], ["alpha"])
    assert "Selected Skills: 1" in out
    assert "skill_list" in out
    assert "Skill One" not in out
    assert "Skill Two" not in out
    assert "- alpha (2 tools)" in out
    assert "mcp_server_instructions" in out
    assert "Alpha instructions." not in out
    assert "beta" not in out
    assert "alpha__one" not in out
    assert "alpha__blocked" not in out


def test_mcp_instructions_are_lazy_tool_metadata():
    c = types.SimpleNamespace(
        terminal_enabled=False, mcp_servers=["alpha"], plugin_tools=[],
        collection="", embedding_model="", skills=[])
    ctx = {"mcp": [{
        "namespace": "alpha", "status": "connected",
        "instructions": "Alpha instructions.",
        "tools": [],
    }]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = [t["function"]["name"] for t in tools]
    assert "mcp_server_instructions" in names
    assert dispatch["mcp_server_instructions"]["instructions"] == {
        "alpha": "Alpha instructions."}


def test_skill_descriptions_are_lazy_tool_metadata():
    c = types.SimpleNamespace(
        terminal_enabled=False, mcp_servers=[], plugin_tools=[],
        collection="", embedding_model="", skills=["s1"])
    ctx = {"mcp": [], "skills": [
        {"slug": "s1", "name": "Skill One", "description": "does one"},
        {"slug": "s2", "name": "Skill Two", "description": "does two"},
    ]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = [t["function"]["name"] for t in tools]
    assert "skill_list" in names and "skill" in names
    assert dispatch["skill_list"]["skills"] == [
        {"slug": "s1", "name": "Skill One", "description": "does one"}]
