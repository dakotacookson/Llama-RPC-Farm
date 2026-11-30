"""Graph provider management + tracked proxy (Obsidian today)."""
import importlib
import json
import math
import os
import re
from urllib.parse import unquote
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


def _memory_allow(request, provider):
    try:
        return access.request_memory_allow(request, provider)
    except Exception:
        return set()


def _require_provider(request, provider):
    if provider == "obsidian":
        allow = _memory_allow(request, provider)
        if allow is not None and not allow:
            raise HTTPException(403, "no access to this provider")
        return
    _require_admin()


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
    p = unquote(path or "").lstrip("/")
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


@router.get("/api/addons/graph/obsidian/notes3d")
async def obsidian_notes3d(request: Request, limit: int = 1000):
    """Vault notes as 3D nodes (wikilink graph laid out in 3D)."""
    _require_provider(request, "obsidian")
    e = _entry("obsidian")
    m = _mod(e)
    vault = str(m.settings().get("vault_dir") or "")
    if not vault or not os.path.isdir(vault):
        raise HTTPException(400, "Obsidian vault_dir is not configured")
    notes = []
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in (".obsidian", ".trash", ".git")]
        for f in files:
            if f.endswith(".md"):
                notes.append(os.path.relpath(os.path.join(root, f), vault))
    cap = int(limit or 1000)
    cap = min(cap, 4000)
    if cap < 1:
        cap = 1
    notes = sorted(notes)[:cap]
    byname = {}
    for i, rel in enumerate(notes):
        base = os.path.splitext(os.path.basename(rel))[0].lower()
        byname.setdefault(base, i)
        byname.setdefault(rel.lower(), i)
        byname.setdefault(os.path.splitext(rel)[0].lower(), i)
    link_re = re.compile(r"\[\[([^\]\|#]+)")
    edges = set()
    for i, rel in enumerate(notes):
        try:
            txt = open(os.path.join(vault, rel), encoding="utf-8",
                       errors="replace").read()
        except Exception:
            continue
        for mo in link_re.finditer(txt):
            j = byname.get(mo.group(1).strip().lower())
            if j is None or j == i:
                continue
            a, b = (i, j) if i < j else (j, i)
            edges.add((a, b))
    n = len(notes)
    pos = []
    ga = math.pi * (3 - math.sqrt(5))
    for i in range(n):
        y = 1 - (i / max(1, n - 1)) * 2
        r = math.sqrt(max(0, 1 - y * y))
        th = ga * i
        pos.append([math.cos(th) * r, y, math.sin(th) * r])
    if n <= 400:
        el = list(edges)
        for _ in range(120):
            fx = [[0.0, 0.0, 0.0] for _ in range(n)]
            for i in range(n):
                for j in range(i + 1, n):
                    dx = pos[j][0] - pos[i][0]; dy = pos[j][1] - pos[i][1]; dz = pos[j][2] - pos[i][2]
                    d2 = dx * dx + dy * dy + dz * dz + 0.01
                    f = 0.02 / d2
                    fx[i][0] -= dx * f; fx[i][1] -= dy * f; fx[i][2] -= dz * f
                    fx[j][0] += dx * f; fx[j][1] += dy * f; fx[j][2] += dz * f
            for (a, b) in el:
                dx = pos[b][0] - pos[a][0]; dy = pos[b][1] - pos[a][1]; dz = pos[b][2] - pos[a][2]
                d = math.sqrt(dx * dx + dy * dy + dz * dz) + 0.01
                f = (d - 0.5) * 0.05
                fx[a][0] += dx / d * f; fx[a][1] += dy / d * f; fx[a][2] += dz / d * f
                fx[b][0] -= dx / d * f; fx[b][1] -= dy / d * f; fx[b][2] -= dz / d * f
            for i in range(n):
                for k in range(3):
                    pos[i][k] += fx[i][k] * 0.2 - pos[i][k] * 0.002
    m2 = max((abs(c) for p in pos for c in p), default=0.0) or 1.0
    pts = []
    for i, rel in enumerate(notes):
        pts.append({"id": rel,
                    "label": os.path.splitext(os.path.basename(rel))[0],
                    "x": pos[i][0] / m2, "y": pos[i][1] / m2, "z": pos[i][2] / m2})
    return {"points": pts, "count": n,
            "edges": [[a, b] for (a, b) in sorted(edges)]}


@router.post("/api/addons/graph/{provider}/proxy")
async def graph_proxy(provider: str, p: ProxyIn, request: Request):
    """Tracked passthrough to a graph provider's REST API."""
    _require_provider(request, provider)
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
