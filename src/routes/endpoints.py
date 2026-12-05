"""Per-user endpoint directory + all-in-one client setup config.

Only systems that exist AND are granted to the calling key are listed:
llama-swap/OpenAI (if models are visible), Qdrant (installed + granted
collections), MCP (configured/allowed servers), Skills (allowed), Obsidian
(installed + granted), Assistant (feature enabled).
"""
import json
import os

from fastapi import APIRouter, Request

import access
import config_loader as cfg
import engine_registry
import features
import onboarding
from farm_addons import agents, graph, plugins_store, prompts, qdrant, skills, terminal
from farm_addons.manager import manager as mcp_manager
from routes import skills_host
from web_shared import _access_filter_models

router = APIRouter()


def _ids(models):
    return [m.get("model_id") for m in (models or [])
            if isinstance(m, dict) and m.get("model_id")]


def _urls(request):
    base = str(request.base_url).rstrip("/")
    scheme = request.url.scheme or "http"
    host = request.url.hostname or "127.0.0.1"
    port = str(os.environ.get("GATEWAY_PORT") or "8090")
    return base, f"{scheme}://{host}:{port}"


def _addon_base(request):
    try:
        from farm_addons import plain_http
        if plain_http.enabled():
            return plain_http.base_url(request)
    except Exception:
        pass
    return str(request.base_url).rstrip("/")


def _capabilities(request):
    try:
        engine = engine_registry.get_engine()
        models = cfg.list_models()
        chat = _ids(_access_filter_models(engine.filter_models(models)))
        vision = _ids(_access_filter_models(
            engine.filter_vision_models(models)))
        audio = _ids(_access_filter_models(engine.filter_audio_models(models)))
        emb = _ids(_access_filter_models(
            engine.filter_embedding_models(models)))
        try:
            dec = _ids(_access_filter_models(
                engine.filter_decision_models(models)))
        except Exception:
            dec = []
    except Exception:
        chat = vision = audio = emb = dec = []
    exclude = set(audio) | set(emb) | set(dec)
    chat = [m for m in chat if m not in exclude]
    for vid in vision:
        if vid not in exclude and vid not in chat:
            chat.append(vid)
    return {"chat": chat, "vision": vision, "audio": audio,
            "embedding": emb, "decision": dec}


def _ep(label, url, method="GET", auth="Bearer <farm-key>", note=""):
    return {"label": label, "url": url, "method": method,
            "auth": auth, "note": note}


def _system_text(s):
    """Copy/download body for ONE configured system."""
    lines = [f"# {s.get('name') or s.get('id')}", ""]
    if s.get("description"):
        lines.append(str(s["description"]))
    caps = s.get("capabilities") or {}
    for k in ("chat", "vision", "audio", "embedding", "decision"):
        v = caps.get(k) or []
        if v:
            lines.append(f"- {k}: {', '.join(v)}")
    if s.get("collections"):
        lines.append(f"- collections: {', '.join(s['collections'])}")
    for r in (s.get("servers") or []):
        lines.append(f"- MCP {r.get('namespace')} ({r.get('status')}, "
                     f"{r.get('tools')} tools)")
    if s.get("slugs"):
        lines.append(f"- skills: {', '.join(s['slugs'])}")
    lines.append("")
    for ep in (s.get("endpoints") or []):
        note = f" — {ep['note']}" if ep.get("note") else ""
        lines.append(f"- {ep.get('method', 'GET')} {ep['url']}{note}")
    if s.get("id") == "qdrant":
        lines += ["", "Qdrant rules:",
                  "- Use only this proxy endpoint; never call :6333.",
                  "- Keep track=true so reads/writes light the Memory Visualizer.",
                  "- Use only collections granted to this key."]
    return "\n".join(lines) + "\n"


