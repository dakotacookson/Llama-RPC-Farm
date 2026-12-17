"""Qdrant proxy helpers, provider gate, and activity filtering."""
import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from farm_addons import activity
from routes import addons_qdrant


@pytest.fixture(autouse=True)
def _clear_activity():
    activity._EVENTS.clear()
    yield
    activity._EVENTS.clear()


def _req():
    return Request({"type": "http", "method": "POST",
                    "path": "/api/addons/qdrant/proxy", "headers": [],
                    "client": ("127.0.0.1", 0)})


def test_extract_ids_shapes():
    assert addons_qdrant._extract_ids(
        {"result": {"points": [{"id": 1}, {"id": 2}]}}) == [1, 2]
    assert addons_qdrant._extract_ids(
        {"result": [{"id": "a", "score": 1}]}) == ["a"]
    assert addons_qdrant._extract_ids({"result": {"points": []}}) == []
    assert addons_qdrant._extract_ids({"result": True}) == []


def test_write_op_and_body_ids():
    assert addons_qdrant._is_write_op("PUT", "/collections/x/points")
    assert addons_qdrant._is_write_op("POST", "/collections/x/points/delete")
    assert not addons_qdrant._is_write_op("POST",
                                          "/collections/x/points/search")
    assert addons_qdrant._ids_from_body(
        {"points": [{"id": 1}, {"id": 2}]}) == ["1", "2"]
    assert addons_qdrant._ids_from_body({"ids": [3]}) == ["3"]


def test_activity_provider_filtering():
    activity.record("qdrant_c", [], "log")          # collection-level
    activity.record("obsidian:v", ["note.md"], "watch")
    d = activity.recent(allow=set(), allow_obsidian="")
    assert d["ids"] == [] and d["collections"] == []
    d = activity.recent(allow=None, allow_obsidian=None)
    assert "note.md" in d["ids"]
    assert "qdrant_c" in d["collections"]
    # A person sees only notes inside their own vault space.
    activity.record("obsidian:v", ["People/dad/a.md"], "watch")
    d = activity.recent(allow=set(), allow_obsidian="People/dad")
    assert d["ids"] == ["People/dad/a.md"]
    assert d["collections"] == []


def test_data_rev_bumps():
    rev = activity.data_rev()
    activity.bump_data()
    assert activity.data_rev() == rev + 1


def test_proxy_unknown_provider(monkeypatch):
    monkeypatch.setattr(addons_qdrant.rag, "get_provider", lambda pid: None)
    p = addons_qdrant.ProxyIn(method="GET", path="/collections")
    with pytest.raises(HTTPException) as e:
        asyncio.run(addons_qdrant._do_proxy("bogus", p, _req()))
    assert e.value.status_code == 404


@pytest.mark.parametrize("status", [
    {"installed": False, "running": False},
    {"installed": True, "running": False},
])
def test_proxy_requires_running(monkeypatch, status):
    monkeypatch.setattr(addons_qdrant.rag, "get_provider",
                        lambda pid: {"module": "farm_addons.qdrant",
                                     "status": lambda: status})
    p = addons_qdrant.ProxyIn(method="GET", path="/collections")
    with pytest.raises(HTTPException) as e:
        asyncio.run(addons_qdrant._do_proxy("qdrant", p, _req()))
    assert e.value.status_code == 503
