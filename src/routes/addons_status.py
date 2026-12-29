"""Farm Addons: overview, endpoint config, generated SKILL.md + client snippets."""
import os

import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, Response

import access
from farm_addons import config, deps, runtimes, updates, backup, compat, plain_http
from farm_addons.manager import manager

router = APIRouter()


def _require_admin():
    # Admin = the presented KEY's admin flag (or first-run before any key).
    # Do NOT use gate_open(): it means "visibility unrestricted", so a
    # non-admin key with no model scope would otherwise pass.
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


def _endpoint_url(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/mcp"


def _https_endpoint_url(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/mcp"


def _plain_endpoint_url(request: Request) -> str:
    return plain_http.url(request, "/mcp")


def _tls_ca_url(request: Request) -> str:
    if not (os.environ.get("FARM_TLS_CA") or "").strip():
        return ""
    return str(request.base_url).rstrip("/") + "/api/tls/ca.crt"


@router.get("/api/addons/status")
async def status(request: Request):
    cfg = config.load()
    conns = manager.connections()
    ch = await run_in_threadpool(endpoint_choices, request)
    return {
        "endpoint": ch["recommended"],
        "endpoint_why": ch["recommended_why"],
        "endpoint_trusted": ch["trusted"],
        "endpoint_lan": ch["lan"],
        "endpoint_https": _https_endpoint_url(request),
        "plain_http": plain_http.enabled(),
        "plain_bind": plain_http.bind(),
        "runtimes": runtimes.detect(),
        "servers": manager.status_list(),
        "connected": sum(1 for c in conns),
        "tools": sum(len(c.tools) for c in conns),
        "pending_updates": updates.cached(),
        "allowed_hosts": (cfg.get("endpoint") or {}).get("allowed_hosts") or [],
        "tls_ca_url": _tls_ca_url(request),
        "compatibility": compat.matrix(),
    }


@router.get("/api/addons/compatibility")
async def compatibility():
    return compat.matrix()


class EndpointIn(pydantic.BaseModel):
    allowed_hosts: list[str] | None = None
    allowed_origins: list[str] | None = None
    public_url: str | None = None   # e.g. https://farm.example.com (reverse proxy)


@router.get("/api/addons/endpoint")
async def get_endpoint(request: Request):
    cfg = config.load()
    ch = await run_in_threadpool(endpoint_choices, request)
    return {**(cfg.get("endpoint") or {}),
            "url": ch["recommended"], "url_why": ch["recommended_why"],
            "trusted_urls": ch["trusted"], "lan_url": ch["lan"],
            "https_url": _https_endpoint_url(request)}


@router.patch("/api/addons/endpoint")
async def set_endpoint(k: EndpointIn):
    _require_admin()
    cfg = config.load()
    ep = cfg.get("endpoint") or {}
    if k.allowed_hosts is not None:
        ep["allowed_hosts"] = [h.strip() for h in k.allowed_hosts if h.strip()]
    if k.allowed_origins is not None:
        ep["allowed_origins"] = [o.strip() for o in k.allowed_origins if o.strip()]
    if k.public_url is not None:
        pub = k.public_url.strip()
        if pub and not pub.lower().startswith(("https://", "http://")):
            pub = "https://" + pub
        ep["public_url"] = pub.rstrip("/")
    cfg["endpoint"] = ep
    config.save(cfg)
    try:
        from farm_addons import asgi as _asgi
        await run_in_threadpool(_asgi._refresh_security, True)
    except Exception:
        pass
    return ep


def _client_snippets(url: str) -> list:
    """Verified copy-paste configs for supported MCP clients (one source of
    truth for the Client Config modal and the generated SKILL.md)."""
    def fill(t):
        return t.replace("<URL>", url).replace("<KEY>", "<farm-key>")

    opencode = fill("""{
  "mcp": {
    "servers": {
      "farm-addons": {
        "type": "remote",
        "url": "<URL>",
        "headers": { "Authorization": "Bearer <KEY>" },
        "oauth": false
      }
    }
  }
}""")
    cursor = fill("""{
  "mcpServers": {
    "farm-addons": {
      "url": "<URL>",
      "headers": { "Authorization": "Bearer <KEY>" }
    }
  }
}""")
    claude = ("claude mcp add --transport http farm-addons " + url + " " +
              chr(92) + "\n" +
              '  --header "Authorization: Bearer <farm-key>"')
    codex = fill("""[mcp_servers.farm-addons]
url = "<URL>"
http_headers = { Authorization = "Bearer <KEY>" }""")
    hermes = fill("""mcp_servers:
  farm-addons:
    url: "<URL>"
    headers:
      Authorization: 'Bearer <KEY>'""")
    openclaw = fill("""{
  "mcp": {
    "servers": {
      "farm-addons": {
        "url": "<URL>",
        "transport": "streamable-http",
        "enabled": true,
        "headers": { "Authorization": "Bearer <KEY>" }
      }
    }
  }
}""")
    gemini = fill("""{
  "mcpServers": {
    "farm-addons": {
      "httpUrl": "<URL>",
      "headers": { "Authorization": "Bearer <KEY>" }
    }
  }
}""")
    cline = fill("""{
  "mcpServers": {
    "farm-addons": {
      "url": "<URL>",
      "headers": { "Authorization": "Bearer <KEY>" }
    }
  }
}""")
    roo = fill("""{
  "mcpServers": {
    "farm-addons": {
      "url": "<URL>",
      "headers": { "Authorization": "Bearer <KEY>" }
    }
  }
}""")
    windsurf = fill("""{
  "mcpServers": {
    "farm-addons": {
      "serverUrl": "<URL>",
      "headers": { "Authorization": "Bearer <KEY>" }
    }
  }
}""")
    return [
        {"name": "OpenCode (V2)", "language": "jsonc", "snippet": opencode},
        {"name": "Cursor", "language": "json", "snippet": cursor},
        {"name": "Claude Code", "language": "bash", "snippet": claude},
        {"name": "Codex (~/.codex/config.toml)", "language": "toml", "snippet": codex},
        {"name": "Hermes Agent (~/.hermes/config.yaml)", "language": "yaml", "snippet": hermes},
        {"name": "OpenClaw (openclaw.json)", "language": "json5", "snippet": openclaw},
        {"name": "Gemini CLI (~/.gemini/settings.json)", "language": "json", "snippet": gemini},
        {"name": "Cline (cline_mcp_settings.json)", "language": "json", "snippet": cline},
        {"name": "Roo Code (MCP settings)", "language": "json", "snippet": roo},
        {"name": "Windsurf (~/.codeium/windsurf/mcp_config.json)", "language": "json", "snippet": windsurf},
    ]


def _build_skill_md(request: Request) -> str:
    conns = manager.connections_allowed()
    url = endpoint_choices(request)["recommended"]
    try:
        import access as _access
        scope = _access.mcp_allow()
    except Exception:
        scope = None
    scope_line = ("all enabled servers" if scope is None
                  else (", ".join(sorted(scope)) or "none"))
    try:
        import datetime
        generated = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        generated = ""

    total_tools = sum(len(c.tools) for c in conns)
    lines = [
        "---",
        "name: farm-addons",
        "description: >",
        "  Use Farm Addons when you need the MCP servers hosted by the",
        "  Llama-RPC-Farm box. One authenticated Streamable-HTTP endpoint",
        "  aggregates every installed MCP server; tools are namespaced as",
        "  <server>__<tool>.",
        'compatibility: "Requires network access to the Farm box and a valid farm access key."',
        "metadata:",
        '  version: "0.1"',
        f'  endpoint: "{url}"',
        f'  scope: "{scope_line}"',
        f'  generated: "{generated}"',
        "---",
        "",
        "# Farm Addons",
        "",
        f"**Endpoint:** `{url}`  ",
        "**Transport:** Streamable HTTP (JSON-RPC 2.0).  ",
        "**Auth:** send `Authorization: Bearer <farm access key>` on every request.",
        "",
        "## What this key can use",
        f"This document was generated for a key scoped to: **{scope_line}**.",
        f"Currently **{len(conns)}** server(s): **{total_tools}** upstream tools (+ 3 discovery meta-tools = {total_tools + 3} total).",
        "If a server is missing here, it is not enabled or not allowed for this key.",
        "",
        "## Discovery tools (always available)",
        "- `addons_list_servers` — servers you may use (namespace, status, tool count).",
        "- `addons_list_tools` — every tool you may call.",
        "- `addons_search_tools {query}` — substring search over tool names/descriptions.",
        "",
        "## Servers and tools",
    ]
    if not conns:
        lines.append("_No MCP servers are currently connected for this key._")
    for c in conns:
        srv = c.server
        meta = []
        if srv.get("transport"):
            meta.append(str(srv["transport"]))
        if srv.get("runtime"):
            meta.append(str(srv["runtime"]))
        if srv.get("version"):
            meta.append("v" + str(srv["version"]))
        meta.append(str(c.status))
        meta.append(f"{len(c.tools)} tools")
        lines.append(f"### {c.namespace}")
        lines.append(f"_{srv.get('display_name') or c.namespace} — "
                     f"{' · '.join(meta)}_")
        if not c.tools:
            lines.append("- (no tools reported)")
        for t in c.tools:
            desc = (t.description or "").strip().replace("\n", " ")
            if len(desc) > 300:
                desc = desc[:299].rstrip() + "…"
            lines.append(f"- `{c.namespace}__{t.name}` — {desc}")
        lines.append("")

    dep_section = []
    for c in conns:
        keys = sorted((c.server.get("env_enc") or {}).keys())
        miss = deps.needs_env(c.server)
        if keys or miss:
            note = f"env: {', '.join(keys) or '—'}"
            if miss:
                note += f" · needs {', '.join(miss)} (hub provisions a managed service)"
            st = c.server.get("dep_state") or {}
            for did, info in st.items():
                if isinstance(info, dict) and info.get("url"):
                    note += f" · {did} provisioned at {info['url']}"
            dep_section.append(f"- `{c.namespace}` — {note}")
    if not dep_section:
        dep_section = ["_No external service dependencies detected._"]
    lines += ["## Dependencies", *dep_section, ""]

    lines += [
        "## Calling a tool (example)",
        "```bash",
        f"curl -s -X POST '{url}' \\",
        "  -H 'Authorization: Bearer <farm access key>' \\",
        "  -H 'Content-Type: application/json' \\",
        "  -H 'Accept: application/json, text/event-stream' \\",
        "  -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\","
        "\"params\":{\"name\":\"<server>__<tool>\",\"arguments\":{}}}'",
        "```",
        "Responses are Server-Sent Events: an `event: message` line followed "
        "by a `data: {json}` line.",
        "",
        "## Client configuration",
        *sum(([f"### {c['name']}", f"```{c['language']}", c["snippet"], "```", ""]
              for c in _client_snippets(url)), []),
        "> Older opencode uses a flat `mcp.<name>` object (no `servers` wrapper).",
        "",
        "## Notes",
        "- Skills and knowledge/RAG tools will appear here in later phases.",
        "- A 401 means the key is wrong/revoked; a 421 means the Host header "
        "is not allowlisted (add it in Farm Addons endpoint settings).",
    ]
    return "\n".join(lines)



@router.get("/api/addons/skill-md")
async def skill_md(request: Request):
    md = await run_in_threadpool(_build_skill_md, request)
    return PlainTextResponse(md, media_type="text/markdown")


def endpoint_choices(request: Request) -> dict:
    """Every URL that reaches /mcp, and the one to hand to clients.

    A publicly trusted URL (configured public URL, tailscale serve) works on
    and off the LAN with no private CA, so it is recommended when present.
    Otherwise the plain-HTTP LAN listener (no CA, trusted network only),
    else the farm's own HTTPS (needs the farm CA)."""
    from farm_addons import endpoints
    trusted = endpoints.trusted_urls()
    lan = _plain_endpoint_url(request) if plain_http.enabled() else ""
    https = _https_endpoint_url(request)
    if trusted:
        rec, why = trusted[0], "trusted certificate, works anywhere it is reachable, no CA to install"
    elif lan:
        rec, why = lan, "LAN only, plain HTTP, no CA to install"
    else:
        rec, why = https, "farm HTTPS: clients must trust the farm CA"
    return {"recommended": rec, "recommended_why": why, "trusted": trusted,
            "lan": lan, "https": https}


@router.get("/api/addons/clients")
async def clients(request: Request):
    ch = await run_in_threadpool(endpoint_choices, request)
    url = ch["recommended"]
    return {"url": url,
            "recommended_why": ch["recommended_why"],
            "trusted_urls": ch["trusted"],
            "lan_url": ch["lan"],
            "https_url": ch["https"],
            "plain_http": plain_http.enabled(),
            "tls_ca_url": _tls_ca_url(request),
            "note": ("Use the recommended URL. A trusted URL (public or Tailscale) needs "
                     "no CA and works off the LAN; the plain-HTTP LAN endpoint needs no CA "
                     "but is for a trusted network; the farm HTTPS endpoint needs the farm "
                     "CA. All enforce keys and addon grants."),
            "clients": _client_snippets(url)}


@router.get("/api/addons/backup.zip")
async def backup_zip(request: Request):
    """Per-user backup bundle: allowed skills + memory + (admin) config."""
    try:
        data = await run_in_threadpool(backup.build, request)
    except Exception as e:
        raise HTTPException(500, f"backup failed: {e}")
    name = "farm-addons-backup.zip"
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition":
                             f'attachment; filename="{name}"'})


@router.post("/api/addons/backup/restore")
async def backup_restore(request: Request, restore_memory: bool = False,
                         restore_config: bool = False):
    """Restore a bundle. Skills import under the caller's ownership; memory
    and config restore only when explicitly requested (config = admin only)."""
    body = await request.body()
    if not body:
        raise HTTPException(400, "empty body; POST the backup zip bytes")
    try:
        result = await run_in_threadpool(
            backup.restore, request, body,
            restore_memory=restore_memory,
            restore_config=restore_config)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"restore failed: {e}")
    return {"ok": True, **result}
