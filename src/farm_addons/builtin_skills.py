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
description: Upload, edit, and delete your own Agent Skills through this Llama RPC Farm API. Use when asked to add, update, or remove a skill on the farm.
license: MIT
metadata:
  version: "1.1"
  builtin: "true"
---

# Farm Skills API

This built-in guide is read-only and cannot be deleted or edited. Copy it if
you want your own editable version.

- **Farm URL:** `{{FARM_URL}}`
- **Your access key:** `{{FARM_KEY}}`
- **Auth header:** `Authorization: Bearer {{FARM_KEY}}`

Your uploads are **private to your key**. Admins see all skills; other users do
not see yours unless an admin grants the skill explicitly. Never share this
file or your key.

## List your skills

```bash
curl -fsS \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  "{{FARM_URL}}/api/addons/skills"
```

## Create a skill from JSON

```bash
curl -fsS -X POST \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  -H "Content-Type: application/json" \\
  -d '{"name":"my-skill","description":"What this skill does","body":"## When to use\\n..."}' \\
  "{{FARM_URL}}/api/addons/skills"
```

The server derives the slug (lowercase letters/numbers/hyphens) and returns
`{"ok":true,"slug":"my-skill","owner":"..."}`.

## Import an existing skill folder without rewriting it

When using the Harness agent, call the `skill_import` tool with the folder path
on the desktop instead of reading and recreating every file:

```json
{"path": "Downloads/skills/my-skill"}
```

You can also point it at a folder containing several skill folders. The farm
zips and installs the files byte-for-byte, then records you as the owner.

For direct HTTP clients, upload the existing folder as a zip (do not rebuild
the SKILL.md by hand):

## Upload a skill folder as a zip

A skill is a folder containing `SKILL.md` (plus optional `references/`,
`scripts/`, `assets/`).

```bash
zip -r my-skill.zip my-skill/
curl -fsS -X POST \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  --data-binary @my-skill.zip \\
  "{{FARM_URL}}/api/addons/skills/upload"
```

The response lists `installed` slugs and any per-skill `errors`. The zip limit
is 25 MiB. A slug you do not own cannot be overwritten; shared skills are
admin-managed.

## Edit one of your skills

```bash
curl -fsS -X PUT \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  -H "Content-Type: application/json" \\
  -d '{"content":"---\\nname: my-skill\\ndescription: Updated\\n---\\n\\nNew body\\n"}' \\
  "{{FARM_URL}}/api/addons/skills/my-skill"
```

`content` is the complete `SKILL.md` including frontmatter. You can only edit
skills owned by your key; admins can edit any.

## Delete one of your skills

```bash
curl -fsS -X DELETE \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  "{{FARM_URL}}/api/addons/skills/my-skill"
```

Built-in skills (including this guide) cannot be deleted.

## Import prompts

Prompts use the same private ownership model. In the Harness agent you can
create one directly with `prompt_create`, update/delete with
`prompt_update`/`prompt_delete`, or import existing files with:

```json
{"path": "Downloads/prompts/my-prompt.md"}
```

or point it at a folder. The `prompt_import` tool uploads the existing files
without rewriting them. Direct clients can POST the prompt text to
`{{FARM_URL}}/api/addons/prompts` or upload a zip to
`{{FARM_URL}}/api/addons/prompts/upload` with the same auth header. Prompts you
create are private to your key; admins see all.

## Download or sync everything

```bash
curl -fsSL \\
  -H "Authorization: Bearer {{FARM_KEY}}" \\
  "{{FARM_URL}}/skills/export.zip" -o farm-skills.zip
unzip -o farm-skills.zip -d ~/.config/opencode/skills
```

Header-capable clients can use the catalog at `{{FARM_URL}}/skills`. Clients
that cannot send headers can use the scoped base returned as
`skills_scoped_url` from `GET /api/addons/skills`; raw keys in URLs are
rejected.

## Rules

- Skill folders may contain executable scripts. Review third-party skills
  before running them.
- Built-in skills are immutable and always visible.
- Editing or deleting another user's private skill returns `403`.
"""

_BUILTINS = {
    SKILLS_API: {
        "name": SKILLS_API,
        "description": ("Upload, edit, and delete your own Agent Skills through "
                        "this Llama RPC Farm API."),
        "version": "1.1",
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
    scheme = getattr(getattr(request, "url", None), "scheme", None) or "http"
    port = getattr(getattr(request, "url", None), "port", None)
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


def render(slug: str, request, key: str = "") -> str:
    meta = _BUILTINS.get(str(slug or ""))
    if not meta:
        return ""
    url = base_url(request)
    shown_key = (key or "").strip() or "<your-access-key>"
    return (meta["template"]
            .replace("{{FARM_URL}}", url)
            .replace("{{FARM_KEY}}", shown_key))


def zip_entries(request, key: str = "") -> list:
    """[(slug, skILL.md text)] for export/sync."""
    return [(slug, render(slug, request, key)) for slug in _BUILTINS]
