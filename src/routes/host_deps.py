"""Host dependency status + provisioning for the machine running the farm.

The app host is its own dependency target (Docker, Node, uv, git, ...),
resolved for the host OS/distro/arch. This is separate from per-peer engine
installs, which go out over the peer agent. The single source of truth is
``src/host_deps.py``.
"""
import json

import pydantic
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

import access
import host_deps

router = APIRouter()


def _require_admin():
    # Same rule as the addons routes: the presented key's admin flag (or the
    # pre-key first-run window), deliberately not gate_open().
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


@router.get("/api/host-deps")
async def host_deps_status():
    return host_deps.status()


@router.get("/api/host-deps/{dep_id}")
async def host_dep(dep_id: str):
    dep_id = (dep_id or "").strip().lower()
    if dep_id not in host_deps.dependency_ids():
        raise HTTPException(404, "unknown dependency")
    return host_deps.dep_status(dep_id)


class InstallIn(pydantic.BaseModel):
    dry_run: bool = False


@router.post("/api/host-deps/{dep_id}/install")
async def host_deps_install(dep_id: str, p: InstallIn | None = None):
    _require_admin()
    dep_id = (dep_id or "").strip().lower()
    if dep_id not in host_deps.dependency_ids():
        raise HTTPException(404, "unknown dependency")
    dry = bool(p.dry_run) if p else False

    def gen():
        for item in host_deps.run_install(dep_id, dry_run=dry):
            yield json.dumps(item) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")
