"""Version checks for registry-installed MCP servers (notify-only)."""
import time

from . import config, registry

_CACHE = {"ts": 0.0, "pending": {}}
_TTL = 3600


async def check(force: bool = False) -> list:
    now = time.time()
    if not force and (now - _CACHE["ts"] < _TTL):
        return list(_CACHE["pending"].values())
    pending = {}
    for s in config.servers():
        if not s.get("enabled", True):
            continue
        name = s.get("registry_name")
        if not name:
            continue
        try:
            latest = await registry.latest(name)
        except Exception:
            continue
        if not latest:
            continue
        cur = str(s.get("version") or "")
        new = str(latest.get("version") or "")
        if new and new != cur:
            pending[str(s.get("id"))] = {
                "id": s.get("id"),
                "namespace": s.get("namespace"),
                "from_version": cur,
                "to_version": new,
            }
    _CACHE["ts"] = now
    _CACHE["pending"] = pending
    return list(pending.values())


def cached() -> list:
    return list(_CACHE["pending"].values())
