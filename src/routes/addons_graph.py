"""Graph provider management + Obsidian notes graph (activity via vault watcher)."""
import importlib
import math
import os
import re

import pydantic
from fastapi import APIRouter, HTTPException, Request

import access
from farm_addons import graph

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


@router.get("/api/addons/graph/obsidian/note")
async def obsidian_note(request: Request, path: str):
    """Read one vault note by its vault-relative path (confined to the vault)."""
    _require_provider(request, "obsidian")
    m = _mod(_entry("obsidian"))
    vault = str(m.settings().get("vault_dir") or "")
    if not vault or not os.path.isdir(vault):
        raise HTTPException(400, "Obsidian vault_dir is not configured")
    root = os.path.realpath(vault)
    try:
        target = os.path.realpath(os.path.join(root, path))
        inside = os.path.commonpath([root, target]) == root
    except (ValueError, OSError):
        inside = False
    if not inside:
        raise HTTPException(403, "path is outside the vault")
    if not os.path.isfile(target) or not target.lower().endswith(".md"):
        raise HTTPException(404, "note not found")
    with open(target, encoding="utf-8", errors="replace") as f:
        text = f.read()
    rel = os.path.relpath(target, root)
    try:
        from farm_addons import activity
        activity.record("obsidian:" + rel, [rel], "GET")
        activity.bump_data()
    except Exception:
        pass
    return {"path": rel,
            "title": os.path.splitext(os.path.basename(rel))[0],
            "text": text, "size": len(text)}


OBS_CLIENT_TEMPLATE = """# Obsidian test config (farm)

Farm graph data (Authorization: Bearer <farm-key>):
- GET <BASE>/api/addons/graph/obsidian/notes3d      # nodes + wikilink edges (for visualization)
- GET <BASE>/api/addons/qdrant/activity             # recent activity (includes Obsidian note paths)

Local REST API (loopback on the farm host only):
- Base: https://127.0.0.1:<PORT>
- Auth: Authorization: Bearer <OBS_KEY>
- GET  /vault/<path>            read a note
- PUT  /vault/<path>            create/overwrite a note (Content-Type: text/markdown)
- POST /search/simple/?query=<q>   search notes
- POST /open/<path>             open a note (updates workspace -> tracked activity)

Vault directory: <VAULT>

Notes:
- There is NO farm proxy for Obsidian. Activity comes from the vault watcher
  (reads from .obsidian/workspace.json, writes from .md mtime).
- The Local REST API is not LAN-exposed; run the AI on the farm or via an SSH tunnel.
"""


@router.get("/api/addons/graph/{provider}/client-config")
async def graph_client_config(provider: str, request: Request):
    _require_admin()
    e = _entry(provider)
    m = _mod(e)
    base = str(request.base_url).rstrip("/")
    if provider == "obsidian":
        st = m.settings()
        try:
            key = m.api_key() or ""
        except Exception:
            key = ""
        text = (OBS_CLIENT_TEMPLATE
                .replace("<BASE>", base)
                .replace("<PORT>", str(st.get("rest_port") or 27124))
                .replace("<OBS_KEY>", key or "<obsidian-rest-key>")
                .replace("<VAULT>", str(st.get("vault_dir") or "")))
        return {"text": text}
    return {"text": f"# {provider}\n\nFarm graph data: GET {base}/api/addons/graph/{provider}/notes3d (if supported)\n"}


@router.post("/api/addons/graph/{provider}/uninstall")
async def graph_uninstall(provider: str, request: Request):
    _require_admin()
    m = _mod(_entry(provider))
    fn = getattr(m, "uninstall", None)
    if not fn:
        raise HTTPException(400, "uninstall not supported")
    return fn()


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
