"""Harness identity and history helpers (moved from routes/assistant.py).

routes.assistant re-exports every name here; import from there or from this module."""
import access
import assistant_agents
import assistant_automation as automation
import asyncio
import companion_harness
import contextvars
import fnmatch
import functools
import harness_backends
import harness_local
import httpx
import json
import os
import pydantic
import re
import secrets_vault
import settings_store
import threading
import time
from farm_addons import commands_store
from farm_addons import skills
from farm_addons.manager import manager as mcp_manager
from fastapi import Request
from fastapi.responses import Response
from settings_store import _dump_settings_yaml_preserving
from settings_store import _load_settings_yaml_preserving


def _req_key(request) -> str:
    """Resolve the caller's access key (Bearer/key or login cookie)."""
    try:
        return (access.request_token_from_scope(request.scope)
                or access.request_key(request) or "")
    except Exception:
        return ""


_store_lock = threading.RLock()


def _store_locked(fn):
    """Serialize read-modify-write store operations.

    Chat/settings/agent writes all replace the same JSON file. Without a
    process-wide lock, two concurrent requests can both read the same old
    snapshot and the later writer silently drops the earlier chat/metadata.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _store_lock:
            return fn(*args, **kwargs)
    return wrapper


def _native_shell(ctx: dict) -> str:
    """'farm' or 'companion' when the chat's selected machine has its own
    shell, else ''. Selecting such a machine is the user's choice of where
    commands run, so it gives the chat run_terminal there even when the
    Open Terminal sandbox toggle is off, and it must never start or use the
    sandbox instead."""
    t = str((ctx or {}).get("terminal_target") or "sandbox")
    if t == "farm" and ((ctx or {}).get("farm_native")
                        or (ctx or {}).get("farm_native_admin")):
        return "farm"
    if t == "companion" and (ctx or {}).get("desktop_agent_connected"):
        return "companion"
    return ""


def _skill_run_note(slug: str, files: list, shell: str) -> str:
    """Tell the model where a skill's scripts live and where they can run.
    The store is on the farm host, so only the farm-native shell can run
    them in place; any other backend does not have these files."""
    if not any(str(f).startswith("scripts/") for f in files or []):
        return ""
    base = os.path.join(skills.store_dir(), slug)
    if shell == "farm":
        return ("\n\nRun this skill's scripts on the farm host with "
                f"run_terminal from the skill folder: cwd={base} (paths in "
                "the instructions such as scripts/x.sh are relative to it).")
    where = {"companion": "the companion machine",
             "sandbox": "the Open Terminal sandbox"}.get(shell, "")
    if where:
        return ("\n\nThis skill's scripts live on the farm host at " + base +
                f"; {where} does not have them. To run them, call "
                "machine_select with machine='farm' (admin only) and use "
                "run_terminal there, or ask the user. Do not recreate the "
                f"scripts on {where}.")
    return ("\n\nThis skill's scripts live on the farm host at " + base +
            ". This chat has no shell; ask the user to select the farm "
            "machine to run them.")


def _resolve_machine_override(owner: str, explicit: str):
    """Resolve an optional per-call machine/backend override.

    Returns ``(target, harness_id, label, error)``. ``target`` is ``None``
    when no override was supplied. An error string is ready to return.
    """
    explicit = str(explicit or "").strip()
    if not explicit:
        return None, "", "", ""
    low = explicit.lower()
    if low in ("sandbox", "open-terminal", "open_terminal", "open terminal"):
        return "sandbox", "", "", ""
    if low in ("farm", "farm-host", "farm_host", "farm-native",
               "farm_native", "farm host", "native"):
        return "farm", "", "", ""
    try:
        hs = companion_harness.harnesses(owner, include_offline=True)
    except Exception:
        hs = []
    match = next((h for h in hs if h.get("id") == explicit
                  or str(h.get("name") or "").lower() == low), None)
    if match is None:
        return "", "", "", f"[error] unknown machine: {explicit}"
    if not match.get("connected"):
        return "", "", "", (f"[error] machine is offline: "
                            f"{match.get('name') or explicit}. No command was run.")
    hid = str(match.get("id") or "")
    return "companion", hid, "companion:" + str(match.get("name") or hid), ""


_ASSISTANT_CONFIG_CACHE: dict = {}


_SETTINGS_KEYS = {
    "chat_model", "vision_model", "audio_model", "embedding_model",
    "tts_model", "decision_model", "collection", "system_prompt",
    "assistant_name",
    "temperature", "max_tokens", "skills", "mcp_servers", "plugin_tools",
    "prompts", "terminal", "terminal_target", "desktop_harness",
    "context_compact_percent", "context_compaction", "agent_profile",
    "bypass_permissions", "board_unified_model", "agent_models",
    "planner_model", "harness_backend", "harness_model",
    "memory_graph", "memory_rerank", "memory_vectors", "memory_route_model", "extract_model", "auto_dream_enabled", "dream_model", "dream_interval_hours", "code_mode",
    "continue_mode", "continue_order", "parallel_tools", "prompt_cache", "strict_tools", "auto_reindex",
    "thinking_level", "thinking_by_model", "composer_model",
}


_BOOL_SETTINGS = {
    "terminal", "bypass_permissions", "board_unified_model",
    "memory_graph", "memory_rerank", "memory_vectors", "auto_dream_enabled", "code_mode",
    "continue_mode", "strict_tools", "auto_reindex",
}


# Direct Ollama Cloud inference for the Assistant only. The provider key lives
# in the farm secrets vault; cloud models are granted per user exactly like
# farm models. Other farm features keep using llama-swap.
OLLAMA_CLOUD_BASE = os.environ.get(
    "OLLAMA_CLOUD_BASE", "https://ollama.com").rstrip("/")


PROVIDER_BRIDGE_BASE = os.environ.get(
    "FARM_PROVIDER_BRIDGE_URL",
    "http://127.0.0.1:" + os.environ.get("FARM_PROVIDER_BRIDGE_PORT", "8197"),
).rstrip("/")


OLLAMA_CLOUD_CONTEXT = 32768


# Ollama Cloud's /api/tags does not carry capability metadata, so classify
# vision-capable cloud families by name. Unknown models stay chat-only.
_OLLAMA_VISION_HINTS = (
    "vl", "vision", "llava", "moondream", "pixtral", "internvl",
    "minicpm-v", "gemma3", "granite3.2-vision", "llama3.2-vision",
    "qwen2.5-vl", "qwen3-vl",
)


def _ollama_vision_model(name: str) -> bool:
    n = str(name or "").lower()
    return any(h in n for h in _OLLAMA_VISION_HINTS)


def _save_cloud_models(models, owner: str = "") -> None:
    names, caps = [], {}
    for m in (models or []):
        if isinstance(m, dict):
            name = str(m.get("name") or m.get("model") or "").strip()[:160]
            if not name:
                continue
            c = [str(x)[:32] for x in (m.get("capabilities") or [])][:24]
        else:
            name = str(m).strip()[:160]
            c = []
        if not name:
            continue
        if name not in names:
            names.append(name)
        if c:
            caps[name] = c
    try:
        with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
            d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
            if not isinstance(d, dict):
                d = {}
            if owner:
                users = d.get("ollama_user_models")
                if not isinstance(users, dict):
                    users = {}
                users[owner] = {"models": names[:200], "caps": caps}
                d["ollama_user_models"] = users
            else:
                d["ollama_models"] = names[:200]
                d["ollama_model_caps"] = caps
            _dump_settings_yaml_preserving(d, settings_store.SETTINGS_FILE)
    except Exception:
        pass


def _save_cloud_concurrency(n) -> None:
    try:
        with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
            d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
            if not isinstance(d, dict):
                d = {}
            d["ollama_concurrency"] = max(1, min(64, int(n or 3)))
            _dump_settings_yaml_preserving(d, settings_store.SETTINGS_FILE)
    except Exception:
        pass


def _save_cloud_contexts(vals: dict) -> None:
    try:
        with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
            d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
            if not isinstance(d, dict):
                d = {}
            clean = {}
            for k, v in (vals or {}).items():
                try:
                    n = int(v)
                except Exception:
                    continue
                if n > 0:
                    clean[str(k)[:160]] = n
            d["ollama_model_contexts"] = clean
            _dump_settings_yaml_preserving(d, settings_store.SETTINGS_FILE)
    except Exception:
        pass


def _context_from_show(data: dict) -> int:
    info = data.get("model_info") if isinstance(data, dict) else {}
    if isinstance(info, dict):
        for k, v in info.items():
            if "context_length" in str(k).lower():
                try:
                    n = int(v)
                    if n > 0:
                        return n
                except Exception:
                    pass
    params = str((data or {}).get("parameters") or "")
    for line in params.splitlines():
        if line.strip().startswith("num_ctx"):
            try:
                return int(line.split()[-1])
            except Exception:
                pass
    return 0


async def _refresh_cloud_contexts(names: list[str], owner: str = "") -> dict:
    key = secrets_vault.get_ollama_api_key(owner)
    if not key or not names:
        return {}
    headers = {"Authorization": f"Bearer {key}"}
    existing = assistant_agents.cloud_contexts()
    names = [n for n in names if n not in existing]
    out = dict(existing)
    if not names:
        return out

    async def one(client, name):
        try:
            r = await client.post(OLLAMA_CLOUD_BASE + "/api/show",
                                  json={"model": name}, headers=headers)
            if r.status_code == 200:
                n = _context_from_show(r.json())
                if n > 0:
                    out[name] = n
        except Exception:
            pass

    try:
        timeout = httpx.Timeout(12.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            await asyncio.gather(*(one(client, n) for n in names[:40]))
    except Exception:
        pass
    if out:
        _save_cloud_contexts(out)
    return out


def _cloud_model_caps(name: str, owner: str = "") -> list:
    try:
        d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
        if owner:
            ent = (d.get("ollama_user_models") or {}).get(owner) or {}
            caps = ent.get("caps") or {}
        else:
            caps = d.get("ollama_model_caps") if isinstance(d, dict) else {}
        v = caps.get(name) if isinstance(caps, dict) else None
        return [str(x) for x in v] if isinstance(v, list) else []
    except Exception:
        return []


def _cloud_supports(name: str, capability: str, owner: str = "") -> bool:
    caps = _cloud_model_caps(name, owner)
    if caps:
        return capability in caps
    # Older caches stored names only; fall back to the name heuristic.
    if capability == "vision":
        return _ollama_vision_model(name)
    return False


def _cloud_model_allowed(mid: str, owner: str = "") -> bool:
    return bool(secrets_vault.ollama_api_key_set(owner))


_DEFAULT_PERMISSIONS = [
    {"action": "*", "resource": "*", "effect": "allow"},
    {"action": "edit", "resource": "*", "effect": "ask"},
    {"action": "shell", "resource": "*", "effect": "ask"},
    {"action": "plugin", "resource": "*", "effect": "ask"},
    {"action": "skill", "resource": "*", "effect": "allow"},
    {"action": "skill_write", "resource": "*", "effect": "ask"},
    {"action": "agent_write", "resource": "*", "effect": "ask"},
    {"action": "mcp_resource", "resource": "*", "effect": "allow"},
    {"action": "mcp_prompt", "resource": "*", "effect": "allow"},
]


def _permission_action_resource(name: str, args: dict, spec: dict):
    kind = spec.get("kind")
    args = args if isinstance(args, dict) else {}
    if kind == "fs":
        op = str(spec.get("op") or name)
        path = str(args.get("path") or "").strip()
        if op in ("write", "edit"):
            return "edit", path or "*"
        if op == "patch":
            return "edit", "*"
        if op in ("worktree_create", "worktree_remove"):
            return "edit", str(args.get("path") or "*")
        if op in ("vcs_status", "vcs_diff", "vcs_branch_list",
                  "worktree_list", "project_context", "snapshot_list"):
            return "read", "*"
        pattern = str(args.get("pattern") or "").strip()
        return "read", path or pattern or "*"
    if kind == "plugin":
        return "plugin", (str(spec.get("plugin") or "") + ":" +
                          str(spec.get("tool") or ""))
    if kind == "skill":
        return "skill", str(args.get("slug") or "")
    if kind == "skill_write":
        return "skill_write", str(args.get("slug") or args.get("name") or args.get("path") or "*")
    if kind == "agent_write":
        return "agent_write", str(args.get("slug") or args.get("name") or args.get("path") or "*")
    if kind == "prompt_write":
        return "prompt_write", str(args.get("path") or "*")
    if kind == "mcp_resource":
        return "mcp_resource", str(args.get("uri") or "*")
    if kind == "mcp_info":
        return "mcp_resource", "*"
    if kind == "mcp_prompt":
        return "mcp_prompt", str(args.get("name") or "*")
    if kind == "terminal":
        return "shell", str(args.get("command") or "").strip()
    return "", ""


def _permission_effect(action: str, resource: str, rules: list) -> str:
    effect = "ask"
    for r in list(_DEFAULT_PERMISSIONS) + list(rules or []):
        ra = str((r or {}).get("action") or "")
        rr = str((r or {}).get("resource") or "*")
        if ra != "*" and ra != action:
            continue
        if fnmatch.fnmatchcase(resource, rr):
            effect = str((r or {}).get("effect") or "ask")
    return effect if effect in ("allow", "ask", "deny") else "ask"


def _permission_saved_pattern(action: str, resource: str) -> str:
    if action == "shell":
        parts = resource.split()
        return (parts[0] + " *") if len(parts) > 1 else (resource or "*")
    return resource or "*"


_STYLE_MAX_TOKENS = {
    "roleplay": 512,
    "writing": 1024,
    "review": 1024,
}


def _style_max_tokens(style: str) -> int:
    return int(_STYLE_MAX_TOKENS.get(str(style or "").strip().lower(), 0))


_BUILTIN_AGENTS = []


_BUILTIN_COMMANDS = [
    {"name": "explain", "description": "Explain the selected code or path.",
     "template": "Explain this clearly with short examples: $ARGUMENTS"},
]


def _commands(owner: str, key: str = "") -> list:
    custom = {str(c.get("name")): c for c in commands_store.list_commands()
              if c.get("name")}
    out = []
    for base in _BUILTIN_COMMANDS:
        out.append(dict(base, **custom.pop(base["name"], {})))
    out.extend(custom.values())
    return out


def _expand_command(text: str, owner: str, key: str, extra=None) -> tuple:
    """Return (expanded_text, command_or_none)."""
    import shlex
    raw = str(text or "")
    if not raw.startswith("/"):
        return raw, None
    try:
        parts = shlex.split(raw[1:])
    except ValueError:
        return raw, None
    if not parts:
        return raw, None
    name, args = parts[0], parts[1:]
    cmd = next((c for c in (list(_commands(owner, key)) + list(extra or []))
                if c.get("name") == name), None)
    if not cmd:
        return raw, None
    tpl = str(cmd.get("template") or "")
    raw_tpl = tpl
    tpl = tpl.replace("$ARGUMENTS", " ".join(args))
    for i in range(1, 10):
        tpl = tpl.replace("$" + str(i), args[i - 1] if i <= len(args) else "")
    if "$ARGUMENTS" not in raw_tpl and not any(
            "$" + str(i) in raw_tpl for i in range(1, 10)) and args:
        tpl = tpl.rstrip() + "\n\n" + " ".join(args)
    cmd = dict(cmd)
    cmd["_args"] = args
    return tpl, cmd


def _mcp_prompt_commands(ctx: dict, selected=None) -> list:
    out = []
    sel = set(selected) if selected is not None else None
    for row in (ctx.get("mcp") or []):
        ns = str(row.get("namespace") or "")
        if not ns or (sel is not None and ns not in sel):
            continue
        for pr in (row.get("prompts") or []):
            name = str(pr.get("name") or "")
            if not name:
                continue
            out.append({
                "name": ns + ":" + name,
                "description": str(pr.get("description") or
                                   ("MCP prompt " + name))[:300],
                "template": "$ARGUMENTS",
                "mcp": {"namespace": ns, "name": name,
                        "arguments": pr.get("arguments") or []},
            })
    return out


def _prompt_commands(ctx: dict, selected=None) -> list:
    """Installed prompt templates as slash commands."""
    try:
        from farm_addons import prompts as prompt_store
    except Exception:
        return []
    picked = ctx.get("prompts") or []
    sel = set(selected) if selected is not None else None
    out = []
    for p in picked:
        slug = str(p.get("slug") or "")
        if not slug or (sel is not None and slug not in sel):
            continue
        full = prompt_store.get_prompt(slug)
        if not full:
            continue
        out.append({"name": slug,
                    "description": str(p.get("description") or p.get("name") or slug),
                    "template": full.get("body") or "",
                    "model": str(p.get("model") or ""),
                    "agent": str(p.get("agent") or ""),
                    "prompt_slug": slug})
    return out


async def _render_mcp_prompt(cmd: dict, args: list) -> str:
    spec = cmd.get("mcp") or {}
    conn = mcp_manager.get_by_namespace(str(spec.get("namespace") or ""))
    if conn is None or getattr(conn, "status", "") != "connected":
        return "[error] MCP server is not connected"
    names = [str(x) for x in (spec.get("arguments") or [])]
    data = {}
    for i, val in enumerate(args):
        if i < len(names) and names[i]:
            data[names[i]] = val
    try:
        res = await mcp_manager.get_prompt(
            conn.id, str(spec.get("name") or ""), data)
    except Exception as e:  # noqa: BLE001
        return "[error] MCP prompt failed: " + str(e)
    msgs = getattr(res, "messages", None) or []
    parts = []
    for m in msgs:
        role = getattr(m, "role", "user")
        content = getattr(m, "content", m)
        text = getattr(content, "text", None)
        if text is None and isinstance(content, list):
            text = " ".join(getattr(x, "text", str(x)) for x in content)
        parts.append(f"[{role}] {text if text is not None else content}")
    return "\n\n".join(parts)[:20000] or "[empty MCP prompt]"


_FARM_ADDR_CACHE = {"at": 0.0, "ips": frozenset()}


def _farm_addresses() -> frozenset:
    """every address of this host and of the farm's machines (cached a minute)"""
    import socket
    import time as _t
    if _t.time() - _FARM_ADDR_CACHE["at"] < 60:
        return _FARM_ADDR_CACHE["ips"]
    out = set()
    try:
        import config_loader as _cfg
        for m in _cfg.machines.all():
            for k in ("ip", "rdma_ip"):
                v = str((m or {}).get(k) or "").strip()
                if v:
                    try:
                        out.update(i[4][0].split("%")[0] for i in socket.getaddrinfo(v, None))
                    except OSError:
                        out.add(v)
    except Exception:
        pass
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            out.update(a.address.split("%")[0] for a in addrs
                       if a.family in (socket.AF_INET, socket.AF_INET6))
    except Exception:
        try:
            out.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None))
        except OSError:
            pass
    _FARM_ADDR_CACHE.update(at=_t.time(), ips=frozenset(out))
    return _FARM_ADDR_CACHE["ips"]