def _qdrant(request, base):
    st = qdrant.status()
    installed = bool((st.get("container") or {}).get("exists"))
    running = bool((st.get("container") or {}).get("running"))
    allow = access.request_qdrant_allow(request)
    if not installed or allow == set():
        return None
    cols = []
    if running:
        try:
            cols = qdrant.collections()
        except Exception:
            cols = []
        if allow is not None:
            cols = [c for c in cols if c in allow]
    return {
        "id": "qdrant", "name": "Qdrant (memory)", "icon": "fa-database",
        "description": f"{'running' if running else 'stopped'} · "
                       f"{len(cols)} collection(s) granted",
        "status": "running" if running else "stopped",
        "collections": cols,
        "endpoints": [
            _ep("Qdrant proxy", base + "/api/addons/qdrant/proxy", "POST",
                note="Proxy ONLY. Never use :6333. track=true lights the "
                     "Memory Visualizer."),
            _ep("Qdrant client config",
                base + "/api/addons/qdrant/client-config",
                note="AI setup instructions + examples."),
        ],
    }


def _terminal(base):
    try:
        st = terminal.status()
    except Exception:
        return None
    c = st.get("container") or {}
    if not c.get("exists"):
        return None
    return {
        "id": "terminal", "name": "Terminal sandbox", "icon": "fa-terminal",
        "description": f"{'running' if c.get('running') else 'stopped'} · "
                       "per-user Open Terminal",
        "status": "running" if c.get("running") else "stopped",
        "endpoints": [
            _ep("Run sandbox command", base + "/api/addons/terminal/exec",
                "POST", note="Key identity selects the user's sandbox."),
            _ep("Terminal status", base + "/api/addons/terminal/status"),
        ],
    }


def _mcp(base):
    try:
        rows = [s for s in mcp_manager.status_list()
                if s.get("allowed") and s.get("enabled")]
    except Exception:
        rows = []
    if not rows:
        return None
    return {
        "id": "mcp", "name": "MCP servers", "icon": "fa-plug",
        "description": f"{len(rows)} configured server(s) for this key",
        "servers": [{"namespace": r.get("namespace"),
                     "status": r.get("status"),
                     "tools": r.get("tools")} for r in rows],
        "endpoints": [
            _ep("Aggregated MCP (Streamable HTTP)", base + "/mcp", "POST",
                note="One endpoint; tool names are namespace__tool."),
        ],
    }


def _skills(request, base):
    base = _addon_base(request)
    allowed = skills_host.allowed_for_request(request)
    slugs = []
    for s in skills.list_skills():
        slug = s.get("slug")
        if slug and (allowed is None or slug in allowed):
            slugs.append(slug)
    if not slugs:
        return None
    return {
        "id": "skills", "name": "Skills", "icon": "fa-book",
        "description": f"{len(slugs)} skill(s) available to this key",
        "slugs": slugs[:200],
        "endpoints": [
            _ep("Skills index", base + "/skills/index.json"),
            _ep("Skills root", base + "/skills"),
        ],
    }


def _agents(request, base):
    base = _addon_base(request)
    try:
        if not access.features_for_request(request)["addons"].get("agents", False):
            return None
    except Exception:
        pass
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "").strip()
    rec = access.key_record(tok) if tok else {}
    admin = bool((rec or {}).get("admin")) or (
        not tok and (access.first_run() or access.is_admin(None)))
    allowed = None
    if not admin:
        allowed = {str(x) for x in ((rec or {}).get("agents") or [])}
        allowed |= {p["id"] for p in agents.list_agents(tok, admin=False)}
    ids = []
    if admin or allowed is not None:
        import assistant_team
        for p in assistant_team.team_profiles():
            if allowed is None or p["id"] in allowed:
                ids.append(p["id"])
    for p in agents.list_agents(tok, admin=admin):
        if allowed is None or p["id"] in allowed:
            ids.append(p["id"])
    ids = sorted(set(ids))
    if not ids:
        return None
    endpoints = [
        _ep("Agents manifest", base + "/agents/index.json"),
        _ep("Agents root", base + "/agents"),
        _ep("Agents zip", base + "/agents/export.zip"),
    ]
    if tok:
        try:
            from routes.agents_host import derive
            endpoints.append(_ep("Scoped agents URL",
                                 base + "/agents/k/" + derive(tok)))
        except Exception:
            pass
    return {
        "id": "agents", "name": "Agents", "icon": "fa-robot",
        "description": f"{len(ids)} agent role(s) available to this key",
        "slugs": ids[:200],
        "endpoints": endpoints,
    }


