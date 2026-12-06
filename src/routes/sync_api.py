"""Farm side of standalone sync (SPEC-COMPANION-STANDALONE-MODE-001 phase 8).

A paired standalone Harness pushes its changes and pulls the user's farm
records here. Identity is the caller's normal farm API key; records land in
that user's own (encrypted) store. Absent on a standalone sidecar.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

import standalone
import sync_core


def _farm_only():
    if standalone.enabled():
        raise HTTPException(404, "not found")


router = APIRouter(prefix="/api/assistant/sync",
                   dependencies=[Depends(_farm_only)])


def _ident(request: Request) -> sync_core.Ident:
    from routes import assistant as A
    key = A._store_key(request)
    if not key:
        raise HTTPException(401, "sync needs an API-key identity")
    return sync_core.Ident(A._owner(request), key)


@router.post("")
async def sync_round(request: Request):
    ident = _ident(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "expected JSON")
    if not isinstance(body, dict) or int(body.get("v") or 1) != 1:
        raise HTTPException(400, "unsupported sync protocol version")
    if len(body.get("changes") or []) > sync_core.PAGE_ITEMS * 2:
        raise HTTPException(413, "too many changes in one round")
    return await run_in_threadpool(sync_core.serve, ident, body)


@router.get("/conflicts")
async def sync_conflicts(request: Request):
    ident = _ident(request)
    rows = await run_in_threadpool(sync_core.conflicts, ident)
    return {"conflicts": [{k: v for k, v in c.items() if k != "data"}
                          for c in rows]}