def _is_bridge(base_url) -> bool:
    """the farm's own Anthropic bridge (it holds no models of its own; it forwards to Anthropic)"""
    return str(base_url or "").strip().rstrip("/") == PROVIDER_BRIDGE_BASE.rstrip("/")


def _provider_target_refused(base_url: str, key: str) -> str:
    """Why a NON-ADMIN's own provider may not use this URL, or "". The farm sends those requests itself,
    so a URL at this host (llama-swap, the gateway's keyless console path) or at a farm machine's
    llama-server would reach every model and skip the key's model grants and quotas. Checked at save,
    at discovery and again at every use (the name may resolve elsewhere later). Admins are not limited."""
    import ipaddress
    import socket
    import urllib.parse
    if not key:
        return ""            # the console on this host
    rec = access.key_record(key)
    if rec and rec.get("admin"):
        return ""
    try:
        host = urllib.parse.urlsplit(str(base_url or "")).hostname or ""
    except ValueError:
        return "the provider URL is not valid"
    if not host:
        return "the provider URL has no host"
    try:
        ips = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in socket.getaddrinfo(host, None)}
    except (OSError, ValueError):
        return ""            # does not resolve: the request fails on its own
    farm = _farm_addresses()
    for ip in ips:
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast \
                or str(ip) in farm:
            return ("a provider may not point at this farm or one of its machines: "
                    "use the farm's models directly (ask an admin for access)")
    return ""


