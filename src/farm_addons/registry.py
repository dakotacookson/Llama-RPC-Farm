"""Official MCP Registry client (https://registry.modelcontextprotocol.io)."""
import gzip
import json
import os
import time
from urllib.parse import quote

import httpx

import catalog_cache

BASE = (os.environ.get("FARM_MCP_REGISTRY_URL")
        or "https://registry.modelcontextprotocol.io").rstrip("/")
_TIMEOUT = 15.0
_DISK_NAME = "registry_catalog.json.gz"  # legacy unsigned cache
CACHE_NAME = "mcp-registry"


def _catalog_ttl():
    try:
        return int(os.environ.get("FARM_ADDONS_CATALOG_TTL") or 86400)
    except Exception:
        return 86400


def _catalog_max():
    """Safety ceiling for a full crawl. Default 100000 = effectively no
    functional cap (the registry currently has ~80k servers)."""
    try:
        return int(os.environ.get("FARM_ADDONS_CATALOG_MAX") or 100000)
    except Exception:
        return 100000


def _disk_path():
    try:
        from . import config
        base = config.config_dir()
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".local", "share",
                            "farm_addons")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return os.path.join(base, _DISK_NAME)


def _migrate_legacy():
    """Adopt a pre-signing cache file once (keeping its real age)."""
    path = _disk_path()
    try:
        mtime = os.stat(path).st_mtime
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            catalog_cache.save(CACHE_NAME, data, BASE, created=mtime)
        os.remove(path)
    except Exception:
        pass


def load_disk_catalog(max_age=None, allow_stale=False):
    """Return the persisted, signature-verified catalog if fresh, else None.

    ``allow_stale`` (offline fallback) also accepts an expired generation or
    the bundled snapshot."""
    if os.path.exists(_disk_path()):
        _migrate_legacy()
    ttl = max_age if max_age is not None else _catalog_ttl()
    data, _info = catalog_cache.load(CACHE_NAME, ttl, allow_stale)
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return data
    return None


def save_disk_catalog(data):
    try:
        catalog_cache.save(CACHE_NAME, data, BASE)
        return True
    except Exception:
        return False



def _official(item):
    meta = item.get("_meta") or {}
    return meta.get("io.modelcontextprotocol.registry/official") or {}


def _version_of(server, meta):
    v = server.get("version") or meta.get("version")
    if v:
        return str(v)
    for pkg in server.get("packages") or []:
        if isinstance(pkg, dict) and pkg.get("version"):
            return str(pkg["version"])
    return ""


def normalize(item) -> dict:
    server = item.get("server") if isinstance(item.get("server"), dict) else item
    meta = _official(item)
    return {
        "name": server.get("name") or "",
        "description": server.get("description") or "",
        "version": _version_of(server, meta),
        "status": meta.get("status") or "active",
        "is_latest": bool(meta.get("isLatest", True)),
        "repository": server.get("repository") or "",
        "published_at": meta.get("publishedAt") or "",
        "updated_at": (meta.get("updatedAt")
                       or meta.get("statusChangedAt") or ""),
        # raw bits the UI needs to build an install spec
        "packages": server.get("packages") or [],
        "remotes": server.get("remotes") or server.get("remote") or [],
    }


async def search(q: str, limit: int = 50, cursor: str | None = None,
                 client: httpx.AsyncClient | None = None) -> dict:
    """One page of registry results.

    Returns ``{"results": [...], "next_cursor": "..."}``. Pagination is
    cursor-based (metadata.nextCursor); pass the cursor back to continue.
    Pass ``client`` to reuse one HTTP connection across pages (much faster
    than a fresh TLS handshake per page).
    """
    q = (q or "").strip()
    params = {"version": "latest", "limit": max(1, min(int(limit or 50), 100))}
    if len(q) >= 3:
        params["search"] = q
    if cursor:
        params["cursor"] = cursor
    url = f"{BASE}/v0.1/servers"
    if client is not None:
        r = await client.get(url, params=params)
        r.raise_for_status()
        data = r.json()
    else:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.get(url, params=params)
            r.raise_for_status()
            data = r.json()
    items = data.get("servers") or data.get("data") or []
    out = [normalize(i) for i in items if isinstance(i, dict)]
    if q and len(q) < 3:
        # registry rejects <3-char searches; filter client-side instead
        ql = q.lower()
        out = [s for s in out if ql in s["name"].lower()
               or ql in s["description"].lower()]
    meta = data.get("metadata") or {}
    next_cursor = meta.get("nextCursor") or meta.get("next_cursor") or ""
    return {"results": out, "next_cursor": next_cursor}


async def browse_all(q: str = "", max_items: int | None = None,
                     cursor: str | None = None) -> dict:
    """Walk every page to grab the whole catalog for a query.

    ``max_items`` <= 0 / None means unlimited (page until the registry's
    cursor is exhausted). A 20000-item safety ceiling only guards against a
    misbehaving server returning a non-advancing cursor — it is not a
    functional cap.
    """
    results = []
    cur = cursor
    hard = _catalog_max()
    unlimited = (max_items is None) or (int(max_items) <= 0)
    ceiling = hard if unlimited else max(1, min(int(max_items), hard))
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        while len(results) < ceiling:
            used = cur
            page = await search(q, min(100, ceiling - len(results)), used,
                                client=client)
            results.extend(page["results"])
            cur = page.get("next_cursor") or ""
            if not cur or cur == used:
                break
    return {"results": results[:ceiling], "next_cursor": cur}


async def latest(name: str) -> dict | None:
    if not name:
        return None
    async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
        r = await c.get(f"{BASE}/v0.1/servers/{quote(name, safe='')}/versions/latest")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        data = r.json()
    item = data.get("server") and data or data
    return normalize(item if isinstance(item, dict) else data)
