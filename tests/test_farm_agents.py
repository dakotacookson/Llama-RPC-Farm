"""Private custom-agent farm addon store and profile integration."""
import pytest

import routes.assistant as asst
from farm_addons import agents as store


@pytest.fixture()
def agent_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_custom_agent_is_private_and_round_trips(agent_dir, monkeypatch):
    monkeypatch.setattr(asst, "_agents_addon_allowed", lambda key: True)
    monkeypatch.setattr(asst, "_agents_allow", lambda key: None)
    slug = store.create_agent(
        "My Helper", "Checks small things", "# My Helper\n\nDo the checks.",
        model="", edit="deny", terminal="ask")
    store.set_owner(slug, "token-a", "Alice")
    mine = store.get_agent(slug, "token-a")
    assert mine and mine["id"] == "my-helper"
    assert mine["name"] == "My Helper" and mine["system"]
    assert mine["model"] == ""
    assert {"action": "edit", "resource": "*",
            "effect": "deny"} in mine["permissions"]
    assert store.get_agent(slug, "token-b") is None
    assert store.list_agents("token-b") == []

    prof = asst._agent_profile("owner-x", "token-a", "my-helper")
    assert prof and prof["custom"] is True
    assert prof["id"] == "my-helper"

    store.save_agent(slug, "---\ndescription: Updated\nmode: subagent\n---\n\nNew body\n")
    updated = store.get_agent(slug, "token-a")
    assert updated["description"] == "Updated" and "New body" in updated["system"]
    assert store.delete_agent(slug) is True
    assert store.get_agent(slug, "token-a") is None


def test_builtin_agents_are_read_only(agent_dir):
    with pytest.raises(ValueError):
        store.create_agent("developer", "override",
                           "# Developer\n\nNope.")
    assert store.delete_agent("developer") is False
    assert store.is_builtin("project-manager") is True


def test_agent_write_tools_create_update_delete(agent_dir, monkeypatch):
    import asyncio

    monkeypatch.setattr(asst, "_agents_addon_allowed", lambda key: True)
    monkeypatch.setattr(asst, "_agents_allow", lambda key: None)

    async def allow(*args, **kwargs):
        return ""

    monkeypatch.setattr(asst, "_permission_gate", allow)
    spec = {"kind": "agent_write", "tool": "agent_create"}
    out = asyncio.run(asst._execute_tool_text(
        "agent_create",
        {"name": "Release Checker", "description": "Checks releases",
         "body": "Verify the release.", "edit": "deny", "terminal": "ask"},
        spec, "u", "s", owner="owner-tool", store_key="token-tool"))
    assert "created private agent release-checker" in out
    assert asst._agent_profile("owner-tool", "token-tool",
                               "release-checker")["description"] == "Checks releases"

    out = asyncio.run(asst._execute_tool_text(
        "agent_update",
        {"slug": "release-checker",
         "content": "---\ndescription: Updated\ndescription2: x\n---\n\nBody\n"},
        {"kind": "agent_write", "tool": "agent_update"},
        "u", "s", owner="owner-tool", store_key="token-tool"))
    assert "updated agent release-checker" in out

    out = asyncio.run(asst._execute_tool_text(
        "agent_delete", {"slug": "release-checker"},
        {"kind": "agent_write", "tool": "agent_delete"},
        "u", "s", owner="owner-tool", store_key="token-tool"))
    assert "deleted agent release-checker" in out