_CM_DISABLE = contextvars.ContextVar("farm_continue_disabled", default=False)


_CM_READ_TIMEOUT = contextvars.ContextVar("farm_continue_read_timeout", default=0.0)


def _is_quota_error(status: int, detail="") -> bool:
    """True when a provider says this key is out of quota / rate-limited.

    Continue mode switches to the next target only for these; ordinary 5xx
    and transport errors stay on the current model's retry path.
    """
    try:
        if int(status) in (402, 429):
            return True
    except Exception:
        pass
    d = str(detail or "").lower()
    return any(k in d for k in (
        "insufficient_quota", "quota", "rate limit", "rate_limit",
        "ratelimit", "too many requests", "usage limit", "usage_limit",
        "usage exceeded", "exceeded your current quota", "credits",
        "billing", "out of tokens", "no more tokens"))


def _convo_transcript(convo) -> str:
    rows = []
    for m in (convo or []):
        if isinstance(m, dict):
            role = str(m.get("role") or "")
            content = m.get("content")
            tcs = m.get("tool_calls") or []
        else:
            role = str(getattr(m, "role", "") or "")
            content = getattr(m, "content", "")
            tcs = getattr(m, "tool_calls", None) or []
        if not role:
            continue
        if role == "tool":
            rows.append("[tool result] " + str(content or ""))
        elif role == "assistant":
            rows.append("Assistant: " + str(content or ""))
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                fn = (tc.get("function") or {})
                rows.append("Tool call " + str(fn.get("name") or "") + " " +
                            str(fn.get("arguments") or ""))
        elif role == "user":
            rows.append("User: " + str(content or ""))
        elif role == "system":
            rows.append("System: " + str(content or ""))
    return "\n\n".join(rows)[-60000:]


