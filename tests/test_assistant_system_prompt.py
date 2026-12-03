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
