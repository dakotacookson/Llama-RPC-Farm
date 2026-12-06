"""Built-in, read-only Agent Skills.

Built-ins are served from code (not the mutable skills store), so they cannot
be deleted or overwritten. Their Markdown is rendered per request: the farm's
LAN URL and the caller's own access key are substituted, which lets every user
follow the same guide against their own machine/key.
"""
import os

SKILLS_API = "farm-skills-api"

_TEMPLATE = """---
name: farm-skills-api
description: Manage Farm Addons content exposed by this Llama RPC Farm API — MCP servers, Skills, prompts, and private custom agents. Use when asked to add, update, remove, inspect, or connect any of them.
license: MIT
metadata:
  version: "2.0"
  builtin: "true"
---

# Farm Addons API

This built-in guide is read-only and cannot be deleted or edited. Copy it if
you want your own editable version.

- **Management API (HTTPS):** `{{FARM_URL}}`
- **Plain addon endpoint (LAN, no CA/TLS):** `{{FARM_ADDONS_URL}}`
- **Your access key:** `{{FARM_KEY}}`
- **Auth header:** `Authorization: Bearer {{FARM_KEY}}`

The plain endpoint exposes only content, not management APIs:

```text
{{FARM_ADDONS_URL}}/mcp       aggregated MCP (Streamable HTTP)
{{FARM_ADDONS_URL}}/skills    skill manifest/files
{{FARM_ADDONS_URL}}/prompts   prompt catalog/files
{{FARM_ADDONS_URL}}/agents    agent-role manifest/files
```

Management stays on HTTPS (`{{FARM_URL}}/api/addons/...`). Use the plain URL for
local/LAN clients; use HTTPS or a trusted reverse proxy for public/remote
clients.

## Auth, ownership, scoping

- Every management call needs `Authorization: Bearer ...`; the MCP endpoint
  needs it too.
- Skills, prompts, and custom agents you create are **private to your key**.
  Admins see all. Shared/global items are admin-managed.
- Per-key grants still apply: `skills`, `prompts`, `agents`, `mcp_servers`,
  `mcp_tools`, `mcp_destructive`, and the `agents` role allowlist.
- Scoped content URLs are HMAC-derived (`/skills/k/<token>`,
  `/prompts/k/<token>`, `/agents/k/<token>`). Raw keys in URLs are rejected.
  Treat a scoped URL as a secret.

## MCP

One aggregated MCP endpoint:

```text
{{FARM_ADDONS_URL}}/mcp
```

- Transport: **Streamable HTTP** (not legacy SSE). Send the Bearer header.
- OpenCode: `mcp.servers.farm-addons` with `type: remote`, `url`, `headers`,
  `oauth: false`.
- Claude Code: `claude mcp add --transport http farm-addons <url> --header ...`.
- Discovery meta-tools: `addons_list_servers`, `addons_list_tools`,
  `addons_search_tools`.
- Upstream tools are namespaced `<server>__<tool>`; per-key server/tool grants
  are enforced server-side.
- Management: `GET /api/addons/status`, `/api/addons/clients`,
  `/api/addons/mcp/servers`.

## Skills

Management:

```bash
curl -fsS -H "Authorization: Bearer {{FARM_KEY}}" \
  "{{FARM_URL}}/api/addons/skills"

curl -fsS -X POST -H "Authorization: Bearer {{FARM_KEY}}" \
  -H "Content-Type: application/json" \
  -d '{"name":"my-skill","description":"What it does","body":"## When to use"}' \
  "{{FARM_URL}}/api/addons/skills"
```

- Import a folder without rewriting: Harness `skill_import` with
  `{"path":"Downloads/skills/my-skill"}`; or zip-upload to
  `/api/addons/skills/upload` (25 MiB).
- Update with `PUT /api/addons/skills/{slug}` and complete `content`; delete
  with `DELETE`.
- Content: `{{FARM_ADDONS_URL}}/skills`,
  `/skills/index.json`, `/skills/export.zip`, scoped `/skills/k/<token>`.
- The built-in skill is immutable and always visible.

## Prompts

- Management: `GET/POST /api/addons/prompts`, `GET/PUT/DELETE
  /api/addons/prompts/{slug}`, `/upload`, `/install`, `/export.zip`,
  `/client-config`.
- Harness tools: `prompt_create`, `prompt_update`, `prompt_delete`,
  `prompt_import`.
- Content: `{{FARM_ADDONS_URL}}/prompts` and scoped
  `/prompts/k/<token>` (index.json + `<slug>/PROMPT.md`).
- Prompts are private to the creating key; admins see all.

## Agents

- Management: `GET/POST /api/addons/agents`,
  `GET/PUT/DELETE /api/addons/agents/{id}`, `/export.zip`.
- Harness tools: `agent_create`, `agent_update`, `agent_delete`,
  `agent_import`; then call the role with `spawn_agents` using `agent`.
- Custom agents are private to the creating key and gated by the **Agents**
  addon plus the key’s `agents` allowlist. Built-in `agents/team/*.md` roles are
  read-only.
- Content: `{{FARM_ADDONS_URL}}/agents`, `/agents/index.json`,
  `/agents/export.zip`, scoped `/agents/k/<token>`.
- Attached model: set in the agent frontmatter (`model:`) or inherit the chat
  model.

## Not part of this skill

The Kanban board is a Harness feature, not a Farm Addons content API. Use the
Harness board tools/UI (`/api/assistant/board`, `/board` in the TUI) for cards,
comments, attachments, and workspaces.

## Rules

- Never share your access key or scoped content URLs.
- Review executable skill/agent content before running it.
- Built-ins are immutable; editing/deleting another key’s private item returns
  `403`.
- Plain HTTP is for trusted LAN/VPN only; management stays on HTTPS.
"""