def _continue_on(settings: dict) -> bool:
    return (_setting_bool((settings or {}).get("continue_mode"))
            and not _CM_DISABLE.get())


def _openai_chat_url(base: str) -> str:
    """OpenAI-compatible chat endpoint for a provider/proxy base URL.

    Accepts both root bases (https://openrouter.ai/api) and bases that already
    include /v1, /openai, /v1beta/openai, or the full /chat/completions path.
    """
    b = str(base or "").strip().rstrip("/")
    if not b:
        return ""
    if b.endswith("/chat/completions"):
        return b
    if b.endswith(("/v1", "/openai", "/v1beta/openai", "/api/v1")):
        return b + "/chat/completions"
    return b + "/v1/chat/completions"


def _openai_models_urls(base: str) -> list[str]:
    b = str(base or "").strip().rstrip("/")
    if not b:
        return []
    if b.endswith("/chat/completions"):
        b = b[:-len("/chat/completions")]
    if b.endswith(("/v1", "/openai", "/v1beta/openai", "/api/v1")):
        return [b + "/models"]
    return [b + "/v1/models", b + "/models"]


_PROVIDER_CATALOG = [
    {"id": "ollama", "name": "Ollama Cloud",
     "base_url": "https://ollama.com", "auth": "admin", "models": [],
     "docs": "https://ollama.com/settings/keys",
     "note": "Farm-managed cloud. Configure the key below as an admin."},
    {"id": "anthropic", "name": "Anthropic Claude",
     "base_url": PROVIDER_BRIDGE_BASE, "auth": "bearer",
     "kind": "anthropic", "internal": True,
     "models": ["claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-5"],
     "docs": "https://docs.anthropic.com/en/api/messages",
     "note": "Enter your Anthropic key. The farm handles Claude's native API."},
    {"id": "openrouter", "name": "OpenRouter",
     "base_url": "https://openrouter.ai/api/v1", "auth": "bearer",
     "models": ["anthropic/claude-sonnet-4", "openai/gpt-4o", "google/gemini-2.5-pro"],
     "docs": "https://openrouter.ai/docs", "note": "OpenAI-compatible. One key, many models."},
    {"id": "openai", "name": "OpenAI",
     "base_url": "https://api.openai.com/v1", "auth": "bearer",
     "models": ["gpt-4o", "gpt-4o-mini"], "docs": "https://platform.openai.com/docs"},
    {"id": "deepseek", "name": "DeepSeek",
     "base_url": "https://api.deepseek.com", "auth": "bearer",
     "models": ["deepseek-chat", "deepseek-reasoner"],
     "docs": "https://api-docs.deepseek.com"},
    {"id": "qwen", "name": "Qwen / DashScope",
     "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "auth": "bearer",
     "models": ["qwen-plus", "qwen-max"],
     "docs": "https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope"},
    {"id": "gemini", "name": "Google Gemini",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "auth": "bearer",
     "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
     "docs": "https://ai.google.dev/gemini-api/docs/openai"},
    {"id": "opencode", "name": "OpenCode Cloud",
     "base_url": "https://opencode.ai/inference/v1", "auth": "bearer",
     "models": ["kimi-k2.5"], "docs": "https://opencode.ai/docs"},
]


