"""Agent groups: shared permission/role bundles for Farm Addons agents.

Groups are runtime config, not catalog content. They assign agents to a role
and can add permissions and standing instructions that are merged into every
member agent at profile-resolution time.
"""
from __future__ import annotations

import os
import re
import threading

import yaml

from . import config

_LOCK = threading.RLock()
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

DEFAULT_GROUPS = [{
    "id": "universal",
    "name": "Universal Assistant",
    "description": "General-purpose group with every tool enabled.",
    "agents": ["universal-assistant"],
    "permissions": [{"action": "edit", "resource": "*", "effect": "allow"},
                    {"action": "shell", "resource": "*", "effect": "allow"}],
    "capabilities": {
        "board": True, "kanban": True, "automations": True,
        "subagents": True, "memory": True, "terminal": True,
        "mcp": True, "code": True, "docs": True, "skills": True,
        "machines": True,
    },
    "instructions": ("You are the universal assistant. Handle any request "
                     "end-to-end, use every available tool when useful, and "
                     "respect all access and security restrictions."),
}]


def _path() -> str:
    return os.path.join(config.config_dir(), "agent_groups.yaml")


def _load() -> list:
    path = _path()
    if not os.path.exists(path):
        vals = [dict(g) for g in DEFAULT_GROUPS]
        try:
            _save(vals)
        except Exception:
            pass
        return vals
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:
        return []
    vals = data.get("groups") if isinstance(data, dict) else data
    return [v for v in (vals or []) if isinstance(v, dict)]


def _save(vals: list):
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump({"groups": vals}, f, sort_keys=False, allow_unicode=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _clean_permissions(vals) -> list:
    out = []
    for p in (vals or []):
        if not isinstance(p, dict):
            continue
        action = str(p.get("action") or "").strip()
        effect = str(p.get("effect") or "").strip().lower()
        if action and effect in ("allow", "deny"):
            out.append({"action": action, "resource": str(p.get("resource") or "*"),
                        "effect": effect})
    return out


def list_groups() -> list:
    with _LOCK:
        return _load()


def get_group(gid: str):
    gid = str(gid or "").strip()
    for g in list_groups():
        if str(g.get("id")) == gid:
            return g
    return None


def _clean_capabilities(vals) -> dict:
    if isinstance(vals, dict):
        return {str(k): bool(v) for k, v in vals.items() if str(k).strip()}
    return {str(x).strip(): True for x in (vals or []) if str(x).strip()}


def style_for(slug: str) -> str:
    val = ""
    for g in for_agent(slug):
        s = str(g.get("style") or "").strip().lower()
        if s:
            val = s
    return val


def capabilities_for(slug: str) -> dict:
    out = {}
    for g in for_agent(slug):
        out.update(_clean_capabilities(g.get("capabilities")))
    return out


def save_group(data: dict) -> dict:
    gid = str(data.get("id") or "").strip()
    if not _SLUG_RE.match(gid):
        raise ValueError("group id must be lowercase letters, numbers, hyphens")
    rec = {
        "id": gid,
        "name": str(data.get("name") or gid).strip()[:120],
        "description": str(data.get("description") or "").strip()[:2000],
        "style": str(data.get("style") or "").strip().lower()[:40],
        "agents": [str(x).strip()[:100] for x in (data.get("agents") or [])
                   if str(x).strip()],
        "permissions": _clean_permissions(data.get("permissions")),
        "capabilities": _clean_capabilities(data.get("capabilities")),
        "instructions": str(data.get("instructions") or "").strip()[:8000],
    }
    with _LOCK:
        vals = _load()
        for i, g in enumerate(vals):
            if str(g.get("id")) == gid:
                vals[i] = rec
                break
        else:
            vals.append(rec)
        _save(vals)
    return rec


def delete_group(gid: str) -> bool:
    gid = str(gid or "").strip()
    with _LOCK:
        vals = _load()
        kept = [g for g in vals if str(g.get("id")) != gid]
        if len(kept) == len(vals):
            return False
        _save(kept)
        return True


def for_agent(slug: str) -> list:
    slug = str(slug or "").strip()
    return [g for g in list_groups() if slug in (g.get("agents") or [])]


def permissions_for(slug: str) -> list:
    out = []
    for g in for_agent(slug):
        out.extend(g.get("permissions") or [])
    return out


def instructions_for(slug: str) -> str:
    chunks = []
    for g in for_agent(slug):
        text = str(g.get("instructions") or "").strip()
        if text:
            chunks.append(f"Agent group — {g.get('name') or g.get('id')}:\n{text}")
    return "\n\n".join(chunks)
