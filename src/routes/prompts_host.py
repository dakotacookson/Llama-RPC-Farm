"""Prompt catalog for remote clients, scoped per access key."""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import secrets
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

import access
from farm_addons import prompts

router = APIRouter()
_BLOCKED = {".git", ".hg", ".svn"}


def _root() -> str:
    return os.path.realpath(prompts.store_dir())


def _token(request: Request) -> str:
    return (access.request_key(request)
            or access.request_token_from_scope(request.scope) or "")


def _secret() -> str:
    import settings_store  # local: avoids an import cycle
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        try:
            import settings_store
            st = settings_store._load_settings_yaml_preserving(
                settings_store.SETTINGS_FILE)
            sec = st.get("skills_token_secret")
            if not sec:
                sec = secrets.token_hex(32)
                st["skills_token_secret"] = sec
                settings_store._dump_settings_yaml_preserving(
                    st, settings_store.SETTINGS_FILE)
            return str(sec)
        except Exception:
            return os.environ.get("FARM_SECRET_KEY") or "farm-prompts-fallback"


def derive(key: str) -> str:
    sec = _secret().encode("utf-8")
    return hmac.new(sec, ("prompts:" + (key or "")).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


def _resolve_token(token: str) -> str:
    tok = (token or "").strip()
    if not tok:
        return ""
    for k in access.access_keys():
        if hmac.compare_digest(derive(k), tok):
            return k
    return ""


def _allowed(token: str):
    token = (token or "").strip()
    if not token:
        if access.first_run():
            return None
        raise HTTPException(401, "access key required",
                            headers={"WWW-Authenticate": "Bearer"})
    rec = access.key_record(token)
    if not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    return prompts.scope_for_record(rec, token)


def build_manifest(allowed=None) -> dict:
    items = [p for p in prompts.list_prompts()
             if allowed is None or p["slug"] in allowed]
    return {"prompts": [
        {"name": p["slug"], "title": p["name"],
         "description": p.get("description") or "",
         "tags": p.get("tags") or [],
         "files": [f"{p['slug']}/PROMPT.md"]}
        for p in items
    ]}


def _resolve(path: str) -> str:
    if any(seg in _BLOCKED for seg in path.replace("\\", "/").split("/")):
        raise HTTPException(404, "not found")
    root = _root()
    target = os.path.realpath(os.path.join(root, path))
    if target != root and not target.startswith(root + os.sep):
        raise HTTPException(404, "not found")
    if not os.path.isfile(target):
        raise HTTPException(404, "not found")
    return target


def _respond(path: str, allowed):
    if path in ("", "index.json"):
        return JSONResponse(build_manifest(allowed))
    clean = path.replace("\\", "/").strip("/")
    slug = clean.split("/")[0]
    if allowed is not None and slug not in allowed:
        raise HTTPException(404, "not found")
    target = _resolve(path)
    with open(target, "rb") as f:
        data = f.read()
    return Response(content=data, media_type="text/markdown" if target.endswith(".md")
                    else "application/octet-stream")


def _zip_bytes(allowed):
    buf = io.BytesIO()
    root = _root()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for slug in sorted(os.listdir(root)):
            if allowed is not None and slug not in allowed:
                continue
            base = os.path.join(root, slug)
            if not os.path.isfile(os.path.join(base, "PROMPT.md")):
                continue
            for dirpath, dirnames, files in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in _BLOCKED]
                for f in files:
                    full = os.path.join(dirpath, f)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    zf.write(full, rel)
    return buf.getvalue()


@router.get("/prompts")
@router.get("/prompts/index.json")
async def manifest(request: Request):
    return JSONResponse(build_manifest(_allowed(_token(request))))


@router.get("/prompts/k/{token}")
@router.get("/prompts/k/{token}/index.json")
async def manifest_key(token: str):
    return JSONResponse(build_manifest(_allowed(_resolve_token(token))))


@router.get("/prompts/k/{token}/export.zip")
async def zip_key(token: str):
    tok = _resolve_token(token)
    return Response(content=_zip_bytes(_allowed(tok)), media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="farm-prompts.zip"'})


@router.get("/prompts/k/{token}/{path:path}")
async def file_key(token: str, path: str):
    tok = _resolve_token(token)
    return _respond(path, _allowed(tok))


@router.get("/prompts/export.zip")
async def zip_all(request: Request):
    return Response(content=_zip_bytes(_allowed(_token(request))),
                    media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="farm-prompts.zip"'})


@router.get("/prompts/{path:path}")
async def file_path(request: Request, path: str):
    return _respond(path, _allowed(_token(request)))