def _provider_model_details(p: dict) -> tuple[list[str], dict]:
    """Return model IDs plus per-model context sizes with legacy support."""
    models, contexts = [], {}
    raw_contexts = p.get("model_contexts") if isinstance(p.get("model_contexts"), dict) else {}
    detail_contexts = {}
    for d in (p.get("model_details") or []):
        if isinstance(d, dict):
            did = str(d.get("id") or d.get("model") or "").strip()
            if did:
                detail_contexts[did] = d.get("context") or d.get("context_length")
    for item in (p.get("models") or []):
        if isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or "").strip()
            ctx = item.get("context") or item.get("context_length")
        else:
            mid = str(item).strip()
            ctx = detail_contexts.get(mid) or raw_contexts.get(mid)
        if not mid:
            continue
        if mid not in models:
            models.append(mid)
        try:
            if ctx:
                contexts[mid] = max(1024, min(1048576, int(ctx)))
        except (TypeError, ValueError):
            pass
    return models, contexts


def _merge_provider_models(ctx: dict, providers) -> None:
    """Provider models join the pickers by role: embedding models go only to
    the embedding list, vision models to vision (and chat), the rest to chat."""
    chat = ctx.setdefault("chat", [])
    for p in (providers or []):
        pid = str(p.get("id") or "")
        models, _ = _provider_model_details(p)
        emb = set(p.get("embedding_models") or [])
        vis = set(p.get("vision_models") or [])
        for m in models:
            mid = "prov:" + pid + ":" + str(m)
            if m in emb:
                lst = ctx.setdefault("embedding", [])
                if mid not in lst:
                    lst.append(mid)
                continue
            if m in vis:
                lst = ctx.setdefault("vision", [])
                if mid not in lst:
                    lst.append(mid)
            if mid not in chat:
                chat.append(mid)


