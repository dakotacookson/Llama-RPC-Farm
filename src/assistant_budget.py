"""Per-owner daily token ledger and swarm-spawn gate."""
from __future__ import annotations

import json
import os
import time

from farm_addons import memory_brain
import owner_locks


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


def limit(owner, model=None):
    """Configured daily limit; per-model cap wins, then the owner cap.

    0 means unlimited (fall back to FARM_DAILY_TOKEN_BUDGET when no owner cap).
    """
    data = _load(owner)
    if model:
        try:
            mcap = int((data.get("model_limits") or {}).get(str(model)) or 0)
        except (TypeError, ValueError):
            mcap = 0
        if mcap:
            return mcap
    try:
        value = int(data.get("limit") or 0)
    except (TypeError, ValueError):
        value = 0
    return value or _default_limit()


@owner_locks.by_owner("budget")
def set_limit(owner, tokens, model=None):
    data = _load(owner)
    if model:
        data.setdefault("model_limits", {})[str(model)] = max(
            0, int(tokens or 0))
    else:
        data["limit"] = max(0, int(tokens or 0))
    _save(owner, data)
    return limit(owner, model)


@owner_locks.by_owner("budget")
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
    if model:
        m = bucket.setdefault("models", {}).setdefault(
            str(model), {"prompt": 0, "completion": 0, "calls": 0})
        m["prompt"] = int(m.get("prompt", 0)) + max(0, int(prompt or 0))
        m["completion"] = (int(m.get("completion", 0))
                           + max(0, int(completion or 0)))
        m["calls"] = int(m.get("calls", 0)) + 1
    data.setdefault("days", {})[day] = bucket
    data["updated"] = time.time()
    data["last_model"] = str(model or data.get("last_model") or "")
    data["last_kind"] = str(kind or "")
    for stale in sorted(data["days"])[:-14]:
        data["days"].pop(stale, None)
    _save(owner, data)
    return usage(owner, day)


def usage(owner, day=None, model=None):
    day = day or _day()
    data = _load(owner)
    bucket = (data.get("days") or {}).get(day) or {}
    used = int(bucket.get("prompt", 0)) + int(bucket.get("completion", 0))
    cap = limit(owner)
    models = {}
    for name, m in (bucket.get("models") or {}).items():
        m = m if isinstance(m, dict) else {}
        models[name] = {"prompt": int(m.get("prompt", 0)),
                        "completion": int(m.get("completion", 0)),
                        "calls": int(m.get("calls", 0)),
                        "used": int(m.get("prompt", 0))
                        + int(m.get("completion", 0))}
    out = {"day": day,
           "prompt": int(bucket.get("prompt", 0)),
           "completion": int(bucket.get("completion", 0)),
           "calls": int(bucket.get("calls", 0)),
           "used": used, "limit": cap,
           "remaining": (max(0, cap - used) if cap else None),
           "models": models,
           "model_limits": data.get("model_limits") or {}}
    if model:
        name = str(model)
        mbuck = models.get(name, {"prompt": 0, "completion": 0,
                                  "calls": 0, "used": 0})
        mcap = limit(owner, name)
        out["model"] = name
        out["model_used"] = mbuck["used"]
        out["model_limit"] = mcap
    return out


def allows(owner, need=0, model=None):
    """True when owner and (optionally) model budgets allow this call."""
    need = max(0, int(need or 0))
    u = usage(owner)
    cap = u["limit"]
    if cap > 0 and u["used"] + need > cap:
        return False
    if model:
        name = str(model)
        used = int((u.get("models") or {}).get(name, {}).get("used", 0))
        mcap = limit(owner, name)
        if mcap > 0 and used + need > mcap:
            return False
    return True
