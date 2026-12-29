"""Always Loaded page API (System > Always Loaded).

Unrestricted admins only: every route answers 404 otherwise, so the page does
not exist for anyone else. See always_loaded.py for the job rules.
"""
from __future__ import annotations

import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

import access
import always_loaded as AL
import config_loader as cfg

router = APIRouter()


def _require_unrestricted_admin():
    if access.admin_sees_everything():
        return
    raise HTTPException(404, "not found")


class JobIn(pydantic.BaseModel):
    name: str = ""
    models: list[str] = []
    hour: int = 2
    minute: int = 0
    days: list[int] = []          # cron day numbers 0=Sun..6=Sat; empty = every day
    tz: str = ""                  # browser IANA zone; hour:minute are wall time there
    enabled: bool = True


class EnabledIn(pydantic.BaseModel):
    enabled: bool = True


class CheckIn(pydantic.BaseModel):
    models: list[str] = []


def _deployments() -> list[dict]:
    """Every loadable deployment label (model or model--variant)."""
    out = []
    for m in cfg.list_models() or []:
        mid = str(m.get("model_id") or "")
        if not mid:
            continue
        if not m.get("disabled"):
            out.append({"id": mid, "name": m.get("name") or mid})
        for v in m.get("variants") or []:
            label = str(v.get("label") or "")
            if label and not v.get("disabled"):
                out.append({"id": f"{mid}--{label}",
                            "name": f"{m.get('name') or mid} ({label})"})
    return out


@router.get("/api/always-loaded")
async def al_list():
    _require_unrestricted_admin()

    def build():
        groups = AL.serve_groups()
        gof = {m: n for n, g in groups.items() for m in g["members"]}
        try:
            loaded = sorted(AL.loaded_models())
            swap_running = True
        except Exception:
            loaded, swap_running = [], False
        models = []
        for d in _deployments():
            g = groups.get(gof.get(d["id"], ""), {})
            models.append({**d, "group": gof.get(d["id"], ""),
                           "group_swap": bool(g.get("swap")),
                           "group_exclusive": bool(g.get("exclusive")),
                           "group_persistent": bool(g.get("persistent")),
                           "loaded": d["id"] in loaded})
        jobs = []
        for j in AL.list_jobs():
            pj = AL.public(j)
            # dry run against what is loaded right now (loads nothing)
            pj["plan_now"] = AL.plan(list(j.get("models") or []),
                                     set(loaded), groups) if swap_running else []
            jobs.append(pj)
        return {"jobs": jobs,
                "models": models, "loaded": loaded,
                "swap_running": swap_running, "days": AL.DAY_NAMES}
    return await run_in_threadpool(build)


@router.post("/api/always-loaded/check")
async def al_check(c: CheckIn):
    """Live serve-group check while the user picks models."""
    _require_unrestricted_admin()
    return {"conflicts": await run_in_threadpool(AL.conflicts, c.models)}


def _who() -> str:
    try:
        return access.session_user() or access.key_display_name() or ""
    except Exception:
        return ""


@router.post("/api/always-loaded")
async def al_create(j: JobIn, request: Request):
    _require_unrestricted_admin()
    key = access.request_token_from_scope(request.scope)
    try:
        job = await run_in_threadpool(AL.save_job, j.model_dump(), key, _who())
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return AL.public(job)


@router.put("/api/always-loaded/{job_id}")
async def al_update(job_id: str, j: JobIn, request: Request):
    _require_unrestricted_admin()
    key = access.request_token_from_scope(request.scope)
    try:
        job = await run_in_threadpool(AL.save_job, j.model_dump(), key, _who(),
                                      job_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except KeyError:
        raise HTTPException(404, "job not found") from None
    return AL.public(job)


@router.post("/api/always-loaded/{job_id}/enabled")
async def al_enabled(job_id: str, e: EnabledIn):
    _require_unrestricted_admin()
    job = AL.set_enabled(job_id, e.enabled)
    if not job:
        raise HTTPException(404, "job not found")
    return AL.public(job)


@router.delete("/api/always-loaded/{job_id}")
async def al_delete(job_id: str):
    _require_unrestricted_admin()
    if not AL.delete_job(job_id):
        raise HTTPException(404, "job not found")
    return {"ok": True}


@router.post("/api/always-loaded/{job_id}/run")
async def al_run(job_id: str):
    """Run a job now (same rules as the schedule; blocks until done)."""
    _require_unrestricted_admin()
    if not AL.get_job(job_id):
        raise HTTPException(404, "job not found")
    return await run_in_threadpool(AL.run_job, job_id, "manual")