_PLUGIN_TOOLS_CACHE: dict = {}


def _filter_plugin_catalog(data: dict, allow) -> dict:
    if allow is None:
        return data
    allowed = set(str(x) for x in (allow or []))
    def pid(x): return str((x or {}).get("id") or "")
    out = dict(data or {})
    out["tools"] = [x for x in (data.get("tools") or []) if pid(x) in allowed]
    out["commands"] = [x for x in (data.get("commands") or [])
                       if str(x.get("plugin") or "") in allowed]
    out["agents"] = [x for x in (data.get("agents") or [])
                     if str(x.get("plugin") or "") in allowed]
    out["plugins"] = [x for x in (data.get("plugins") or []) if pid(x) in allowed]
    out["providers"] = [
        x for x in (data.get("providers") or [])
        if any(str(x.get("id") or "").startswith("plugin-" + a + "-")
               for a in allowed)]
    return out


_SESSION_EVENT_TASKS: set = set()


def _desktop_session_event(owner: str, event: str, data: dict) -> None:
    """Fire-and-forget chat lifecycle event to desktop plugins."""
    if not owner or not companion_harness.workspace(owner):
        return

    async def _run():
        await companion_harness.enqueue_job(
            owner, {"kind": "fs", "op": "plugin_transform",
                    "args": {"stage": "session",
                             "payload": {"event": event, **data}}}, 15)

    try:
        task = asyncio.create_task(_run())
        _SESSION_EVENT_TASKS.add(task)
        task.add_done_callback(_SESSION_EVENT_TASKS.discard)
    except RuntimeError:
        pass


def _latest_user_text(messages) -> str:
    for m in reversed(messages or []):
        if str(m.get("role") or "") == "user":
            t = str(m.get("content") or "").strip()
            if t:
                return t
    return ""


def _ensure_latest_user(messages, text: str):
    if not text:
        return messages
    tail = messages[-4:] if isinstance(messages, list) else []
    if any(str(m.get("role") or "") == "user" and
           str(m.get("content") or "").strip() == text for m in tail):
        return messages
    return list(messages or []) + [{"role": "user", "content": text}]


async def _expand_command_shells(text: str, owner: str, request) -> str:
    """Run shell blocks for commands on the desktop harness only."""
    import re
    raw = str(text or "")
    blocks = list(re.finditer(r"!`([^`]+)`", raw))
    if not blocks:
        return raw
    if not companion_harness.connected(owner):
        return re.sub(r"!`([^`]+)`",
                      "[command block skipped: desktop harness required]", raw)
    ws = companion_harness.workspace(owner)
    if not ws:
        return re.sub(r"!`([^`]+)`",
                      "[command block skipped: workspace not set]", raw)
    out = raw
    for m in blocks:
        res = await companion_harness.enqueue_job(
            owner, {"kind": "terminal", "command": m.group(1), "cwd": ws}, 90)
        text_out = str(res.get("output") or "") if res.get("ok") else (
            "[command failed: " + str(res.get("error") or "unknown") + "]")
        out = out.replace(m.group(0), text_out, 1)
    return out


_ASSISTANT_KDF_SALT = b"llama-rpc-farm/assistant/store/v1"


def _is_companion(request: Request) -> bool:
    """True when the request comes from the desktop companion app.

    The companion sets a `farm_companion=1` cookie for the farm origin only
    while its native terminal harness is enabled."""
    try:
        if (request.cookies.get("farm_companion") or "").strip() == "1":
            return True
        return (request.headers.get("x-farm-companion") or "").strip() == "1"
    except Exception:
        return False


_PROJECT_CTX_CACHE: dict = {}


