"""Farm side of standalone sync (SPEC-COMPANION-STANDALONE-MODE-001 phase 8).

A paired standalone Harness pushes its changes and pulls the user's farm
records here. Identity is the caller's normal farm API key; records land in
that user's own (encrypted) store. Absent on a standalone sidecar.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

import standalone
import sync_core


def _farm_only():
    if standalone.enabled():
        raise HTTPException(404, "not found")


router = APIRouter(prefix="/api/assistant/sync",
                   dependencies=[Depends(_farm_only)])


def _ident(request: Request) -> sync_core.Ident:
    from routes import assistant as A
    import access
    key = A._store_key(request)
    if not key:
        raise HTTPException(401, "sync needs an API-key identity")
    try:
        qallow = access.request_qdrant_allow(request)
    except Exception:  # noqa: BLE001
        qallow = []
    try:
        admin = bool(access.is_admin(None))
    except Exception:  # noqa: BLE001
        admin = False
    return sync_core.Ident(A._owner(request), key, login=A._login_name(request),
                           qallow=None if qallow is None else list(qallow),
                           admin=admin)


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


# ---------------------------------------------------------------- blobs
# Attachment bytes, content-addressed per user. A device uploads a blob
# before the record that names it, and downloads one before applying it.

@router.head("/blobs/{sha}")
async def blob_head(sha: str, request: Request):
    ident = _ident(request)
    path = await run_in_threadpool(sync_core.blob_file, ident, sha)
    return Response(status_code=200 if path else 404)


@router.get("/blobs/{sha}")
async def blob_get(sha: str, request: Request):
    ident = _ident(request)
    path = await run_in_threadpool(sync_core.blob_file, ident, sha)
    if not path:
        raise HTTPException(404, "no such blob")
    return FileResponse(path, media_type="application/octet-stream")


@router.put("/blobs/{sha}")
async def blob_put(sha: str, request: Request):
    ident = _ident(request)
    size = int(request.headers.get("content-length") or 0)
    if size > sync_core.BLOB_MAX:
        raise HTTPException(413, "blob too large")
    tmp = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > sync_core.BLOB_MAX:
            raise HTTPException(413, "blob too large")
        tmp.append(chunk)
    try:
        await run_in_threadpool(sync_core.stage_blob, ident, sha, tmp)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await run_in_threadpool(sync_core.prune_blobs, ident.owner)
    return {"ok": True}
