"""OpenCode plugin directory (awesome-opencode registry)."""
import json
import os
import re
import time

import httpx

import catalog_cache

from . import config

_SOURCE = ("https://raw.githubusercontent.com/awesome-opencode/"
           "awesome-opencode/main/dist/registry.json")
_CACHE = {"ts": 0.0, "items": None}
_TTL = 86400


def _cache_path() -> str:
    # legacy unsigned cache; adopted once into catalog_cache
    return os.path.join(config.config_dir(), "plugins_catalog_v2.json")


def _disk(allow_stale: bool):
    legacy = _cache_path()
    if os.path.exists(legacy):
        try:
            with open(legacy, encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, dict) and isinstance(old.get("items"), list):
                catalog_cache.save("plugins", old, _SOURCE,
                                   created=float(old.get("ts") or 0) or None)
            os.remove(legacy)
        except Exception:
            pass
    data, _info = catalog_cache.load("plugins", _TTL, allow_stale)
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data.setdefault("ts", 0.0)
        return data
    return None


def _npm_name(entry: dict):
    hp = str(entry.get("homepageUrl") or "")
    m = re.search(r"npmjs\.com/package/((?:@[^/]+/)?[^/?#]+)", hp)
    if m:
        return m.group(1)
    name = str(entry.get("displayName") or "").strip()
    if re.match(r"^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+$", name, re.I):
        return name
    m = re.search(r"opencode plugin add\s+([@A-Za-z0-9._/-]+)",
                  str(entry.get("installation") or ""))
    return m.group(1) if m else ""


_UNSUPPORTED = (
    "tui", "terminal ui", "opentui", "tmux", "canvas", "plannotator",
    "oauth", "auth", "login", "language server", "lsp", "gui", "vscode",
    "neovim",
)
_PARTIAL = (
    "event stream", "session api", "background", "worktree", "tracking",
    "telemetry", "provider auth",
)


def _compat(entry: dict) -> tuple[str, str]:
    text = " ".join([
        str(entry.get("displayName") or ""),
        str(entry.get("tagline") or ""),
        str(entry.get("description") or ""),
        " ".join(str(x) for x in (entry.get("tags") or [])),
        str(entry.get("installation") or ""),
    ]).lower()
    for word in _UNSUPPORTED:
        if word in text:
            return "unsupported", f"needs {word}"
    for word in _PARTIAL:
        if word in text:
            return "partial", f"uses {word}"
    return "likely", "basic tools/hooks"


def _norm(entry: dict) -> dict:
    compat, reason = _compat(entry)
    return {
        "id": str(entry.get("productId") or "")[:120],
        "compat": compat,
        "compat_reason": reason,
        "name": str(entry.get("displayName") or entry.get("productId") or "")[:160],
        "description": str(entry.get("description") or entry.get("tagline") or "")[:1200],
        "tagline": str(entry.get("tagline") or "")[:300],
        "repo": str(entry.get("repoUrl") or "")[:500],
        "homepage": str(entry.get("homepageUrl") or "")[:500],
        "npm": _npm_name(entry),
        "tags": [str(x)[:40] for x in (entry.get("tags") or [])][:20],
        "install": str(entry.get("installation") or "")[:2000],
    }


async def fetch(force: bool = False) -> list:
    now = time.time()
    if not force and _CACHE["items"] is not None and now - _CACHE["ts"] < _TTL:
        return list(_CACHE["items"])
    if not force:
        data = _disk(allow_stale=False)
        if data is not None:
            _CACHE.update({"ts": float(data["ts"]), "items": data["items"]})
            return list(data["items"])
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
            r = await c.get(_SOURCE)
            r.raise_for_status()
            raw = r.json()
    except Exception:
        if _CACHE["items"]:
            return list(_CACHE["items"])
        data = _disk(allow_stale=True)  # offline: last verified or bundled
        if data is not None:
            return list(data["items"])
        raise
    items = [_norm(x) for x in raw
             if isinstance(x, dict) and x.get("type") == "plugins"]
    items.sort(key=lambda x: x["name"].lower())
    _CACHE.update({"ts": now, "items": items})
    try:
        catalog_cache.save("plugins", {"ts": now, "items": items}, _SOURCE)
    except Exception:
        pass
    return items
