"""Farm-managed slash commands (shared by every user)."""
import json
import os

from . import config


def _path() -> str:
    d = config.config_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "commands.json")


def list_commands() -> list:
    try:
        vals = json.load(open(_path(), encoding="utf-8"))
    except Exception:
        return []
    return [v for v in (vals or []) if isinstance(v, dict)] if isinstance(vals, list) else []


def save_commands(vals) -> list:
    clean = []
    for c in (vals or []):
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip().lstrip("/")[:80]
        tpl = str(c.get("template") or "").strip()
        if not name or not tpl:
            continue
        clean.append({
            "name": name,
            "description": str(c.get("description") or "")[:300],
            "template": tpl[:8000],
            "agent": str(c.get("agent") or "")[:80],
            "model": str(c.get("model") or "")[:200],
            "subagent": bool(c.get("subagent")),
        })
    with open(_path(), "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
    return clean
