"""HTTP contract for the main-machine host-dependency routes.

Covers the pieces the pure-module tests in test_host_deps.py do not:
admin gating, the 404 for unknown ids, and the NDJSON streaming shape.
"""
import asyncio
import json

import pytest
from fastapi import HTTPException

import host_deps
from routes import host_deps as routes


def _admin(monkeypatch, value=True):
    monkeypatch.setattr(routes.access, "is_admin", lambda _ctx: value)
    monkeypatch.setattr(routes.access, "first_run", lambda: False)


def test_status_route_returns_report(monkeypatch):
    monkeypatch.setattr(host_deps, "status",
                        lambda: {"platform": "linux", "deps": [],
                                 "missing": [], "satisfied": True})
    out = asyncio.run(routes.host_deps_status())
    assert out["platform"] == "linux"
    assert out["satisfied"] is True


def test_single_dep_route_and_unknown(monkeypatch):
    monkeypatch.setattr(host_deps, "dep_status",
                        lambda dep_id: {"id": dep_id, "satisfied": True})
    out = asyncio.run(routes.host_dep("docker"))
    assert out["id"] == "docker"

    with pytest.raises(HTTPException) as ei:
        asyncio.run(routes.host_dep("not-a-dep"))
    assert ei.value.status_code == 404


def test_install_unknown_dep_is_404(monkeypatch):
    _admin(monkeypatch)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(routes.host_deps_install("not-a-dep", None))
    assert ei.value.status_code == 404


def test_install_requires_admin(monkeypatch):
    _admin(monkeypatch, value=False)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(routes.host_deps_install("docker", None))
    assert ei.value.status_code == 404


def test_install_streams_ndjson(monkeypatch):
    _admin(monkeypatch)

    def fake_run(dep_id, dry_run=False):
        yield {"event": "log", "message": "starting"}
        yield {"event": "done", "ok": True, "id": dep_id, "dry_run": dry_run}

    monkeypatch.setattr(host_deps, "run_install", fake_run)
    resp = asyncio.run(routes.host_deps_install(
        "docker", routes.InstallIn(dry_run=True)))
    assert resp.media_type == "application/x-ndjson"

    async def collect():
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
        return chunks

    chunks = asyncio.run(collect())
    lines = [json.loads(c) for c in chunks if str(c).strip()]
    assert lines[0]["event"] == "log"
    assert lines[-1]["event"] == "done"
    assert lines[-1]["ok"] is True
    assert lines[-1]["dry_run"] is True
