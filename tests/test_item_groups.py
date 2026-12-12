"""Organizational item groups: discovery only, never permissions."""
import asyncio
import os

from farm_addons import aggregator, item_groups


def test_item_groups_crud_and_expand(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    g = item_groups.save_group({
        "kind": "mcp", "id": "coding", "name": "Coding",
        "members": ["github", "filesystem"]})
    assert g["members"] == ["filesystem", "github"]
    assert item_groups.get_group("mcp", "coding")["name"] == "Coding"
    assert [x["id"] for x in item_groups.for_item("mcp", "github")] == ["coding"]
    assert item_groups.expand("mcp", ["group:coding", "direct"]) == [
        "filesystem", "github", "direct"]
    assert item_groups.expand("mcp", ["coding"]) == ["filesystem", "github"]
    assert item_groups.delete_group("mcp", "coding") is True
    assert item_groups.get_group("mcp", "coding") is None


def test_native_group_tools_return_groups(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    item_groups.save_group({
        "kind": "skills", "id": "docs", "name": "Docs",
        "members": ["ui-docs"]})
    out = asyncio.run(aggregator._native_call(
        "farm_group_list", {"kind": "skills"}))
    text = out[0].text
    assert "docs" in text and "ui-docs" in text
