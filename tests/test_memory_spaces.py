"""Memory is per person: no pools, no shared collections or vault.

Each key gets its own brain, its own Qdrant collections (assistant, agents,
code index) and its own vault space People/<person>/. Old memory_pools /
memory / qdrant grants in settings are ignored. Only an admin with the
Unrestricted chip on browses everyone's memory (management view); chats and
"wipe my memory" stay on the caller's own memory even for admins.
"""
import contextvars
import os

import pytest
import yaml
from starlette.requests import Request

import access
import memory_spaces


KEYS = {
    "tok-dad": {"name": "dad", "models": [],
                "memory_pools": ["*"], "qdrant": ["zazi-assistant-farm"]},
    "tok-zazi": {"name": "zazi", "models": [], "admin": True,
                 "unrestricted": True},
    "tok-strict": {"name": "boss", "models": [], "admin": True,
                   "unrestricted": False},
}


@pytest.fixture
def farm(monkeypatch, tmp_path):
    p = tmp_path / "settings.yaml"
    yaml.safe_dump({"access_keys": KEYS}, open(p, "w"))
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(p))
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(memory_spaces, "vault_root", lambda: str(vault))
    monkeypatch.setattr(memory_spaces, "_login_for_token", lambda _tok: "")
    import secrets_vault
    monkeypatch.setattr(secrets_vault, "list_web_logins", lambda: [])
    memory_spaces._PERSON_CACHE.clear()
    access._PERSON_CACHE.clear()
    return vault


def _req(token):
    return Request({"type": "http", "method": "GET", "path": "/",
                    "headers": [(b"authorization",
                                 ("Bearer " + token).encode())],
                    "client": ("10.0.0.9", 0)})


def _as(token, fn):
    """Run fn(request) with the identity the gate would set for token."""
    req = _req(token)

    def run():
        access.restrict_scope_from_key(req.scope, token)
        return fn(req)
    return contextvars.copy_context().run(run)


def test_old_pool_grants_are_ignored(farm):
    rec = access.access_keys()["tok-dad"]
    assert rec["memory_pools"] == [] and rec["memory_all"] is False
    allow = _as("tok-dad", lambda r: access.request_memory_allow(r, "qdrant"))
    assert allow is not None
    assert "zazi-assistant-farm" not in allow
    assert "dad-assistant-farm" in allow
    assert _as("tok-dad",
               lambda r: access.request_memory_allow(r, "obsidian")) == set()


def test_owner_maps_to_person(farm):
    owner = memory_spaces.owner_for_token("tok-dad")
    assert memory_spaces.person_for_owner(owner) == "dad"
    assert memory_spaces.person_for_owner("console") == "console"
    assert memory_spaces.person_for_owner("feedbeef00000000") == "feedbeef00000000"


def test_agent_collections_are_per_person(farm):
    dad = memory_spaces.owner_for_token("tok-dad")
    zazi = memory_spaces.owner_for_token("tok-zazi")
    assert (memory_spaces.agent_collection(dad, "developer")
            != memory_spaces.agent_collection(zazi, "developer"))
    mem = memory_spaces.personal_agent_memory(
        {"mode": "isolated", "scope": "agent:developer",
         "collection": "agent-developer", "obsidian_folder": "Agents/developer"},
        dad)
    assert mem["collection"] == "dad-agent-developer"
    assert mem["obsidian_folder"] == "Agents/developer"  # inside dad's space
    owned = _as("tok-dad", memory_spaces.owned_collections)
    assert "dad-agent-developer" in owned
    assert "zazi-agent-developer" not in owned


def test_admin_management_view_follows_unrestricted_chip(farm):
    assert _as("tok-zazi", lambda r: access.request_memory_allow(r, "qdrant")) is None
    assert _as("tok-zazi", memory_spaces.sees_everything) is True
    strict = _as("tok-strict", lambda r: access.request_memory_allow(r, "qdrant"))
    assert strict is not None and "dad-assistant-farm" not in strict
    assert _as("tok-strict", memory_spaces.sees_everything) is False


def test_chats_only_use_own_collections_even_for_admin(farm):
    from routes.assistant import _qdrant_lane_ok
    assert _as("tok-zazi", lambda r: _qdrant_lane_ok("zazi-assistant-farm", r))
    assert not _as("tok-zazi", lambda r: _qdrant_lane_ok("dad-assistant-farm", r))
    assert not _as("tok-dad", lambda r: _qdrant_lane_ok("zazi-assistant-farm", r))


def test_vault_spaces_are_separate(farm):
    from farm_addons import memory_router
    dad = memory_spaces.owner_for_token("tok-dad")
    zazi = memory_spaces.owner_for_token("tok-zazi")
    res = memory_router.save_note(zazi, "Garden plan", "tomatoes and basil")
    assert res["stored"] == "obsidian"
    assert res["absolute"].startswith(str(farm / "People" / "zazi") + os.sep)
    assert memory_router.search_notes(zazi, "tomatoes basil")
    assert memory_router.search_notes(dad, "tomatoes basil") == []
    with pytest.raises(ValueError):
        memory_router.save_note(dad, "x", "y", folder="../zazi")
    assert list(memory_router._note_files(
        memory_spaces.vault_space(dad), folder="../zazi")) == []


def test_brain_mirror_goes_to_own_space(farm, monkeypatch):
    from farm_addons import memory_backends
    dad = memory_spaces.owner_for_token("tok-dad")
    path = memory_backends.obsidian_write(
        dad, {"kind": "note", "text": "likes fishing", "created": 0})
    assert path.startswith(str(farm / "People" / "dad" / "Memory") + os.sep)


def test_vault_view_and_note_visibility(farm):
    (farm / "People" / "zazi").mkdir(parents=True)
    root, prefix = _as("tok-dad", memory_spaces.vault_view)
    assert root == str(farm / "People" / "dad") and prefix == "People/dad"
    assert _as("tok-dad", lambda r: memory_spaces.vault_path_visible(
        r, "People/dad/notes/a.md"))
    assert not _as("tok-dad", lambda r: memory_spaces.vault_path_visible(
        r, "People/zazi/notes/a.md"))
    assert not _as("tok-dad", lambda r: memory_spaces.vault_path_visible(
        r, "People/dad/../zazi/a.md"))
    assert _as("tok-zazi", memory_spaces.vault_view) == (str(farm), "")


def test_activity_feed_keeps_only_own_notes():
    from farm_addons import activity  # log isolated by conftest
    activity.reset()
    activity.record("obsidian:vault",
                    ["People/dad/notes/a.md", "People/zazi/notes/b.md"], "watch")
    mine = activity.recent(allow=set(), allow_obsidian="People/dad")
    assert mine["ids"] == ["People/dad/notes/a.md"]
    assert mine["collections"] == []
    assert sorted(activity.recent(allow=None, allow_obsidian=None)["ids"]) == [
        "People/dad/notes/a.md", "People/zazi/notes/b.md"]
    assert activity.recent(allow=set(), allow_obsidian="")["ids"] == []
    activity.reset()


def test_code_index_collections_are_per_owner(monkeypatch, tmp_path):
    from farm_addons import memory_code
    a = memory_code.default_collection("/w", "owner-a")
    b = memory_code.default_collection("/w", "owner-b")
    assert a != b
    monkeypatch.setattr(memory_code, "_state_path",
                        lambda: str(tmp_path / "code_index.json"))
    memory_code.register("owner-a", collection=a, workspace="/w", root="/w",
                         commit="c", files=1, chunks=1)
    assert memory_code.collection_owner(a) == "owner-a"
    assert memory_code.collection_owner(b) == ""
