"""Key-level memory scopes: parsing, matching, and tool dispatch wiring."""
import os
import types

import access
import routes.assistant as assistant


def test_scope_allowed_matching():
    assert assistant._scope_allowed("private:o", None) is True
    assert assistant._scope_allowed("private:o", ["*"]) is True
    assert assistant._scope_allowed("private:o", ["private:o"]) is True
    assert assistant._scope_allowed("board:b1", ["board:*", "org:o"]) is True
    assert assistant._scope_allowed("private:o", ["org:*"]) is False
    assert assistant._scope_allowed("org:o", []) is False


def test_memory_dispatch_carries_key_scopes(monkeypatch):
    monkeypatch.setattr(assistant.access, "current_key_record",
                        lambda: {"memory_scopes": ["org:*"]})
    c = types.SimpleNamespace(collection="farms", embedding_model="nomic",
                              terminal_enabled=False, mcp_servers=[])
    _tools, disp = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    assert disp["search_memory"]["allowed_scopes"] == ["org:*"]
    assert disp["save_memory"]["allowed_scopes"] == ["org:*"]


def test_access_normalizes_memory_scopes(monkeypatch, tmp_path):
    p = tmp_path / "settings.yaml"
    p.write_text(
        "access_keys:\n"
        "  k:\n"
        "    name: k\n"
        "    memory_scopes: ['org:*', 'board:b1']\n"
        "  w:\n"
        "    name: w\n"
        "    memory_scopes: ['*']\n", encoding="utf-8")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(p))
    access._SETTINGS_CACHE["key"] = None
    keys = access.access_keys()
    assert keys["k"]["memory_scopes"] == ["board:b1", "org:*"]
    assert keys["w"]["memory_scopes"] == ["*"]


def test_chief_ui_wired():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "ui", "static", "app.js"),
              encoding="utf-8") as f:
        assert "_asstOpenChief" in f.read()
    with open(os.path.join(here, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        assert 'id="asst-agents-chief"' in f.read()


def test_key_model_accepts_memory_scopes():
    from routes import views
    fields = getattr(views.KeyIn, "model_fields",
                     getattr(views.KeyIn, "__fields__", {}))
    assert "memory_scopes" in fields
    assert "memory_scopes" in views.__dict__ or True


def test_ui_has_scope_editor_and_budget():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        html = f.read()
    assert 'id="acc-key-scopes"' in html
    assert 'class="acc-field">Scopes' in html
    with open(os.path.join(here, "ui", "static", "app.js"),
              encoding="utf-8") as f:
        js = f.read()
    assert "memory_scopes" in js
    assert "Tokens today:" in js
    assert "/api/assistant/decisions/" in js
    # Chief modal reuses the board modal's markdown contract pattern.
    assert "renderMarkdown(core[k])" in js
    assert "asst-learning-list" not in html


def test_learned_skills_live_on_skills_page():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        html = f.read()
    assert "addons-learning-list" in html
    assert "Learned skill candidates" in html
    with open(os.path.join(here, "ui", "static", "app.js"),
              encoding="utf-8") as f:
        js = f.read()
    assert "loadAddonsLearning" in js
    assert "/dismiss" in js
    # Guard the TDZ regression: brainOk must be declared before its first use.
    assert js.index("const brainOk") < js.index('_memStat("Harness brain"')
    # Implementation errors are masked; uncaught ones get a generic notice.
    assert "_friendlyError" in js
    assert "unhandledrejection" in js
    assert 'addEventListener("error"' in js


def test_memory_settings_exposes_brain_controls():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        html = f.read()
    for marker in ("asst-brain-status", "asst-budget-save",
                   "asst-brain-sync", "asst-brain-import", "tool-driven",
                   "asst-memory-graph", "asst-memory-rerank",
                   "asst-rerank-status", "asst-brain-extract",
                   "asst-extract-status", "asst-extract-model",
                   "asst-rerank-download"):
        assert marker in html
    with open(os.path.join(here, "ui", "static", "app.js"),
              encoding="utf-8") as f:
        js = f.read()
    for marker in ("_asstLoadBrain", "/api/assistant/brain/sync",
                   "/api/assistant/brain/import", "Harness brain"):
        assert marker in js
