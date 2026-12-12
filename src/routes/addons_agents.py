"""Farm Addons: private custom agents (/api/addons/agents/*). No catalog."""
import json
import os

import pydantic
from fastapi import APIRouter, HTTPException, Request

import access
import assistant_team
from farm_addons import agents, plain_http
from routes import agents_host

router = APIRouter()


def _actor(r: Request):
    tok = (access.request_key(r)
           or access.request_token_from_scope(r.scope) or "")
    rec = access.key_record(tok) if tok else None
    if tok and not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    admin = bool(rec and rec.get("admin")) or (
        not tok and (access.first_run() or access.is_admin(None)))
    return {"token": tok, "admin": admin,
            "name": str((rec or {}).get("name") or "")}


def _guard(actor):
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""

    def check(slug):
        if agents.is_builtin(slug):
            return "built-in agent is read-only"
        if actor["admin"]:
            return None
        if slug not in agents.installed_slugs():
            return None
        own = agents.owner_of(slug)
        if own and own.get("owner") == oid:
            return None
        if not own:
            return "slug exists as a shared agent"
        return "slug is owned by another user"
    return check


def _claim(actor, slug):
    if actor["token"]:
        agents.set_owner(slug, actor["token"], actor["name"])


class AgentIn(pydantic.BaseModel):
    name: str
    description: str
    body: str
    model: str = ""
    edit: str = "ask"
    terminal: str = "ask"


class ContentIn(pydantic.BaseModel):
    content: str


@router.get("/api/addons/agents")
async def list_agents(r: Request):
    actor = _actor(r)
    out = []
    if actor["admin"]:
        for p in assistant_team.team_profiles():
            out.append({
                "id": p["id"], "name": p.get("name") or p["id"],
                "description": p.get("description") or "",
                "model": p.get("model") or "", "builtin": True,
                "owner_name": "farm", "custom": False,
            })
    for p in agents.list_agents(actor["token"], admin=actor["admin"]):
        out.append({
            "id": p["id"], "name": p.get("name") or p["id"],
            "description": p.get("description") or "",
            "model": p.get("model") or "", "builtin": False,
            "owner_name": p.get("owner_name") or "",
            "isolated": bool(p.get("isolated", True)),
            "custom": True,
        })
    out.sort(key=lambda x: (not x["builtin"], x["id"]))
    tok = actor["token"]
    plain = plain_http.base_url(r) if plain_http.enabled() else ""
    scoped = (f"/agents/k/{agents_host.derive(tok)}" if tok else None)
    return {"agents": out, "dir": agents.store_dir(),
            "agents_url": "/agents",
            "agents_scoped_url": scoped,
            "agents_plain_url": (plain + "/agents") if plain else "",
            "agents_plain_scoped_url": (plain + scoped) if (plain and scoped) else ""}


@router.post("/api/addons/agents")
async def create_agent(k: AgentIn, r: Request):
    actor = _actor(r)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        slug = agents.create_agent(
            k.name, k.description, k.body, model=k.model,
            edit=k.edit, terminal=k.terminal, guard=_guard(actor))
    except Exception as e:
        raise HTTPException(400, str(e))
    _claim(actor, slug)
    return {"ok": True, "slug": slug,
            "owner": None if actor["admin"] else (actor["name"] or "key")}


@router.get("/api/addons/agents/export.zip")
async def export_agents(r: Request):
    actor = _actor(r)
    return agents_host._zip(actor["token"])


@router.get("/api/addons/agents/{slug}")
async def get_agent(slug: str, r: Request):
    actor = _actor(r)
    if agents.is_builtin(slug):
        if not actor["admin"]:
            raise HTTPException(404, "not found")
        path = os.path.join(str(agents._builtin_dir()), slug + ".md")
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            raise HTTPException(404, "not found")
        return {"slug": slug, "builtin": True, "content": text}
    rec = agents.get_agent(slug, actor["token"], admin=actor["admin"])
    if not rec:
        raise HTTPException(404, "not found")
    try:
        text = open(os.path.join(agents.store_dir(), slug + ".md"),
                    encoding="utf-8").read()
    except OSError:
        raise HTTPException(404, "not found")
    return {"slug": slug, "builtin": False, "content": text}


@router.put("/api/addons/agents/{slug}")
async def update_agent(slug: str, k: ContentIn, r: Request):
    actor = _actor(r)
    own = agents.owner_of(slug)
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""
    if not actor["admin"] and (not own or own.get("owner") != oid):
        raise HTTPException(403, "you can only edit your own custom agents")
    try:
        agents.save_agent(slug, k.content, guard=_guard(actor))
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "slug": slug}


class IsolationIn(pydantic.BaseModel):
    isolated: bool = True


@router.post("/api/addons/agents/{slug}/isolation")
async def set_agent_isolation(slug: str, k: IsolationIn, r: Request):
    actor = _actor(r)
    if agents.is_builtin(slug) and not actor["admin"]:
        raise HTTPException(403, "built-in agent isolation is admin-only")
    own = agents.owner_of(slug)
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""
    if not actor["admin"] and (not own or own.get("owner") != oid):
        raise HTTPException(403, "you can only change your own custom agents")
    try:
        isolated = agents.set_isolation(slug, bool(k.isolated))
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "slug": slug, "isolated": isolated}


@router.delete("/api/addons/agents/{slug}")
async def delete_agent(slug: str, r: Request):
    actor = _actor(r)
    if agents.is_builtin(slug):
        raise HTTPException(403, "built-in agent is read-only")
    own = agents.owner_of(slug)
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""
    if not actor["admin"] and (not own or own.get("owner") != oid):
        raise HTTPException(403, "you can only delete your own custom agents")
    if not agents.delete_agent(slug):
        raise HTTPException(404, "not found")
    return {"ok": True}
