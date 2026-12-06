from __future__ import annotations

import asyncio
import copy
import time

import httpx

import assistant_budget
import usage_collector

_TTL = 60.0
_CACHE = {}

_REASONS = {
    "openai": (
        "admin_key_required",
        "OpenAI usage and cost require an organization Admin API key.",
    ),
    "anthropic": (
        "admin_key_required",
        "Anthropic usage and cost require an Admin API key.",
    ),
    "gemini": (
        "not_exposed",
        "Gemini does not expose remaining quota through its API.",
    ),
    "qwen": (
        "not_exposed",
        "A DashScope key cannot read Alibaba Cloud billing.",
    ),
    "opencode": (
        "not_exposed",
        "OpenCode/Zen has no public usage API.",
    ),
    "ollama": (
        "admin_only",
        "Ollama Cloud usage is read from the farm-managed admin key.",
    ),
}


def reset_cache() -> None:
    _CACHE.clear()


def _provider_signature(providers) -> tuple:
    return tuple(
        (
            str(p.get("id") or ""),
            str(p.get("name") or ""),
            str(p.get("base_url") or ""),
            bool(p.get("api_key")),
        )
        for p in (providers or [])
        if isinstance(p, dict)
    )


def _float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _base(base: str) -> str:
    b = str(base or "").strip().rstrip("/")
    if b.endswith("/chat/completions"):
        b = b[: -len("/chat/completions")]
    return b


def _openrouter_url(base: str) -> str:
    b = _base(base)
    if b.endswith("/api/v1") or b.endswith("/v1"):
        return b + "/key"
    if b.endswith("/api"):
        return b + "/v1/key"
    return b + "/key"


def _deepseek_url(base: str) -> str:
    b = _base(base)
    if b.endswith("/v1"):
        b = b[:-3]
    return b + "/user/balance"


def _row(pid: str, name: str, status: str, **fields) -> dict:
    out = {"id": pid, "name": name, "status": status}
    out.update(fields)
    return out


def _error(pid: str, name: str, reason: str, message: str,
           http_status: int | None = None) -> dict:
    out = _row(pid, name, "error", reason=reason, message=message)
    if http_status is not None:
        out["http_status"] = int(http_status)
    return out


def _ollama_row(cloud) -> dict:
    name = "Ollama Cloud"
    if not isinstance(cloud, dict) or not cloud.get("configured"):
        return _row("ollama", name, "not_configured",
                    message="No farm Ollama Cloud key is configured.")
    err = str(cloud.get("error") or "").strip()
    if err:
        reason = "auth_rejected" if "reject" in err.lower() else "unreachable"
        return _error("ollama", name, reason, err[:160])
    return _row(
        "ollama",
        name,
        "ok",
        admin_only=True,
        balance=cloud.get("balance") or {},
        usage_24h=cloud.get("usage_24h") or {},
    )


async def _openrouter(p: dict, client: httpx.AsyncClient) -> dict:
    pid = "openrouter"
    name = str(p.get("name") or "OpenRouter")
    key = str(p.get("api_key") or "")
    if not key:
        return _row(pid, name, "not_configured", reason="missing_key",
                    message="Add an OpenRouter API key to read usage.")
    try:
        r = await client.get(_openrouter_url(str(p.get("base_url") or "")),
                             headers={"Authorization": f"Bearer {key}"})
    except Exception:
        return _error(pid, name, "unreachable",
                      "OpenRouter could not be reached.")
    if r.status_code in (401, 403):
        return _error(pid, name, "auth_rejected",
                      "OpenRouter rejected the API key.", r.status_code)
    if r.status_code != 200:
        return _error(pid, name, "http_error",
                      f"OpenRouter returned HTTP {r.status_code}.",
                      r.status_code)
    try:
        data = (r.json() or {}).get("data") or {}
    except Exception:
        return _error(pid, name, "bad_response",
                      "OpenRouter returned an invalid response.")
    return _row(
        pid,
        name,
        "ok",
        limit_remaining=_float(data.get("limit_remaining")),
        limit=_float(data.get("limit")),
        usage=_float(data.get("usage")),
        is_free_tier=bool(data.get("is_free_tier")),
    )