_BUILTINS = {
    SKILLS_API: {
        "name": SKILLS_API,
        "description": ("Manage Farm Addons content exposed by this Llama RPC Farm "
                        "API: MCP servers, Skills, prompts, and private custom agents."),
        "version": "2.0",
        "template": _TEMPLATE,
    },
}


def is_builtin(slug: str) -> bool:
    return str(slug or "") in _BUILTINS


def entries() -> list:
    out = []
    for slug, meta in _BUILTINS.items():
        out.append({
            "slug": slug,
            "name": slug,
            "description": meta["description"],
            "files": 1,
            "size": len(meta["template"]),
            "updated": 0,
            "builtin": True,
            "readonly": True,
            "version": meta["version"],
        })
    return out


def base_url(request) -> str:
    """LAN URL for this farm (machine IP), or FARM_PUBLIC_URL when set."""
    override = (os.environ.get("FARM_PUBLIC_URL") or "").strip().rstrip("/")
    if override:
        return override
    try:
        import standalone
        if standalone.enabled():
            return standalone.base_url()
    except Exception:
        pass
    scheme = "https"
    port = 8199
    try:
        import os as _os
        if str(_os.environ.get("FARM_TLS_CERT") or "").strip() == "":
            scheme, port = "http", 8199
    except Exception:
        pass
    host = ""
    try:
        import local_node
        host = local_node.local_ip() or ""
        if not host or host.startswith("127."):
            ips = sorted(local_node.local_ips() or [])
            host = ips[0] if ips else ""
    except Exception:
        host = ""
    if not host:
        host = getattr(getattr(request, "url", None), "hostname", "") or "127.0.0.1"
    default = 443 if scheme == "https" else 80
    suffix = "" if port in (None, default) else f":{port}"
    return f"{scheme}://{host}{suffix}"


def addon_url(request) -> str:
    try:
        from . import plain_http
        if plain_http.enabled():
            return plain_http.base_url(request)
    except Exception:
        pass
    return base_url(request)


def render(slug: str, request, key: str = "") -> str:
    meta = _BUILTINS.get(str(slug or ""))
    if not meta:
        return ""
    url = base_url(request)
    shown_key = (key or "").strip() or "<your-access-key>"
    return (meta["template"]
            .replace("{{FARM_URL}}", url)
            .replace("{{FARM_ADDONS_URL}}", addon_url(request))
            .replace("{{FARM_KEY}}", shown_key))


def zip_entries(request, key: str = "") -> list:
    """[(slug, skILL.md text)] for export/sync."""
    return [(slug, render(slug, request, key)) for slug in _BUILTINS]