def _prompts(request, base):
    base = _addon_base(request)
    try:
        if not access.features_for_request(request)["addons"].get("prompts", False):
            return None
    except Exception:
        pass
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "").strip()
    if tok:
        rec = access.key_record(tok)
        allow = prompts.scope_for_record(rec, tok) if rec else set()
    else:
        allow = None if (access.first_run() or access.is_admin(None)) else set()
    items = [p for p in prompts.list_prompts()
             if allow is None or p.get("slug") in allow]
    endpoints = [
        _ep("Prompt catalog", base + "/prompts/index.json"),
        _ep("Prompt root", base + "/prompts"),
    ]
    if tok:
        try:
            from routes.prompts_host import derive
            endpoints.append(_ep("Scoped prompt catalog",
                                 base + "/prompts/k/" + derive(tok)))
        except Exception:
            pass
    return {
        "id": "prompts", "name": "Prompt library", "icon": "fa-message",
        "description": f"{len(items)} prompt(s) available to this key",
        "slugs": [p["slug"] for p in items],
        "endpoints": endpoints,
    }


def _plugins(base):
    try:
        items = [p for p in plugins_store.list_plugins()
                 if p.get("enabled") is not False]
    except Exception:
        items = []
    packages = [str(p.get("package")) for p in items if p.get("package")]
    return {
        "id": "plugins", "name": "Desktop plugins", "icon": "fa-plug-circle-check",
        "description": (f"{len(items)} plugin(s) synced by the companion"
                        if items else "No plugins installed yet"),
        "plugins": [{"id": p.get("id"), "name": p.get("name"),
                     "version": p.get("version") or "",
                     "package": p.get("package") or ""} for p in items],
        "packages": packages,
        "endpoints": [
            _ep("Plugin bundle", base + "/api/addons/plugins/bundle",
                note="Companion source of truth; enabled plugins only."),
        ],
    }


def _obsidian(request, base):
    p = graph.get_provider("obsidian")
    if p is None:
        return None
    st = p["status"]()
    allow = access.request_memory_allow(request, "obsidian")
    if not st.get("installed") or allow == set():
        return None
    return {
        "id": "obsidian", "name": "Obsidian", "icon": "fa-diagram-project",
        "description": f"{'running' if st.get('running') else 'installed'} · graph provider",
        "status": "running" if st.get("running") else "stopped",
        "endpoints": [
            _ep("Notes graph (3D)", base + "/api/addons/graph/obsidian/notes3d"),
            _ep("Obsidian client config",
                base + "/api/addons/graph/obsidian/client-config"),
        ],
    }


def _llama(caps, gateway):
    if not any(caps[k] for k in ("chat", "vision", "audio", "embedding",
                                 "decision")):
        return None
    eps = [
        _ep("OpenAI base", gateway + "/v1", "POST",
            note="OpenAI-compatible chat/completions/embeddings/audio."),
        _ep("Chat completions", gateway + "/v1/chat/completions", "POST"),
        _ep("Anthropic Messages", gateway + "/v1/messages", "POST",
            note="Anthropic-compatible clients (Claude SDK shape)."),
    ]
    if caps["embedding"]:
        eps.append(_ep("Embeddings", gateway + "/v1/embeddings", "POST"))
    if caps["audio"]:
        eps.append(_ep("Audio transcriptions",
                       gateway + "/v1/audio/transcriptions", "POST",
                       note="multipart/form-data with model + file."))
    return {
        "id": "llama_swap", "name": "Llama-swap / OpenAI gateway", "icon": "fa-microchip",
        "description": "Farm model gateway :8090 (keys + usage)",
        "capabilities": caps,
        "endpoints": eps,
    }


