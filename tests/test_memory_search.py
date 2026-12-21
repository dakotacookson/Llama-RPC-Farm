"""Memory Search: one list over brain, notes and Qdrant, scoped per person.

A person finds, opens, downloads and deletes only their own memories; an admin
with the Unrestricted chip searches everyone's; a Strict admin is a person.
Chunked Qdrant documents are one result, open spliced together and delete as
a whole.
"""
import asyncio
import contextvars

import pytest
import yaml
from starlette.requests import Request

import access
import memory_search
import memory_spaces
from farm_addons import memory_brain, qdrant

KEYS = {
    "tok-dad": {"name": "dad", "models": []},
    "tok-zazi": {"name": "zazi", "models": [], "admin": True, "unrestricted": True},
    "tok-strict": {"name": "boss", "models": [], "admin": True, "unrestricted": False},
}


@pytest.fixture
def farm(monkeypatch, tmp_path):
    p = tmp_path / "settings.yaml"
    yaml.safe_dump({"access_keys": KEYS}, open(p, "w"))
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(p))
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "brain"))
    import secrets_vault
    monkeypatch.setattr(secrets_vault, "list_web_logins", lambda: [])
    monkeypatch.setattr(memory_spaces, "_login_for_token", lambda _t: "")
    memory_spaces._PERSON_CACHE.clear()
    access._PERSON_CACHE.clear()
    vault = tmp_path / "obsidian-vault"
    vault.mkdir(exist_ok=True)
    monkeypatch.setattr(memory_spaces, "vault_root", lambda: str(vault))
    monkeypatch.setattr(qdrant, "collections", lambda: [])
    dad = memory_spaces.owner_for_token("tok-dad")
    zazi = memory_spaces.owner_for_token("tok-zazi")
    memory_brain.remember(dad, scope="org", kind="fact", origin="owner",
                          text="dad likes fishing at the lake")
    memory_brain.remember(zazi, scope="org", kind="fact", origin="owner",
                          text="zazi likes fishing for bass")
    from farm_addons import memory_router
    memory_router.save_note(dad, "Lake trip", "fishing gear list")
    memory_router.save_note(zazi, "Bass notes", "fishing lures that work")
    return {"vault": vault, "dad": dad, "zazi": zazi}


def _as(token, fn):
    req = Request({"type": "http", "method": "GET", "path": "/",
                   "headers": [(b"authorization", ("Bearer " + token).encode())],
                   "client": ("10.0.0.9", 0)})

    def run():
        access.restrict_scope_from_key(req.scope, token)
        res = fn(req)
        if asyncio.iscoroutine(res):
            res = asyncio.run(res)
        return res
    return contextvars.copy_context().run(run)


def _search(token, q="fishing", source="all"):
    return _as(token, lambda r: memory_search.search(r, q, source))


def test_person_finds_only_their_own(farm):
    d = _search("tok-dad")
    people = {it["person"] for it in d["items"]}
    assert people == {"dad"}
    assert {it["source"] for it in d["items"]} == {"brain", "notes"}
    assert d["everyone"] is False


def test_unrestricted_admin_finds_everyones_strict_admin_only_own(farm):
    d = _search("tok-zazi")
    assert {"dad", "zazi"} <= {it["person"] for it in d["items"]}
    assert d["everyone"] is True
    strict = _search("tok-strict")
    assert all(it["person"] in ("boss", "") for it in strict["items"])


def test_open_and_delete_are_scoped(farm):
    dad_items = _search("tok-dad")["items"]
    zazi_items = [it for it in _search("tok-zazi")["items"] if it["person"] == "zazi"]
    note = next(it for it in zazi_items if it["source"] == "notes")
    fact = next(it for it in zazi_items if it["source"] == "brain")
    for item in (note, fact):
        with pytest.raises(memory_search.Denied):
            _as("tok-dad", lambda r: memory_search.get_item(r, item["id"]))
        with pytest.raises(memory_search.Denied):
            _as("tok-dad", lambda r: memory_search.delete_item(r, item["id"]))
    own = next(it for it in dad_items if it["source"] == "brain")
    got = _as("tok-dad", lambda r: memory_search.get_item(r, own["id"]))
    assert "fishing" in got["text"]
    assert _as("tok-dad", lambda r: memory_search.delete_item(r, own["id"]))["ok"]
    assert not [it for it in _search("tok-dad")["items"] if it["source"] == "brain"]
    own_note = next(it for it in dad_items if it["source"] == "notes")
    assert _as("tok-dad", lambda r: memory_search.delete_item(r, own_note["id"]))["ok"]
    assert not (farm["vault"] / own_note["id"][len("note:"):]).exists()


def test_note_ids_cannot_escape(farm):
    for bad in ("note:../../etc/passwd", "note:People/dad/../zazi/notes/x.md",
                "qdrant:c:pt:../../collections", "brain:", "nope:x"):
        with pytest.raises((memory_search.Denied, memory_search.NotFound)):
            _as("tok-dad", lambda r: memory_search.get_item(r, bad))


class _FakeQdrant:
    def __init__(self):
        self.deleted = []
        self.points = [
            {"id": 1, "payload": {"doc_id": "d1", "chunk_index": 0, "start": 0,
                                  "text": "fishing report part one ",
                                  "title": "report.md", "chunk_count": 2}},
            {"id": 2, "payload": {"doc_id": "d1", "chunk_index": 1, "start": 24,
                                  "text": "and part two", "title": "report.md",
                                  "chunk_count": 2}},
            {"id": 3, "payload": {"text": "loose fishing point"}},
        ]

    def request(self, method, path, body=None, track=True):
        if path.endswith("/points/scroll"):
            pts = self.points
            must = ((body or {}).get("filter") or {}).get("must") or []
            for m in must:
                pts = [p for p in pts
                       if p["payload"].get(m["key"]) == m["match"]["value"]]
            return 200, {"result": {"points": pts, "next_page_offset": None}}
        if path.endswith("/points/count"):
            return 200, {"result": {"count": 2}}
        if "/points/delete" in path:
            self.deleted.append(body)
            return 200, {"result": {}}
        return 404, {}


def test_qdrant_documents_group_splice_and_delete_whole(farm, monkeypatch):
    fake = _FakeQdrant()
    monkeypatch.setattr(qdrant, "collections", lambda: ["dad-assistant-farm", "zazi-assistant-farm"])
    monkeypatch.setattr(qdrant, "request", fake.request)
    d = _search("tok-dad", source="qdrant:dad-assistant-farm")
    docs = [it for it in d["items"] if it["kind"] == "document"]
    assert len(docs) == 1 and docs[0]["chunks"] == 2
    assert any(it["kind"] == "point" for it in d["items"])
    full = _as("tok-dad", lambda r: memory_search.get_item(r, docs[0]["id"]))
    assert full["text"] == "fishing report part one and part two"
    assert full["meta"]["chunks"] == 2
    res = _as("tok-dad", lambda r: memory_search.delete_item(r, docs[0]["id"]))
    assert res["deleted"] == 2
    assert fake.deleted[-1] == {"filter": {"must": [
        {"key": "doc_id", "match": {"value": "d1"}}]}}
    with pytest.raises(memory_search.Denied):
        _search("tok-dad", source="qdrant:zazi-assistant-farm")
    with pytest.raises(memory_search.Denied):
        _as("tok-dad", lambda r: memory_search.get_item(
            r, "qdrant:zazi-assistant-farm:doc:d1"))
