import os
import sys
import zipfile
import io

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import assistant_automation  # noqa: F401 ensure src import path setup
from farm_addons import prompts


def test_prompt_create_list_render_and_delete(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    slug = prompts.create_prompt(
        "Code review", "Review a diff", "Review this:\n\n$ARGUMENTS",
        tags=["code"], source="test")
    assert slug == "code-review"
    items = prompts.list_prompts()
    assert any(p["slug"] == slug for p in items)
    assert prompts.render_prompt(slug, "diff.patch").strip().endswith("diff.patch")
    assert prompts.delete_prompt(slug) is True
    assert prompts.get_prompt(slug) is None


def test_prompt_ownership_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    a = prompts.create_prompt("Mine", "private", "hello")
    prompts.set_owner(a, "sk-a", "A")
    shared = prompts.create_prompt("Shared", "shared", "hello")
    rec = {"admin": False, "prompts": None}
    allowed = prompts.scope_for_record(rec, "sk-a")
    assert a in allowed and shared in allowed
    assert "other" not in allowed
    rec2 = {"admin": False, "prompts": [shared]}
    assert prompts.scope_for_record(rec2, "sk-a") == {shared, a}
    assert prompts.scope_for_record({"admin": True, "prompts": []}, "x") is None


def test_prompt_zip_install(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("one.md", "---\nname: One\ndescription: first\n---\n\nHello $ARGUMENTS")
    installed, errors = prompts.install_zip_bytes(buf.getvalue())
    assert installed == ["one"] and errors == []
    assert prompts.render_prompt("one", "x").strip() == "Hello x"