def _all_in_one(user, base, gateway, systems):
    caps = next((s.get("capabilities") for s in systems
                 if s["id"] == "llama_swap"), {}) or {}
    machine = {"farm": {"app": base, "gateway": gateway,
                        "auth": "Bearer <farm-key>"},
               "user": user, "systems": {}}
    connect_model = ((caps.get("chat") or caps.get("vision")
                      or caps.get("audio") or ["your-model"])[0])
    connect_kinds = [k for k in ("chat", "vision", "audio")
                     if caps.get(k)] or ["chat"]
    try:
        connect_clients = onboarding.client_configs(
            gateway, connect_model, connect_kinds, app_base=base)
    except Exception:
        connect_clients = []
    if connect_clients:
        for c in connect_clients:
            c["snippet"] = str(c.get("snippet") or "").replace(
                "<your-key>", "<farm-key>")
        machine["connect"] = {"model": connect_model,
                              "kinds": connect_kinds,
                              "clients": connect_clients}
    for s in systems:
        if s["id"] == "llama_swap":
            machine["systems"]["models"] = caps
        elif s["id"] == "qdrant":
            machine["systems"]["qdrant"] = {
                "proxy": base + "/api/addons/qdrant/proxy",
                "collections": s.get("collections") or [],
                "track": True,
                "rule": "proxy only; never :6333"}
        elif s["id"] == "mcp":
            machine["systems"]["mcp"] = {
                "url": base + "/mcp",
                "headers": {"Authorization": "Bearer <farm-key>"},
                "servers": s.get("servers") or []}
        elif s["id"] == "skills":
            machine["systems"]["skills"] = {
                "url": base + "/skills", "slugs": s.get("slugs") or []}
        elif s["id"] == "prompts":
            machine["systems"]["prompts"] = {
                "url": base + "/prompts", "slugs": s.get("slugs") or []}
        elif s["id"] == "agents":
            machine["systems"]["agents"] = {
                "url": base + "/agents", "slugs": s.get("slugs") or []}
        elif s["id"] == "plugins":
            machine["systems"]["plugins"] = {
                "bundle": base + "/api/addons/plugins/bundle",
                "opencode": s.get("packages") or [],
                "plugins": s.get("plugins") or []}
        elif s["id"] == "obsidian":
            machine["systems"]["obsidian"] = {
                "notes3d": base + "/api/addons/graph/obsidian/notes3d"}
        elif s["id"] == "terminal":
            machine["systems"]["terminal"] = {
                "exec": base + "/api/addons/terminal/exec",
                "per_user": True, "auth": "Bearer <farm-key>"}
    lines = [
        "# Llama-RPC-Farm — client setup",
        f"User: {user}",
        f"App: {base}",
        f"Gateway: {gateway}",
        "Auth: Authorization: Bearer <farm-key>",
        "",
        "Only systems configured AND granted to this key are included.",
        "",
    ]
    for s in systems:
        lines.append(f"## {s['name']}")
        if s.get("description"):
            lines.append(s["description"])
        if s["id"] == "llama_swap":
            for k in ("chat", "vision", "audio", "embedding", "decision"):
                v = caps.get(k) or []
                if v:
                    lines.append(f"- {k}: {', '.join(v)}")
        if s["id"] == "qdrant" and s.get("collections"):
            lines.append(f"- collections: {', '.join(s['collections'])}")
        if s["id"] == "mcp":
            for r in s.get("servers") or []:
                lines.append(f"- {r.get('namespace')} ({r.get('status')}, "
                             f"{r.get('tools')} tools)")
        if s["id"] == "skills":
            lines.append(f"- skills: {', '.join(s.get('slugs') or [])}")
        if s["id"] == "prompts":
            lines.append(f"- prompts: {', '.join(s.get('slugs') or [])}")
        if s["id"] == "agents":
            lines.append(f"- agents: {', '.join(s.get('slugs') or [])}")
        if s["id"] == "plugins":
            lines.append(f"- plugins: {len(s.get('plugins') or [])} installed")
            for pl in s.get("plugins") or []:
                lines.append(f"  - {pl.get('name')} {pl.get('version') or ''}"
                             + (f" ({pl.get('package')})" if pl.get('package') else ""))
        if s["id"] == "terminal":
            lines.append("- sandbox: per-user Linux account inside "
                         "farm-open-terminal; commands run in the container.")
        for ep in s.get("endpoints") or []:
            n = f" — {ep['note']}" if ep.get("note") else ""
            lines.append(f"- {ep['method']} {ep['url']}{n}")
        lines.append("")
    if "qdrant" in machine["systems"]:
        lines += ["## Guardrails",
                  "- Qdrant: use the proxy endpoint only; never call :6333.",
                  "- Keep track=true so reads/writes light the Memory Visualizer.",
                  "- Use only collections granted to this key.", ""]
    if connect_clients:
        lines += ["## Connect profiles", ""]
        for c in connect_clients:
            if c.get("compatible") is False:
                continue
            lines += [f"### {c.get('name')}", "```" + str(c.get('kind') or ''),
                      str(c.get('snippet') or ''), "```", ""]
    lines += ["## Client mapping",
              f"- OpenAI-compatible (opencode, hermes, SDKs): base_url "
              f"{gateway}/v1, api_key <farm-key>.",
              f"- Anthropic-compatible: base_url {gateway}, POST /v1/messages.",
              f"- MCP clients: Streamable HTTP {base}/mcp with "
              "Authorization: Bearer <farm-key>.",
              f"- Qdrant clients: POST {base}/api/addons/qdrant/proxy only.",
              f"- Skills: {base}/skills (and /skills/index.json).",
              f"- Prompts: {base}/prompts (and /prompts/index.json).",
              f"- Plugins: {base}/api/addons/plugins/bundle (companion sync).",
              ""]
    lines += ["## Machine-readable config", "```json",
              json.dumps(machine, indent=2), "```"]
    return "\n".join(lines)


