"""Serve private custom agents to external tools, scoped per access key.

Mirrors the Skills host: header auth plus a key-derived URL base.

    GET /agents                         -> {"agents": [...]}
    GET /agents/index.json             -> same
    GET /agents/<id>.md                -> agent Markdown
    GET /agents/k/<derived-token>/...  -> key-in-path equivalent
    GET /agents/export.zip             -> all visible agents as .md files
"""
import hashlib
import hmac
import io
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

import access
import assistant_team
from farm_addons import agents
from routes import skills_host
from safe_paths import under

router = APIRouter()


def _token(request: Request) -> str:
    return (access.request_key(request)
            or access.request_token_from_scope(request.scope) or "")


def derive(key: str) -> str:
    sec = skills_host._secret().encode("utf-8")
    return hmac.new(sec, ("agents:" + (key or "")).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


def _resolve_token(token: str) -> str:
    tok = str(token or "").strip()
    if not tok:
        return ""
    try:
        for k in access.access_keys():
            if hmac.compare_digest(derive(k), tok):
                return k
    except Exception:
        pass
    return ""


def _scope(token: str):
    token = str(token or "").strip()
    if not token:
        if access.first_run():
            return None, {}
        raise HTTPException(401, "access key required",
                            headers={"WWW-Authenticate": "Bearer"})
    rec = access.key_record(token)
    if not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    feats = access.features_for_record(rec)
    if not (feats.get("addons") or {}).get("agents", False):
        raise HTTPException(403, "agents addon not granted")
    if rec.get("admin"):
        return None, rec
    if rec.get("agents") is None:
        allowed = None
    else:
        allowed = {str(x) for x in (rec.get("agents") or []) if str(x).strip()}
    owned = {p["id"] for p in agents.list_agents(token, admin=False)}
    allowed = None if allowed is None else allowed | owned
    return allowed, rec


def _entries(token: str):
    allowed, rec = _scope(token)
    out = []
    for p in assistant_team.team_profiles():
        if allowed is not None and p["id"] not in allowed:
            continue
        out.append({"id": p["id"], "name": p.get("name") or p["id"],
                    "description": p.get("description") or "",
                    "file": p["id"] + ".md", "builtin": True})
    for p in agents.list_agents(token, admin=bool(rec.get("admin"))):
        if allowed is not None and p["id"] not in allowed:
            continue
        out.append({"id": p["id"], "name": p.get("name") or p["id"],
                    "description": p.get("description") or "",
                    "file": p["id"] + ".md", "builtin": False})
    return out, allowed, rec


def _manifest(token: str):
    rows, _allowed, _rec = _entries(token)
    return {"agents": rows}


def _read_agent(agent_id: str, token: str) -> str:
    rows, allowed, rec = _entries(token)
    row = next((r for r in rows if r["id"] == agent_id), None)
    if not row:
        raise HTTPException(404, "not found")
    if row["builtin"]:
        if allowed is not None and agent_id not in allowed:
            raise HTTPException(404, "not found")
        try:
            path = under(str(agents._builtin_dir()), agent_id + ".md")
            with open(path, encoding="utf-8") as f:
                return f.read()
        except (OSError, ValueError):
            raise HTTPException(404, "not found")
    if allowed is not None and agent_id not in allowed:
        raise HTTPException(404, "not found")
    try:
        path = under(agents.store_dir(), agent_id + ".md")
        return open(path, encoding="utf-8").read()
    except (OSError, ValueError):
        raise HTTPException(404, "not found")


def _respond(path: str, token: str):
    clean = str(path or "").replace("\\", "/").strip("/")
    if clean in ("", "index.json"):
        return JSONResponse(_manifest(token))
    if not clean.endswith(".md"):
        raise HTTPException(404, "not found")
    agent_id = clean[:-3].split("/")[-1]
    text = _read_agent(agent_id, token)
    return Response(content=text, media_type="text/markdown",
                    headers={"Cache-Control": "no-store",
                             "Vary": "Authorization"})


def _zip(token: str):
    rows, _allowed, _rec = _entries(token)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for row in rows:
            try:
                zf.writestr(row["file"], _read_agent(row["id"], token))
            except HTTPException:
                continue
    return Response(content=buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="farm-agents.zip"'})


@router.get("/agents")
@router.get("/agents/index.json")
async def agents_manifest(request: Request):
    return JSONResponse(_manifest(_token(request)))


@router.get("/agents/export.zip")
async def agents_zip(request: Request):
    return _zip(_token(request))


@router.get("/agents/k/{token}")
@router.get("/agents/k/{token}/index.json")
async def agents_manifest_key(token: str):
    return JSONResponse(_manifest(_resolve_token(token)))


@router.get("/agents/k/{token}/export.zip")
async def agents_zip_key(token: str):
    return _zip(_resolve_token(token))


@router.get("/agents/k/{token}/{path:path}")
async def agents_file_key(token: str, path: str):
    return _respond(path, _resolve_token(token))


@router.get("/agents/{path:path}")
async def agents_file(request: Request, path: str):
    return _respond(path, _token(request))


@router.get("/.well-known/agents")
@router.get("/.well-known/agents/index.json")
async def well_known_manifest(request: Request):
    return JSONResponse(_manifest(_token(request)))


@router.get("/.well-known/agents/export.zip")
async def well_known_zip(request: Request):
    return _zip(_token(request))


@router.get("/.well-known/agents/{path:path}")
async def well_known_file(request: Request, path: str):
    return _respond(path, _token(request))
