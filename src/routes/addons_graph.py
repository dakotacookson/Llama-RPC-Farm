"""Graph provider management + tracked proxy (Obsidian today)."""
import importlib
import json
import os
from typing import Any

import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

import access
from farm_addons import activity, graph

router = APIRouter()


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


def _entry(pid: str):
    e = graph.get_provider(pid)
    if e is None:
        raise HTTPException(404, f"unknown graph provider '{pid}'")
    return e


def _mod(e):
    return importlib.import_module(e["module"])


class ConfigIn(pydantic.BaseModel):
    vault_dir: str | None = None
    rest_port: int | None = None
    insecure_port: int | None = None
    api_key: str | None = None
    install_dir: str | None = None
    binary: str | None = None
    appimage: str | None = None
    manage: bool | None = None


class ProxyIn(pydantic.BaseModel):
    method: str = "GET"
    path: str
    body: Any = None
    params: dict | None = None
    headers: dict | None = None


@router.get("/api/addons/graph/{provider}/status")
async def graph_status(provider: str, request: Request):
    _require_admin()
    return _mod(_entry(provider)).status()


@router.get("/api/addons/graph/{provider}/config")
async def graph_get_config(provider: str, request: Request):
    _require_admin()
    s = dict(_mod(_entry(provider)).settings())
    s["api_key_set"] = bool(s.pop("api_key", "") or "")
    return s


@router.patch("/api/addons/graph/{provider}/config")
async def graph_set_config(provider: str, k: ConfigIn, request: Request):
    _require_admin()
    return _mod(_entry(provider)).save_settings(k.model_dump(exclude_none=True))


def _obs_ids(path, raw):
    ids = []
    p = (path or "").lstrip("/")
    if p.startswith("vault/"):
        ids.append(p[len("vault/"):])
    try:
        data = json.loads(raw) if raw else None
    except Exception:
        data = None

    def walk(o):
        if isinstance(o, dict):
            files = o.get("files")
            if isinstance(files, list):
                for f in files:
                    if isinstance(f, str) and f:
                        ids.append(f)
            for k in ("filename", "path", "file"):
                v = o.get(k)
                if isinstance(v, str) and v:
                    ids.append(v)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    out, seen = [], set()
    for i in ids:
        if not i:
            continue
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out[:300]


@router.post("/api/addons/graph/{provider}/proxy")
async def graph_proxy(provider: str, p: ProxyIn, request: Request):
    """Tracked passthrough to a graph provider's REST API (admin only)."""
    _require_admin()
    e = _entry(provider)
    m = _mod(e)
    stt = m.status()
    if not stt.get("installed"):
        raise HTTPException(503, f"graph provider '{provider}' is not installed")
    if not stt.get("running"):
        raise HTTPException(503, f"graph provider '{provider}' is not running")
    path = p.path or ""
    if not path.startswith("/"):
        path = "/" + path
    st, hdrs, raw = m.request_raw(p.method, path, p.body, p.params, p.headers)
    if provider == "obsidian":
        try:
            vault = os.path.basename(str(m.settings().get("vault_dir") or "")) or "obsidian"
            activity.record("obsidian:" + vault, _obs_ids(path, raw), p.method)
        except Exception:
            pass
    if not st:
        return JSONResponse(status_code=502, content={
            "error": raw.decode("utf-8", "replace")[:500]})
    out = {}
    for k, v in (hdrs or {}).items():
        if k.lower() in ("content-type", "content-disposition"):
            out[k] = v
    return Response(content=raw, status_code=st, headers=out)


@router.post("/api/addons/graph/{provider}/install")
async def graph_install(provider: str, request: Request):
    _require_admin()
    return _mod(_entry(provider)).install()


@router.post("/api/addons/graph/{provider}/start")
async def graph_start(provider: str, request: Request):
    _require_admin()
    return _mod(_entry(provider)).start()


@router.post("/api/addons/graph/{provider}/stop")
async def graph_stop(provider: str, request: Request):
    _require_admin()
    return _mod(_entry(provider)).stop()
