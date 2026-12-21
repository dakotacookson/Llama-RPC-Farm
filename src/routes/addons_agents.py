"""Farm Addons: private custom agents (/api/addons/agents/*). No catalog."""
import json
import logging
import re

import pydantic
from fastapi import APIRouter, HTTPException, Request

import access
import assistant_team
from farm_addons import agents, agent_groups, plain_http
from routes import agents_host
from safe_paths import under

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


def _assistant():
    from routes import assistant as A
    return A


def _primary_ids():
    try:
        return {str(p.get("id") or "") for p in _assistant()._BUILTIN_AGENTS}
    except Exception:
        return set()


def _readonly(slug: str) -> bool:
    return agents.is_builtin(slug) or str(slug or "") in _primary_ids()


def _group_caps(slug: str) -> dict:
    caps = agents.default_capabilities()
    caps.update(agents.file_capabilities_for(slug))
    try:
        caps.update(agent_groups.capabilities_for(slug))
    except Exception:
        pass
    return caps


def _caps(slug: str) -> dict:
    caps = _group_caps(slug)
    caps.update(agents.capabilities(slug))
    return caps


def _visible(actor, slug: str) -> bool:
    try:
        allow = _assistant()._agents_allow(actor["token"]) if actor["token"] else None
    except Exception:
        allow = None
    return allow is None or str(slug or "") in allow


def _claim(actor, slug):
    if actor["token"]:
        agents.set_owner(slug, actor["token"], actor["name"])


def _perm(prof: dict, action: str, default: str = "ask") -> str:
    for p in (prof.get("permissions") or []):
        if str(p.get("action")) == action:
            return "allow" if str(p.get("effect")) == "allow" else "deny"
    return default


class AgentPatchIn(pydantic.BaseModel):
    name: str | None = None
    description: str | None = None
    body: str | None = None
    edit: str | None = None
    terminal: str | None = None
    isolated: bool | None = None
    style: str | None = None
    capabilities: dict | None = None
    prompt_sections: dict | None = None


class AgentIn(pydantic.BaseModel):
    name: str
    description: str
    body: str
    model: str = ""
    edit: str = "ask"
    terminal: str = "ask"
    style: str = ""


class ContentIn(pydantic.BaseModel):
    content: str


