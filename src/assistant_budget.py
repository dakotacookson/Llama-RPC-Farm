"""Per-owner daily token ledger and swarm-spawn gate."""
from __future__ import annotations

import json
import os
import time

from farm_addons import memory_brain


def _default_limit() -> int:
    try:
        return max(0, int(os.environ.get("FARM_DAILY_TOKEN_BUDGET", "0") or 0))
    except ValueError:
        return 0


def _path(owner):
    return os.path.join(memory_brain.state_dir(owner), "budget.json")


def _load(owner):
    try:
        with open(_path(owner), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(owner, data):
    path = _path(owner)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def _day(ts=None):
    return time.strftime("%Y-%m-%d", time.gmtime(ts or time.time()))


def limit(owner):
    """Configured daily limit; 0 means unlimited."""
    data = _load(owner)
    try:
        value = int(data.get("limit") or 0)
    except (TypeError, ValueError):
        value = 0
    return value or _default_limit()


def set_limit(owner, tokens):
    data = _load(owner)
    data["limit"] = max(0, int(tokens or 0))
    _save(owner, data)
    return limit(owner)


def record(owner, *, prompt=0, completion=0, model="", kind="chat"):
    """Add one call's estimated tokens. Returns the day's usage."""
    owner = str(owner or "")
    if not owner:
        return {}
    day = _day()
    data = _load(owner)
    bucket = (data.get("days") or {}).get(day) or {
        "prompt": 0, "completion": 0, "calls": 0}
    bucket["prompt"] = int(bucket.get("prompt", 0)) + max(0, int(prompt or 0))
    bucket["completion"] = (int(bucket.get("completion", 0))
                            + max(0, int(completion or 0)))
    bucket["calls"] = int(bucket.get("calls", 0)) + 1
    data.setdefault("days", {})[day] = bucket
    data["updated"] = time.time()
    data["last_model"] = str(model or data.get("last_model") or "")
    data["last_kind"] = str(kind or "")
    for stale in sorted(data["days"])[:-14]:
        data["days"].pop(stale, None)
    _save(owner, data)
    return usage(owner, day)


def usage(owner, day=None):
    day = day or _day()
    data = _load(owner)
    bucket = (data.get("days") or {}).get(day) or {}
    used = int(bucket.get("prompt", 0)) + int(bucket.get("completion", 0))
    cap = limit(owner)
    return {"day": day,
            "prompt": int(bucket.get("prompt", 0)),
            "completion": int(bucket.get("completion", 0)),
            "calls": int(bucket.get("calls", 0)),
            "used": used, "limit": cap,
            "remaining": (max(0, cap - used) if cap else None)}


def allows(owner, need=0):
    """True when the owner is under the daily budget (0/unset = unlimited)."""
    cap = limit(owner)
    if cap <= 0:
        return True
    return usage(owner)["used"] + max(0, int(need or 0)) <= cap