@router.get("/api/endpoints")
async def endpoints(request: Request):
    base, gateway = _urls(request)
    rec = access.current_key_record() or {}
    user = (access.session_user() or rec.get("name") or "console")
    caps = _capabilities(request)
    systems = []
    for s in (_llama(caps, gateway), _qdrant(request, base),
              _mcp(_addon_base(request)), _skills(request, base),
              _prompts(request, base),
              _agents(request, base), _plugins(base), _obsidian(request, base),
              _terminal(base)):
        if s:
            systems.append(s)
    if features.assistant_enabled():
        systems.append({
            "id": "assistant", "name": "Assistant", "icon": "fa-wand-magic-sparkles",
            "description": "Farm assistant API (chat/vision/audio/memory)",
            "endpoints": [
                _ep("Assistant chat (SSE)", base + "/api/assistant/chat",
                    "POST"),
                _ep("Assistant config", base + "/api/assistant/config"),
            ],
        })
    feats = access.features_for_request(request)
    addons = feats.get("addons") or {}
    mapping = {
        "skills": addons.get("skills", False),
        "prompts": addons.get("prompts", False),
        "agents": addons.get("agents", False),
        "mcp": addons.get("mcp", False),
        "plugins": addons.get("plugins", False),
        "qdrant": addons.get("memory", False),
        "obsidian": addons.get("memory", False),
        "terminal": addons.get("terminal", False),
        "assistant": bool(feats.get("assistant", False)),
    }
    systems = [s for s in systems if mapping.get(s.get("id"), True)]
    for s in systems:
        s["config_text"] = _system_text(s)
    return {"base": base, "gateway": gateway, "user": user,
            "systems": systems,
            "all_in_one": _all_in_one(user, base, gateway, systems)}