@router.get("/api/addons/agents")
async def list_agents(r: Request):
    actor = _actor(r)
    out = []
    try:
        A = _assistant()
        owner = A._owner(r)
        key = A._store_key(r)
        profiles = A._agent_profiles(owner, key, include_team=True)
    except Exception:
        profiles = []
    seen = set()
    for p in profiles:
        sid = str(p.get("id") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        custom = bool(p.get("custom"))
        out.append({
            "id": sid,
            "name": p.get("name") or sid,
            "description": p.get("description") or "",
            "model": p.get("model") or "",
            "builtin": not custom,
            "owner_name": (p.get("owner_name") or ("farm" if not custom else "")),
            "custom": custom,
            "isolated": bool(agents.isolation(sid)),
            "style": (agents.style(sid)
                      or agent_groups.style_for(sid)),
            "capabilities": _caps(sid),
            "prompt_sections": agents.prompt_sections(sid),
        })
    try:
        allow = A._agents_allow(actor["token"]) if actor["token"] else None
    except Exception:
        allow = None
    for p in agents.list_agents(actor["token"], admin=actor["admin"]):
        sid = str(p.get("id") or "").strip()
        if not sid or sid in seen or sid in agents.deleted_defaults():
            continue
        if allow is not None and sid not in allow:
            continue
        seen.add(sid)
        out.append({
            "id": sid,
            "name": p.get("name") or sid,
            "description": p.get("description") or "",
            "model": p.get("model") or "",
            "builtin": False,
            "owner_name": p.get("owner_name") or "",
            "custom": True,
            "isolated": bool(agents.isolation(sid)),
            "style": (agents.style(sid)
                      or agent_groups.style_for(sid)),
            "capabilities": _caps(sid),
            "prompt_sections": agents.prompt_sections(sid),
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

class AgentGroupIn(pydantic.BaseModel):
    id: str = ""
    name: str = ""
    description: str = ""
    agents: list[str] = []
    permissions: list[dict] = []
    capabilities: dict | list = {}
    style: str = ""
    instructions: str = ""


@router.get("/api/addons/agent-groups")
async def list_agent_groups(r: Request):
    actor = _actor(r)
    groups = agent_groups.list_groups()
    try:
        A = _assistant()
        if (actor["token"] and not actor["admin"]
                and not A._agents_addon_allowed(actor["token"])):
            return {"groups": []}
        allow = (A._agents_allow(actor["token"])
                 if actor["token"] else None)
    except Exception:
        allow = None
    if allow is not None:
        visible = []
        for g in groups:
            members = [str(x) for x in (g.get("agents") or [])]
            shown = [x for x in members if x in allow]
            if not shown:
                continue
            item = dict(g)
            item["agents"] = shown
            visible.append(item)
        groups = visible
    return {"groups": groups}


@router.post("/api/addons/agent-groups")
async def save_agent_group(k: AgentGroupIn, r: Request):
    actor = _actor(r)
    if not actor["admin"]:
        raise HTTPException(403, "admin required")
    data = k.model_dump()
    if not data.get("id"):
        data["id"] = re.sub(r"[^a-z0-9]+", "-",
                            str(data.get("name") or "").lower()).strip("-")[:60]
    try:
        g = agent_groups.save_group(data)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "group": g}


@router.delete("/api/addons/agent-groups/{gid}")
async def delete_agent_group(gid: str, r: Request):
    actor = _actor(r)
    if not actor["admin"]:
        raise HTTPException(403, "admin required")
    if not agent_groups.delete_group(gid):
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.post("/api/addons/agents")
async def create_agent(k: AgentIn, r: Request):
    actor = _actor(r)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        slug = agents.create_agent(
            k.name, k.description, k.body, model=k.model,
            edit=k.edit, terminal=k.terminal, guard=_guard(actor))
        if k.style:
            agents.set_style(slug, k.style)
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
    if not _visible(actor, slug):
        raise HTTPException(404, "not found")
    if slug in agents.deleted_defaults():
        raise HTTPException(404, "not found")
    if _readonly(slug):
        if not actor["admin"]:
            raise HTTPException(404, "not found")
        text = ""
        path = under(str(agents._builtin_dir()), slug + ".md")
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            pass
        try:
            if text:
                prof = agents._profile(slug, text)
            else:
                A = _assistant()
                prof = A._agent_profile(A._owner(r), A._store_key(r), slug,
                                        include_team=True) or {"id": slug}
        except Exception:
            prof = {"id": slug}
        return {"slug": slug, "builtin": True, "content": text,
                "name": prof.get("name") or slug,
                "description": prof.get("description") or "",
                "body": prof.get("system") or "",
                "edit": _perm(prof, "edit", "deny"),
                "terminal": _perm(prof, "shell", "deny"),
                "model": prof.get("model") or "",
                "isolated": agents.isolation(slug),
                "style": (agents.style(slug)
                          or agent_groups.style_for(slug)),
                "capabilities": _caps(slug),
                "capability_group_defaults": _group_caps(slug),
                "capability_overrides": agents.capabilities(slug),
                "prompt_sections": agents.prompt_sections(slug)}
    rec = agents.get_agent(slug, actor["token"], admin=actor["admin"])
    if not rec:
        raise HTTPException(404, "not found")
    try:
        text = open(under(agents.store_dir(), slug + ".md"),
                    encoding="utf-8").read()
    except OSError:
        raise HTTPException(404, "not found")
    prof = agents._profile(slug, text)
    return {"slug": slug, "builtin": False, "content": text,
            "name": prof.get("name") or slug,
            "description": prof.get("description") or "",
            "body": prof.get("system") or "",
            "edit": _perm(prof, "edit", "ask"),
            "terminal": _perm(prof, "shell", "ask"),
            "model": prof.get("model") or "",
            "isolated": agents.isolation(slug),
            "style": (agents.style(slug)
                      or agent_groups.style_for(slug)),
            "capabilities": _caps(slug),
            "capability_group_defaults": _group_caps(slug),
            "capability_overrides": agents.capabilities(slug),
            "prompt_sections": agents.prompt_sections(slug)}


@router.get("/api/addons/agents/{slug}/access")
async def agent_access(slug: str, r: Request):
    actor = _actor(r)
    if slug in agents.deleted_defaults():
        raise HTTPException(404, "not found")
    if not agents.get_agent(slug, actor["token"], admin=actor["admin"]) \
            and not _readonly(slug):
        raise HTTPException(404, "not found")
    caps = _caps(slug)
    actual = []
    try:
        import types
        A = _assistant()
        c = types.SimpleNamespace(
            collection="caps-probe", embedding_model="caps-probe",
            terminal_enabled=True, mcp_servers=None, decision_model="caps-probe",
            skills=None, plugin_tools=None, agent_memory={},
            agent_capabilities=caps)
        ctx = {"terminal_installed": True, "desktop_agent_connected": True,
               "desktop_agent_workspace": "/tmp", "desktop_plugin_tools": [],
               "skills": [{"slug": "probe", "name": "Probe",
                           "description": "probe"}],
               "mcp": [{"namespace": "probe", "status": "connected",
                        "tools": [{"name": "probe"}],
                        "instructions": "probe"}]}
        specs, _ = A._assistant_tool_specs(ctx, c, allow_agents=False,
                                           for_subagent=True)
        actual = sorted({t["function"]["name"] for t in specs})
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("agent tool probe failed: %s", slug)
        actual = ["probe failed (see server log)"]
    return {"slug": slug, "capabilities": caps, "actual_tools": actual,
            "tools": [{"capability": cap,
                       "enabled": caps.get(cap, True) is not False,
                       "tools": list(tools)}
                      for cap, tools in agents.CAPABILITY_TOOLS.items()]}


@router.patch("/api/addons/agents/{slug}")
async def patch_agent(slug: str, k: AgentPatchIn, r: Request):
    actor = _actor(r)
    if not _visible(actor, slug):
        raise HTTPException(404, "not found")
    if _readonly(slug) and not actor["admin"]:
        raise HTTPException(403, "built-in agent is admin-only")
    own = agents.owner_of(slug)
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""
    if not actor["admin"] and (not own or own.get("owner") != oid):
        raise HTTPException(403, "you can only edit your own custom agents")
    base = None
    if _readonly(slug):
        try:
            A = _assistant()
            base = A._agent_profile(A._owner(r), A._store_key(r), slug,
                                    include_team=True)
        except Exception:
            base = None
    try:
        agents.update_agent(
            slug, name=k.name, description=k.description, body=k.body,
            edit=k.edit, terminal=k.terminal, isolated=k.isolated,
            guard=_guard(actor), allow_builtin=_readonly(slug), base=base)
        if k.capabilities is not None:
            agents.set_capabilities(slug, k.capabilities)
        if k.prompt_sections is not None:
            agents.set_prompt_sections(slug, k.prompt_sections)
        if k.style is not None:
            agents.set_style(slug, k.style)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "slug": slug}


@router.put("/api/addons/agents/{slug}")
async def update_agent(slug: str, k: ContentIn, r: Request):
    actor = _actor(r)
    if not _visible(actor, slug):
        raise HTTPException(404, "not found")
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
    if not _visible(actor, slug):
        raise HTTPException(404, "not found")
    if _readonly(slug) and not actor["admin"]:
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
    if not _visible(actor, slug):
        raise HTTPException(404, "not found")
    if _readonly(slug) and not actor["admin"]:
        raise HTTPException(403, "built-in agent is admin-only")
    own = agents.owner_of(slug)
    oid = agents.owner_id(actor["token"]) if actor["token"] else ""
    if not actor["admin"] and (not own or own.get("owner") != oid):
        raise HTTPException(403, "you can only delete your own custom agents")
    if not agents.delete_agent(slug, allow_builtin=_readonly(slug)):
        raise HTTPException(404, "not found")
    return {"ok": True}
