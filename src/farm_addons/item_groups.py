"""Organizational groups for Farm Addons items.

Groups are discovery/selection bundles only. They never grant access:
per-key allowlists and chat/agent selections remain authoritative.
"""
from __future__ import annotations

import os
import re
import threading

import yaml

from . import config

_LOCK = threading.RLock()
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
KINDS = ("mcp", "skills", "prompts", "plugins")


def _path() -> str:
    return os.path.join(config.config_dir(), "item_groups.yaml")


def _load() -> list:
    try:
        with open(_path(), encoding="utf-8") as f:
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


def list_groups(kind: str = "") -> list:
    kind = str(kind or "").strip()
    with _LOCK:
        vals = _load()
    return [g for g in vals if not kind or str(g.get("kind") or "") == kind]


def get_group(kind: str, gid: str):
    kind = str(kind or "").strip()
    gid = str(gid or "").strip()
    for g in list_groups(kind):
        if str(g.get("id") or "") == gid:
            return g
    return None


def save_group(data: dict) -> dict:
    kind = str(data.get("kind") or "").strip()
    if kind not in KINDS:
        raise ValueError("kind must be one of: " + ", ".join(KINDS))
    gid = str(data.get("id") or "").strip()
    if not _SLUG_RE.match(gid):
        raise ValueError("group id must be lowercase letters, numbers, hyphens")
    rec = {
        "kind": kind,
        "id": gid,
        "name": str(data.get("name") or gid).strip()[:120],
        "description": str(data.get("description") or "").strip()[:2000],
        "members": sorted({str(x).strip()[:160]
                           for x in (data.get("members") or [])
                           if str(x).strip()}),
    }
    with _LOCK:
        vals = _load()
        for i, g in enumerate(vals):
            if str(g.get("kind")) == kind and str(g.get("id")) == gid:
                vals[i] = rec
                break
        else:
            vals.append(rec)
        _save(vals)
    return rec


def delete_group(kind: str, gid: str) -> bool:
    kind = str(kind or "").strip()
    gid = str(gid or "").strip()
    with _LOCK:
        vals = _load()
        kept = [g for g in vals
                if not (str(g.get("kind")) == kind and str(g.get("id")) == gid)]
        if len(kept) == len(vals):
            return False
        _save(kept)
        return True


def for_item(kind: str, item_id: str) -> list:
    item_id = str(item_id or "").strip()
    return [g for g in list_groups(kind) if item_id in (g.get("members") or [])]


def expand(kind: str, values) -> list:
    """Expand group ids in a selection to member item ids.

    Accepts both bare group ids and ``group:<id>``. Unknown values pass
    through unchanged so direct item selections keep working.
    """
    if values is None:
        return []
    out = []
    seen = set()
    groups = {str(g.get("id")): g for g in list_groups(kind)}
    for raw in values:
        val = str(raw or "").strip()
        if not val:
            continue
        gid = val[6:] if val.startswith("group:") else val
        members = None
        if gid in groups:
            members = groups[gid].get("members") or []
        for item in ([val] if members is None else members):
            s = str(item or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out
