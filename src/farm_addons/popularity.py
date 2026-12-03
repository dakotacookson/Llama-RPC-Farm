"""Best-effort popularity signal for registry MCP servers.

The official MCP registry exposes NO downloads/likes/stars — only
publishedAt/updatedAt. So "popularity" is derived from the package
ecosystem when a server is installable:
  - npm   -> weekly downloads  (api.npmjs.org/downloads/point/last-week/<pkg>)
  - PyPI  -> monthly downloads (pypistats.org/api/packages/<pkg>/recent)
Remote-only servers have no package metric and score 0.

Results are cached per (kind, package) for 24h; a bounded semaphore keeps
concurrency polite to the public endpoints.
"""
import asyncio
import time

import httpx

_TTL = 86400
_SEM = 8
_TIMEOUT = 12.0
_CACHE = {}  # (kind, ident) -> (ts, downloads)


def _package_targets(items):
    """Collect unique (kind, identifier) package targets from catalog items."""
    seen = set()
    targets = []
    for it in items:
        for pkg in (it.get("packages") or []):
            if not isinstance(pkg, dict):
                continue
            rt = str(pkg.get("registryType") or "").lower()
            ident = pkg.get("identifier") or ""
            if not ident:
                continue
            if rt in ("npm", "node", "npx"):
                kind = "npm"
            elif rt in ("pypi", "python", "uv", "uvx"):
                kind = "pypi"
            else:
                continue
            key = (kind, ident)
            if key not in seen:
                seen.add(key)
                targets.append(key)
    return targets


async def _fetch(client, kind, ident):
    if kind == "npm":
        url = f"https://api.npmjs.org/downloads/point/last-week/{ident}"
        r = await client.get(url)
        r.raise_for_status()
        return int((r.json() or {}).get("downloads") or 0)
    url = f"https://pypistats.org/api/packages/{ident}/recent"
    r = await client.get(url)
    r.raise_for_status()
    return int(((r.json() or {}).get("data") or {}).get("last_month") or 0)


async def compute_downloads(items, force: bool = False):
    """Return ({server_key: downloads}, stats). Keys are name@version."""
    now = time.time()
    targets = _package_targets(items)
    todo = [k for k in targets
            if force or k not in _CACHE or (now - _CACHE[k][0]) >= _TTL]
    sem = asyncio.Semaphore(_SEM)
    fetched = {"ok": 0, "failed": 0}

    async with httpx.AsyncClient(timeout=_TIMEOUT,
                                 headers={"User-Agent": "llama-rpc-farm-addons"}) as client:
        async def run(kind, ident):
            async with sem:
                try:
                    val = await _fetch(client, kind, ident)
                    _CACHE[(kind, ident)] = (time.time(), val)
                    fetched["ok"] += 1
                    return val
                except Exception:
                    fetched["failed"] += 1
                    return None

        await asyncio.gather(*(run(k, i) for (k, i) in todo))

    scores = {}
    for it in items:
        key = f"{it.get('name')}@{it.get('version') or ''}"
        best = None
        for pkg in (it.get("packages") or []):
            if not isinstance(pkg, dict):
                continue
            rt = str(pkg.get("registryType") or "").lower()
            ident = pkg.get("identifier") or ""
            if rt in ("npm", "node", "npx"):
                kind = "npm"
            elif rt in ("pypi", "python", "uv", "uvx"):
                kind = "pypi"
            else:
                continue
            hit = _CACHE.get((kind, ident))
            if hit and hit[1] is not None:
                best = hit[1] if best is None else max(best, hit[1])
        if best is not None:
            scores[key] = best

    fetched["cached"] = len(targets) - len(todo)
    fetched["targets"] = len(targets)
    return scores, fetched