async def _desktop_project_context(owner: str) -> list:
    """Read AGENTS.md files from the companion workspace (cached briefly)."""
    ws = companion_harness.workspace(owner)
    if not ws:
        return []
    now = time.time()
    cached = _PROJECT_CTX_CACHE.get(owner)
    if cached and cached.get("workspace") == ws and now - cached.get("ts", 0) < 10:
        return cached.get("files") or []
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": "project_context", "args": {}}, 30)
    files = []
    if res.get("ok") and isinstance(res.get("data"), dict):
        for f in (res["data"].get("files") or []):
            if isinstance(f, dict) and f.get("path") and f.get("text"):
                files.append({"path": str(f["path"]),
                              "text": str(f["text"])[:60000]})
    _PROJECT_CTX_CACHE[owner] = {"ts": now, "workspace": ws, "files": files}
    return files


def _derive_title(messages, fallback: str = "New chat") -> str:
    for m in (messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if text:
            return text[:60]
    return fallback


def _setting_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "on", "yes")


def _find_chat(data: dict, chat_id: str):
    for c in (data.get("conversations") or []):
        if c.get("id") == chat_id:
            return c
    return None


def _remember_deleted(data: dict, ids: list) -> None:
    now = time.time()
    tombstones = data.get("deleted_chats")
    if not isinstance(tombstones, dict):
        tombstones = {}
    for cid in ids:
        tombstones[str(cid)] = now
    cutoff = now - 30 * 86400
    data["deleted_chats"] = {k: v for k, v in tombstones.items()
                             if float(v or 0) >= cutoff}


def _clean_harness_id(value) -> str:
    v = str(value or "").strip()
    return "" if v.lower() in ("none", "default", "farm", "sandbox") else v[:120]


def _clean_workspace(value) -> str:
    v = str(value or "").strip()
    return "" if v.lower() in ("none", "null", "default", "farm", "sandbox") else v[:2000]


def _clip_for_wire(s, cap: int) -> str:
    s = str(s or "")
    if len(s) <= cap:
        return s
    return s[:cap] + f"\n…[{len(s) - cap} chars truncated]…"


def _trim_transcript_for_wire(messages, budget: int = 1_500_000) -> list:
    """Shrink a transcript for the wire so huge chats open quickly.

    Tool args/outputs and reasoning are clipped to modest caps; if the result
    still exceeds ``budget`` bytes, the oldest messages keep their text but
    drop their (large) tool-trace/reasoning. Message text is never dropped.
    The model's own context is unaffected (segments are not sent to it).
    """
    out = []
    src = [m for m in (messages or []) if isinstance(m, dict)]
    n = len(src)
    for idx, m in enumerate(src):
        m = dict(m)
        # Older messages keep their text but drop the (large) tool trace and
        # reasoning; only the recent detail is needed for a fast open.
        if idx < n - 30:
            if m.get("segments") or m.get("reasoning"):
                m.pop("segments", None)
                m.pop("reasoning", None)
                m["transcript_truncated"] = True
            out.append(m)
            continue
        segs = m.get("segments")
        if isinstance(segs, list):
            ns = []
            for s in segs:
                if not isinstance(s, dict):
                    continue
                s = dict(s)
                t = s.get("type")
                if t == "tool":
                    s["args"] = _clip_for_wire(s.get("args"), 1500)
                    s["output"] = _clip_for_wire(s.get("output"), 4000)
                elif t == "reasoning":
                    s["text"] = _clip_for_wire(s.get("text"), 16000)
                ns.append(s)
            m["segments"] = ns
        if m.get("reasoning"):
            m["reasoning"] = _clip_for_wire(m.get("reasoning"), 16000)
        out.append(m)
    sizes = [len(json.dumps(m, ensure_ascii=False)) for m in out]
    total = sum(sizes)
    i = 0
    while total > budget and i < len(out):
        if out[i].get("segments") or out[i].get("reasoning"):
            out[i].pop("segments", None)
            out[i].pop("reasoning", None)
            out[i]["transcript_truncated"] = True
            new = len(json.dumps(out[i], ensure_ascii=False))
            total -= sizes[i] - new
            sizes[i] = new
        i += 1
    return out


def _json_maybe_gzip(obj, request: Request) -> Response:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    ae = (request.headers.get("accept-encoding") or "").lower()
    if len(body) >= 1024 and "gzip" in ae:
        import gzip
        return Response(content=gzip.compress(body), media_type="application/json",
                        headers={"Content-Encoding": "gzip",
                                 "Vary": "Accept-Encoding"})
    return Response(content=body, media_type="application/json")


def _chat_list_item(c: dict, active: str = "") -> dict:
    return {"id": c["id"], "title": c.get("title") or "New chat",
            "message_count": len(c.get("messages") or []),
            "updated": c.get("updated"),
            "workspace": _clean_workspace(c.get("workspace")),
            "harness_id": _clean_harness_id(c.get("harness_id")),
            "archived": bool(c.get("archived")),
            "active": c["id"] == active}


class ChatCreateIn(pydantic.BaseModel):
    title: str = ""


class ChatsDeleteIn(pydantic.BaseModel):
    ids: list[str] = []


class RevertIn(pydantic.BaseModel):
    index: int = 0


class ForkIn(pydantic.BaseModel):
    index: int | None = None


class ImportChatIn(pydantic.BaseModel):
    version: int = 1
    title: str = "Imported chat"
    messages: list = []
    pinned_docs: list = []


class ArchiveIn(pydantic.BaseModel):
    archived: bool = True


class ChatSaveIn(pydantic.BaseModel):
    messages: list = []
    title: str | None = None
    pinned_docs: list[str] | None = None
    workspace: str | None = None
    harness_id: str | None = None
    agent_profile: str | None = None