async def _deepseek(p: dict, client: httpx.AsyncClient) -> dict:
    pid = "deepseek"
    name = str(p.get("name") or "DeepSeek")
    key = str(p.get("api_key") or "")
    if not key:
        return _row(pid, name, "not_configured", reason="missing_key",
                    message="Add a DeepSeek API key to read the balance.")
    try:
        r = await client.get(_deepseek_url(str(p.get("base_url") or "")),
                             headers={"Authorization": f"Bearer {key}"})
    except Exception:
        return _error(pid, name, "unreachable",
                      "DeepSeek could not be reached.")
    if r.status_code in (401, 403):
        return _error(pid, name, "auth_rejected",
                      "DeepSeek rejected the API key.", r.status_code)
    if r.status_code != 200:
        return _error(pid, name, "http_error",
                      f"DeepSeek returned HTTP {r.status_code}.",
                      r.status_code)
    try:
        data = r.json() or {}
    except Exception:
        return _error(pid, name, "bad_response",
                      "DeepSeek returned an invalid response.")
    balances = []
    for item in (data.get("balance_infos") or []):
        if not isinstance(item, dict):
            continue
        balances.append({
            "currency": str(item.get("currency") or "")[:8],
            "total": _float(item.get("total_balance")),
            "granted": _float(item.get("granted_balance")),
            "topped_up": _float(item.get("topped_up_balance")),
        })
    return _row(pid, name, "ok", is_available=bool(data.get("is_available")),
                balances=balances)


async def _provider_row(p: dict, client: httpx.AsyncClient) -> dict:
    pid = str(p.get("id") or "").strip()
    name = str(p.get("name") or pid or "Provider")
    if pid == "openrouter":
        return await _openrouter(p, client)
    if pid == "deepseek":
        return await _deepseek(p, client)
    reason, message = _REASONS.get(
        pid, ("not_exposed", "This provider does not expose remaining usage."))
    return _row(pid, name, "not_exposed", reason=reason, message=message)


async def _collect(owner: str, key_name: str, limits, providers, *,
                   include_cloud: bool, cloud_loader) -> dict:
    try:
        farm = usage_collector.quota_state(key_name, limits or {})
    except Exception:
        farm = {"identity": key_name, "limits": {}, "windows": {}}
    try:
        budget = assistant_budget.usage(owner)
    except Exception:
        budget = {}
    assistant = {
        "day": budget.get("day"),
        "used": _int(budget.get("used")) or 0,
        "limit": _int(budget.get("limit")) or 0,
        "remaining": _int(budget.get("remaining")),
        "calls": _int(budget.get("calls")) or 0,
    }
    rows = []
    if include_cloud:
        try:
            cloud = await cloud_loader()
        except Exception:
            cloud = {"configured": True, "error": "Ollama Cloud status failed."}
        rows.append(_ollama_row(cloud))
    providers = [p for p in (providers or []) if isinstance(p, dict)]
    if providers:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
            rows.extend(await asyncio.gather(
                *(_provider_row(p, client) for p in providers)))
    return {
        "key_name": key_name,
        "admin": bool(include_cloud),
        "farm": farm,
        "assistant": assistant,
        "providers": rows,
    }


async def build(owner: str, key_name: str, limits, providers, *,
                include_cloud: bool, cloud_loader, now: float | None = None,
                ttl: float = _TTL, force: bool = False) -> dict:
    now = time.time() if now is None else float(now)
    signature = (
        str(owner),
        bool(include_cloud),
        str(key_name),
        tuple(sorted(
            (str(k), str(v)) for k, v in (limits or {}).items()
            if v is not None)),
        _provider_signature(providers),
    )
    cached = _CACHE.get(signature)
    if cached and not force and now - float(cached.get("ts") or 0) < ttl:
        return copy.deepcopy(cached["data"])
    for key in [k for k, v in _CACHE.items()
                if now - float(v.get("ts") or 0) > max(ttl * 5, 300)]:
        _CACHE.pop(key, None)
    data = await _collect(
        owner, key_name, limits, providers,
        include_cloud=include_cloud, cloud_loader=cloud_loader)
    data["generated_at"] = int(now)
    data["ttl"] = int(ttl)
    _CACHE[signature] = {"ts": now, "data": copy.deepcopy(data)}
    return data