class WorkspaceIn(pydantic.BaseModel):
    workspace: str = ""
    harness_id: str | None = None


class ChatModelIn(pydantic.BaseModel):
    # "" = use the default chat model from settings.
    model: str = ""


class TerminalTargetIn(pydantic.BaseModel):
    target: str = "sandbox"


class AutomationIn(pydantic.BaseModel):
    name: str = ""
    cron: str = ""
    kind: str = "task"
    trigger_type: str = "cron"
    trigger_event: str = ""
    target: str = "sandbox"
    command: str = ""
    prompt: str = ""
    model: str = ""
    harness_id: str = ""
    workspace: str = ""
    offline_policy: str = "skip"
    timeout: int = 60
    max_rounds: int = 0
    max_tokens: int = 0
    enabled: bool = True
    deliver: str = "inbox"
    chat_id: str = ""
    ask_options: list = []


def _automation_public(j: dict) -> dict:
    out = {k: v for k, v in j.items() if k not in ("key_enc",)}
    try:
        out["running"] = automation.is_running(j.get("id"))
    except Exception:
        out["running"] = False
    return out


class HistoryIn(pydantic.BaseModel):
    messages: list = []


class SettingsIn(pydantic.BaseModel):
    settings: dict = {}
    client_id: str = ""


class ProfileIn(pydantic.BaseModel):
    profile: dict = {}


async def _harness_backend_status(owner: str, key: str, settings: dict) -> dict:
    """Resolved backend catalog + per-host availability for one user."""
    try:
        global_settings = _load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE)
    except Exception:
        global_settings = {}
    cfg = harness_backends.load_config(global_settings)
    rec = access.key_record(key) if key else None
    harnesses = companion_harness.harnesses(owner, include_offline=True)
    try:
        harnesses = list(harnesses) + [harness_local.farm_harness()]
    except Exception:
        pass
    grants = harness_backends.granted(rec, cfg)
    default = (str(settings.get("harness_backend") or "")
               or harness_backends.default_definition(rec, cfg))
    defs, availability = [], {}
    for did, d in harness_backends.enabled_definitions(cfg).items():
        if did != "farm" and grants is not None and did not in grants:
            continue
        res = harness_backends.resolve(did, harnesses, rec=rec, settings=cfg)
        availability[did] = {"ok": bool(res.get("ok")),
                             "code": str(res.get("code") or ""),
                             "instance": res.get("instance")}
        entry = {
            "id": did,
            "label": str(d.get("label") or did),
            "driver": str(d.get("driver") or "native"),
            "experimental": bool(d.get("experimental")),
            "install_hint": str(d.get("install_hint") or ""),
            "login_hint": str(d.get("login_hint") or ""),
            "capabilities": d.get("capabilities") or {},
            "permission_modes": harness_backends.permission_modes(cfg, did),
            "available": bool(res.get("ok")),
            "code": str(res.get("code") or ""),
        }
        inst = res.get("instance") or {}
        # The model catalog is a property of the definition, not of whichever
        # host resolve picked. Probe the farm host whenever it advertises the
        # backend so a companion being first in the list never hides models.
        try:
            farm_has = any(
                i.get("definition") == did
                and i.get("harness_id") == harness_local.LOCAL_ID
                for i in harness_backends.instances(harnesses))
        except Exception:
            farm_has = False
        if did != "farm" and farm_has:
            try:
                model_info = await harness_local.probe_models(did)
                entry["models"] = model_info.get("models") or []
                entry["current_model"] = model_info.get("current") or ""
            except Exception:
                entry["models"] = []
                entry["current_model"] = ""
        defs.append(entry)
    return {"default": default,
            "granted": sorted(grants) if grants is not None else None,
            "definitions": defs,
            "instances": harness_backends.instances(harnesses),
            "availability": availability}


class HarnessBackendSelectIn(pydantic.BaseModel):
    definition: str = ""


class AgentProfilesBulkIn(pydantic.BaseModel):
    profiles: list = []


class CommandIn(pydantic.BaseModel):
    command: dict = {}


class ProvidersIn(pydantic.BaseModel):
    providers: list = []


class ProviderDiscoverIn(pydantic.BaseModel):
    base_url: str = ""
    api_key: str = ""


class CloudModelsIn(pydantic.BaseModel):
    api_key: str = ""
    concurrency: int | None = None


_CLOUD_STATUS = {"ts": 0.0, "data": {}}


_CLOUD_STATUS_TTL = 60.0


def _cloud_balance_summary(data: dict) -> dict:
    data = data if isinstance(data, dict) else {}
    inc = data.get("included") or {}
    pur = data.get("purchased") or {}
    out = {"purchased_usd": pur.get("balance_usd")}
    if isinstance(inc, dict) and "balance_usd" in inc:
        out.update({
            "included_usd": inc.get("balance_usd"),
            "allowance_usd": inc.get("allowance_usd"),
            "period_until": (inc.get("period") or {}).get("until"),
        })
    elif isinstance(inc, dict) and "session" in inc:
        out["session_percent"] = (inc.get("session") or {}).get(
            "remaining_percent")
        out["weekly_percent"] = (inc.get("weekly") or {}).get(
            "remaining_percent")
    return out
