"""Per-user Assistant: one chat that routes to chat/vision/audio/embedding/
decision models and uses the user's skills, MCP catalog, and memory.

Identity (access key or login session) scopes everything: model visibility,
skills/MCP grants, Qdrant collections, and the stored conversation.
"""
import asyncio
import base64
import copy
import contextvars
import hashlib
import io
import fnmatch
import functools
import json
import logging
import os
import platform
import re
import secrets
import subprocess
import threading
import time
import uuid

import httpx
import pydantic
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from logging.handlers import RotatingFileHandler
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response, StreamingResponse

import access
import assistant_acp
import assistant_agents
import assistant_automation as automation
import assistant_board
import assistant_events
import assistant_team
import companion_harness
import config_loader as cfg
import engine_registry
import features
import farm_native
import harness_backends
import thinking
import harness_local
import model_retry
import runtime_paths
import secrets_vault
import settings_store
import swap_manager
import usage_summary
from settings_store import (_dump_settings_yaml_preserving,
                            _load_settings_yaml_preserving)
from web_shared import (_access_filter_models, _gateway_headers,
                        _gateway_url, _raw_is_private)
from farm_addons import (qdrant, ingest, memory_metrics, memory_router,
                         config as addon_config, skills, terminal, scoping,
                         commands_store, plugins_store)
from farm_addons.manager import manager as mcp_manager
from farm_addons import item_groups
from farm_addons.aggregator import tool_is_destructive
from routes import skills_host
from public_errors import public_error
from safe_paths import local_import_roots, under, within
from owner_ids import owner_id


def _mcp_field(obj, name, default=None):
    from farm_addons.mcp_compat import field
    return field(obj, name, default)


def _require_enabled():
    if not features.assistant_enabled():
        raise HTTPException(status_code=404, detail="not found")


router = APIRouter(dependencies=[Depends(_require_enabled)])

_ASSISTANT_LOG = os.path.join(runtime_paths.data_dir(), "config",
                              "assistant", "assistant.log")
_ALOG = logging.getLogger("llama_farm.assistant")
if not _ALOG.handlers:
    try:
        os.makedirs(os.path.dirname(_ASSISTANT_LOG), exist_ok=True)
        _h = RotatingFileHandler(_ASSISTANT_LOG, maxBytes=2 * 1024 * 1024,
                                 backupCount=2, encoding="utf-8")
        _h.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"))
        _ALOG.addHandler(_h)
        _ALOG.setLevel(logging.INFO)
        _ALOG.propagate = False
        try:
            os.chmod(_ASSISTANT_LOG, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _alog(msg, *args, level=logging.INFO):
    try:
        _ALOG.log(level, msg, *args)
    except Exception:
        pass


_MAX_DOC_BYTES = 8 * 1024 * 1024
_MAX_DOC_CHARS = 2_000_000
_MAX_HISTORY = 400
_MAX_CHATS = 100


def _max_history() -> int:
    """Stored-message cap per chat (newest kept). Override for long chats.

    ``FARM_ASSISTANT_MAX_MESSAGES`` lets an install keep more history than the
    default without an unbounded store file.
    """
    raw = (os.environ.get("FARM_ASSISTANT_MAX_MESSAGES") or "").strip()
    try:
        n = int(raw) if raw else _MAX_HISTORY
    except ValueError:
        n = _MAX_HISTORY
    return max(1, min(n, 100_000))


# ---------------- identity / history ----------------
def _req_key(request) -> str:
    """Resolve the caller's access key (Bearer/key or login cookie)."""
    try:
        return (access.request_token_from_scope(request.scope)
                or access.request_key(request) or "")
    except Exception:
        return ""


def _owner(request: Request) -> str:
    import memory_spaces
    return memory_spaces.owner_for_request(request)


def _login_name(request: Request) -> str:
    """Human identity for the per-user memory collection and sandbox: one per
    person, never shared by two keys with the same name (access.person_name)."""
    name = access.person_name(request)
    if not name:
        tok = (access.request_key(request)
               or access.request_token_from_scope(request.scope) or "").strip()
        name = "console" if not tok else "user"
    return name


def _user_collection(request: Request) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", _login_name(request)).strip("-_")
    base = base[:100] or "user"
    return (base + "-assistant-farm")[:128]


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


def _history_path(owner: str) -> str:
    d = os.path.join(runtime_paths.data_dir(), "config", "assistant")
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except Exception:
        pass
    return os.path.join(d, owner + ".json")


def _terminal_target(owner: str, key: str = "") -> str:
    t = str(_load_settings(owner, key).get("terminal_target") or "sandbox")
    return t if t in ("sandbox", "farm", "companion") else "sandbox"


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


def _terminal_backend_label(owner: str, key: str = "") -> str:
    target = _terminal_target(owner, key)
    if target == "farm":
        return "farm-native"
    if target == "companion":
        try:
            hid = str(_load_settings(owner, key).get("desktop_harness") or "")
        except Exception:
            hid = ""
        return "companion" + ((":" + hid) if hid else "")
    return "sandbox"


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


def _invalidate_config_cache(owner: str = "") -> None:
    if owner:
        _ASSISTANT_CONFIG_CACHE.pop(owner, None)
    else:
        _ASSISTANT_CONFIG_CACHE.clear()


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


def _control_identity() -> bool:
    return ((access.gate_open() and access.view_allow() is None)
            or access.is_admin(None))


def _cloud_models_cached(owner: str = "") -> list:
    try:
        d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
        if owner:
            ent = (d.get("ollama_user_models") or {}).get(owner) or {}
            vals = ent.get("models") or []
        else:
            vals = d.get("ollama_models") if isinstance(d, dict) else []
        return [str(x)[:160] for x in (vals or [])
                if str(x).strip()][:200]
    except Exception:
        return []


def _migrate_legacy_cloud(owner: str) -> None:
    """Move the old farm-wide Ollama key/model cache to the admin identity."""
    try:
        if not owner or secrets_vault.get_ollama_api_key(owner):
            return
        if not _control_identity():
            return
        legacy = secrets_vault.get_ollama_api_key("")
        if not legacy:
            return
        secrets_vault.set_ollama_api_key(legacy, owner)
        names = _cloud_models_cached("")
        if names:
            _save_cloud_models([
                {"name": n, "capabilities": _cloud_model_caps(n, "")}
                for n in names], owner)
    except Exception:
        pass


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


def _cloud_model_known(mid: str, owner: str = "") -> bool:
    if not mid.startswith("ollama:"):
        return bool(assistant_agents.model_config(mid))
    if not secrets_vault.ollama_api_key_set(owner):
        return False
    return (mid.split("ollama:", 1)[1] in _cloud_models_cached(owner)
            and _cloud_model_allowed(mid, owner))


def _check_cloud_model(mid: str, owner: str = "") -> None:
    if not mid.startswith("ollama:"):
        _check_model(mid)
        return
    if not _cloud_model_known(mid, owner):
        raise HTTPException(404, f"model '{mid}' not found")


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


def _load_permissions(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    rules = data.get("permissions")
    return [r for r in rules if isinstance(r, dict)] if isinstance(rules, list) else []


@_store_locked
def _save_permissions(owner: str, key: str, rules: list) -> None:
    data = _read_store(owner, key)
    data["permissions"] = rules[-500:]
    _write_store(owner, data, key)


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


async def _permission_gate(name: str, args: dict, spec: dict, owner: str,
                           key: str, user: str, q,
                           agent_rules=None) -> str:
    action, resource = _permission_action_resource(name, args, spec)
    if not action:
        return ""
    if bool(_load_settings(owner, key).get("bypass_permissions")):
        _alog("permission_bypass owner=%s action=%s resource=%s",
              owner, action, resource)
        return ""
    if owner and companion_harness.connected(owner):
        tr = await _desktop_plugin_transform(
            owner, "permission", {"action": action, "resource": resource})
        if tr.get("allow") is False:
            return ("[denied] " + str(tr.get("reason") or
                    "blocked by a desktop plugin"))
    rules = _load_permissions(owner, key)
    effect = _permission_effect(
        action, resource, list(rules) + list(agent_rules or []))
    if effect == "allow":
        return ""
    if effect == "deny":
        return (f"[denied] {action} on '{resource}' is blocked by the "
                "desktop permission policy")
    if q is None:
        return (f"[denied] {action} on '{resource}' requires approval; "
                "sub-agents cannot request it")
    question = (f"Desktop agent wants to {action}: {resource}\n"
                "Allow this action?")
    try:
        await companion_harness.broadcast_event(owner, {
            "type": "permission.updated",
            "properties": {"action": action, "resource": resource,
                           "sessionID": "farm"},
        })
    except Exception:
        pass
    ans = await _ask_user({
        "title": "Permission required",
        "questions": [{
            "header": "Permission",
            "question": question,
            "options": [
                {"label": "Allow once", "value": "once"},
                {"label": "Allow always", "value": "always"},
                {"label": "Reject", "value": "reject"},
            ],
            "allow_custom": False,
            "multi_select": False,
        }],
    }, user, q)
    low = str(ans or "").lower()
    if "always" in low and "reject" not in low:
        pattern = _permission_saved_pattern(action, resource)
        if not any(str(r.get("action")) == action
                   and str(r.get("resource")) == pattern
                   and str(r.get("effect")) == "allow" for r in rules):
            rules.append({"action": action, "resource": pattern,
                          "effect": "allow"})
            _save_permissions(owner, key, rules)
        _alog("permission_always owner=%s action=%s resource=%s",
              owner, action, pattern)
        return ""
    if "allow once" in low or ("allow" in low and "reject" not in low):
        return ""
    _alog("permission_denied owner=%s action=%s resource=%s",
          owner, action, resource)
    return f"[denied] user rejected {action} on '{resource}'"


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


def _load_agent_profiles(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    vals = data.get("agent_profiles")
    return [v for v in vals if isinstance(v, dict)] if isinstance(vals, list) else []


@_store_locked
def _save_agent_profiles(owner: str, key: str, vals: list) -> None:
    data = _read_store(owner, key)
    data["agent_profiles"] = vals[-100:]
    _write_store(owner, data, key)


def _agents_addon_allowed(key: str) -> bool:
    if not key:
        return True
    try:
        rec = access.key_record(key)
        if not rec:
            return True
        feats = access.features_for_record(rec)
        return bool((feats.get("addons") or {}).get("agents", False))
    except Exception:
        return False


def _agents_allow(key: str):
    """Agent allowlist for this key. None = unrestricted."""
    if not key:
        return None
    try:
        rec = access.key_record(key)
        if not rec:
            return None
        if rec.get("admin"):
            return None
        allowed = rec.get("agents")
    except Exception:
        return set()
    if allowed is None:
        return None
    out = {str(x) for x in (allowed or []) if str(x).strip()}
    try:
        from farm_addons import agents as agent_store
        out |= agent_store.owned_slugs(agent_store.owner_id(key))
    except Exception:
        pass
    return out


def _agent_profiles(owner: str, key: str = "", include_team: bool = False) -> list:
    custom = {str(p.get("id")): p for p in _load_agent_profiles(owner, key)
              if p.get("id")}
    out = []
    bases = list(_BUILTIN_AGENTS)
    if include_team:
        bases += assistant_team.team_profiles()
    for base in bases:
        out.append(dict(base, **custom.pop(base["id"], {})))
    try:
        if _agents_addon_allowed(key):
            from farm_addons import agents as agent_store
            rec = access.key_record(key) if key else None
            admin = bool((rec or {}).get("admin")) or bool(access.is_admin(None))
            for p in agent_store.list_agents(key, admin=admin):
                out.append(dict(p, **custom.pop(p["id"], {})))
    except Exception:
        pass
    out.extend(custom.values())
    allow = _agents_allow(key)
    if allow is not None:
        out = [p for p in out if str(p.get("id") or "") in allow]
    try:
        if not access.gate_open():
            models = access.view_allow()
            if models is not None:
                out = [p for p in out
                       if not str(p.get("model") or "").strip()
                       or str(p.get("model")) in models]
    except Exception:
        pass
    try:
        from farm_addons import agents as _agent_mem_store
        from farm_addons import agent_groups as _agent_groups
        _gone = _agent_mem_store.deleted_defaults()
        if _gone:
            out = [p for p in out if str(p.get("id") or "") not in _gone]
        for p in out:
            aid = str(p.get("id") or "").strip()
            groups = _agent_groups.for_agent(aid) if aid else []
            p["groups"] = [str(g.get("id") or "") for g in groups]
            caps = _agent_mem_store.default_capabilities()
            caps.update(p.get("file_capabilities")
                        or _agent_mem_store.file_capabilities_for(aid))
            caps.update(_agent_groups.capabilities_for(aid))
            caps.update(_agent_mem_store.capabilities(aid))
            p["capabilities"] = caps
            p["style"] = (_agent_mem_store.style(aid)
                          or _agent_groups.style_for(aid)
                          or str(p.get("style") or ""))
            if groups:
                p["permissions"] = list(p.get("permissions") or []) + [
                    x for g in groups for x in (g.get("permissions") or [])]
                extra = _agent_groups.instructions_for(aid)
                if extra:
                    p["system"] = (str(p.get("system") or "").rstrip() +
                                   "\n\n" + extra).strip()
        for p in out:
            aid = str(p.get("id") or "").strip()
            if aid:
                import memory_spaces
                p["memory"] = memory_spaces.personal_agent_memory(
                    _agent_mem_store.memory_for(aid, _agent_mem_store.isolation(aid)),
                    owner)
                p["prompt_sections"] = _agent_mem_store.prompt_sections(aid)
    except Exception:
        pass
    return out


def _agent_profile(owner: str, key: str, agent_id: str, extra=None,
                   include_team: bool = False):
    aid = str(agent_id or "").strip()
    if not aid:
        return None
    aid = assistant_team.ALIASES.get(aid, assistant_team.ALIASES.get(
        aid.lower(), aid)) if include_team else aid
    for p in list(_agent_profiles(owner, key, include_team)) + list(extra or []):
        if str(p.get("id")) == aid:
            return p
    return None


def _load_commands(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    vals = data.get("commands")
    return [v for v in vals if isinstance(v, dict)] if isinstance(vals, list) else []


@_store_locked
def _save_commands(owner: str, key: str, vals: list) -> None:
    data = _read_store(owner, key)
    data["commands"] = vals[-200:]
    _write_store(owner, data, key)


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


def _load_providers(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    vals = data.get("providers")
    return [v for v in vals if isinstance(v, dict)] if isinstance(vals, list) else []


@_store_locked
def _save_providers(owner: str, key: str, vals: list) -> None:
    prev = {str(p.get("id")): p for p in _load_providers(owner, key)}
    clean = []
    for p in (vals or []):
        if not isinstance(p, dict):
            continue
        pid = re.sub(r"[^A-Za-z0-9_-]+", "-", str(p.get("id") or ""))[:60]
        base = str(p.get("base_url") or "").strip().rstrip("/")
        models, contexts = _provider_model_details(p)
        models = [m[:120] for m in models]
        if len(models) > 100:
            models = models[:100]
            contexts = {m: contexts[m] for m in models if m in contexts}
        if not pid or not base.startswith(("http://", "https://")) or not models:
            continue
        roles = {}
        for role in ("embedding_models", "vision_models"):
            picked = [str(m)[:120] for m in (p.get(role) or [])
                      if str(m)[:120] in models]
            if picked:
                roles[role] = picked
        clean.append({
            **roles,
            "id": pid,
            "name": str(p.get("name") or pid)[:120],
            "base_url": base[:500],
            "api_key": (str(p.get("api_key") or "")[:500] or
                        str((prev.get(pid) or {}).get("api_key") or "")[:500]),
            "models": models,
            "model_contexts": contexts,
            "kind": str(p.get("kind") or "openai")[:40],
            # only the farm's own Anthropic bridge is internal; the flag never comes from the caller alone
            "internal": _is_bridge(base),
            "context": max(1024, min(1048576,
                int(p.get("context") or 32768))),
        })
    data = _read_store(owner, key)
    data["providers"] = clean
    _write_store(owner, data, key)


def _public_providers(owner: str, key: str = "") -> list:
    out = []
    for p in _load_providers(owner, key):
        q = dict(p)
        q["api_key_set"] = bool(q.pop("api_key", ""))
        out.append(q)
    return out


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


def _provider_for_model(owner: str, key: str, model_id: str,
                        extra=None):
    mid = str(model_id or "")
    if not mid.startswith("prov:"):
        return None
    parts = mid.split(":", 2)
    if len(parts) != 3:
        return None
    pid, model = parts[1], parts[2]
    for p in list(_load_providers(owner, key)) + list(extra or []):
        if str(p.get("id")) != pid:
            continue
        models, contexts = _provider_model_details(p)
        if model not in models:
            continue
        if not _is_bridge(p.get("base_url")) and _provider_target_refused(p.get("base_url"), key):
            return None
        return {"id": pid, "model": model,
                "base_url": str(p.get("base_url") or "").rstrip("/"),
                "api_key": str(p.get("api_key") or ""),
                "kind": str(p.get("kind") or "openai"),
                "internal": _is_bridge(p.get("base_url")),
                "context": int(contexts.get(model) or p.get("context") or 32768)}
    return None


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


def _continue_targets(owner: str, key: str, request: Request,
                      primary_model: str, extra_providers=None) -> list:
    """Ordered fallback targets for Continue mode (quota/rate-limit only).

    Each entry: {id, model, base, headers}. Honours the user's flat
    continue_order list exactly as composed; local gateway models are
    just entries without a prefix. Harness (ACP) entries are skipped.
    """
    if _CM_DISABLE.get():
        return []
    try:
        st = _load_settings(owner, key)
    except Exception:
        return []
    if not _setting_bool(st.get("continue_mode")):
        return []
    order = st.get("continue_order")
    if not isinstance(order, list):
        return []
    cloud_key = ""
    try:
        cloud_key = secrets_vault.get_ollama_api_key(owner) or ""
    except Exception:
        cloud_key = ""
    local_headers = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        local_headers["cookie"] = "farm_session=" + sid
    tok = access.request_key(request) if request else ""
    if tok:
        local_headers["authorization"] = "Bearer " + tok
    out = []
    seen = {str(primary_model or "")}
    for raw in order[:6]:
        mid = str(raw or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        if mid.startswith("harness:"):
            parts = mid.split(":")
            hid = parts[1] if len(parts) > 1 else ""
            hm = ":".join(parts[2:]) if len(parts) > 2 else ""
            if not hid:
                continue
            out.append({"id": mid, "kind": "harness", "harness": hid,
                        "harness_model": hm, "model": mid,
                        "base": "", "headers": {}})
            continue
        if mid.startswith("prov:"):
            prov = _provider_for_model(owner, key, mid, extra=extra_providers)
            if not prov or not prov.get("base_url"):
                continue
            h = ({"authorization": "Bearer " + prov["api_key"]}
                 if prov.get("api_key") else {})
            out.append({"id": mid, "model": prov["model"],
                        "base": prov["base_url"], "headers": h})
        elif mid.startswith("ollama:"):
            cm = mid.split("ollama:", 1)[1]
            if not cm or not cloud_key:
                continue
            out.append({"id": mid, "model": cm,
                        "base": OLLAMA_CLOUD_BASE,
                        "headers": {"authorization": "Bearer " + cloud_key}})
        else:
            out.append({"id": mid, "model": mid,
                        "base": _gateway_url(""), "headers": dict(local_headers)})
    return out


def _continue_all(owner, key, request, settings, extra=None) -> list:
    """Full ordered Continue targets (primary first), ignoring the primary
    exclusion that the in-turn fallback list uses."""
    st = dict(settings or {})
    st["continue_mode"] = True
    return _continue_targets(owner, key, request, "", extra_providers=extra)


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


def _continue_primary(owner: str, key: str, settings: dict | None = None) -> str:
    """Continue mode's first usable model; '' when Continue mode is off or
    its list has nothing usable."""
    if settings is None:
        settings = _load_settings(owner, key)
    if not _continue_on(settings):
        return ""
    order = settings.get("continue_order")
    if not isinstance(order, list):
        return ""
    try:
        cloud_ok = bool(secrets_vault.ollama_api_key_set(owner))
    except Exception:
        cloud_ok = False
    for mid in order:
        mid = str(mid or "").strip()
        if not mid:
            continue
        if mid.startswith("prov:") and not _provider_for_model(owner, key, mid):
            continue
        if mid.startswith("ollama:") and not cloud_ok:
            continue
        return mid
    return ""


def _effective_chat_model(owner: str, key: str, settings: dict | None = None) -> str:
    """The model the user's chat actually runs on: Continue mode's primary
    when it is on, else the saved chat model. Background work (board agents,
    sub-agents without a model, extraction, the chief) must use this, or it
    loads the saved chat model next to the Continue model."""
    if settings is None:
        settings = _load_settings(owner, key)
    return (_continue_primary(owner, key, settings)
            or str((settings or {}).get("chat_model") or "").strip())


async def _harness_handoff(c, request, target, convo, emit) -> str:
    """Continue an in-flight turn on an ACP harness after a quota failure.

    Reuses the harness turn machinery with a transcript prompt so the agent
    can pick up where the provider stopped. Streams deltas through emit().
    """
    hid = str(target.get("harness") or "")
    hm = str(target.get("harness_model") or "")
    if not hid:
        raise RuntimeError("harness target missing id")
    owner = _owner(request)
    key = _store_key(request)
    user = _login_name(request)
    settings = _load_settings(owner, key)
    prompt = ("You are continuing an in-flight Harness turn after the previous "
              "provider hit its quota. Continue the task from this transcript. "
              "Do not repeat work that is already complete.\n\n"
              + _convo_transcript(convo))
    c2 = ChatIn(model=str(getattr(c, "model", "") or ("harness:" + hid)),
                messages=[Msg(role="user", content=prompt)],
                chat_id=str(getattr(c, "chat_id", "") or ""),
                continue_turn=True)
    local = False
    try:
        local = any(str(b.get("definition")) == hid
                    for b in harness_local.detect_backends())
    except Exception:
        local = False
    if local:
        gen = _local_backend_stream(
            c2, request, settings, hid, "", 
            "continue-" + owner[:12] + "-" + str(getattr(c, "chat_id", "") or "")[:16],
            owner, key, user, harness_model=hm)
    else:
        gen = _external_backend_chat(c2, request, settings, hid)
    parts = []
    final = ""
    async for chunk in gen:
        for line in str(chunk).splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload in ("", "[DONE]"):
                continue
            try:
                ev = json.loads(payload)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("error"):
                raise RuntimeError(str(ev["error"]))
            if any(k in ev for k in ("tool_call", "tool_update", "tool_result")):
                await emit(None, None, ev)
                continue
            ch = ev.get("choices") or []
            if ch and isinstance(ch[0], dict):
                d = ch[0].get("delta") or {}
                rc = d.get("reasoning_content")
                if isinstance(rc, str) and rc:
                    await emit(None, rc)
                cc = d.get("content")
                if isinstance(cc, str) and cc:
                    parts.append(cc)
                    await emit(cc, None)
            if isinstance(ev.get("final"), str) and ev["final"]:
                final = ev["final"]
    return final or "".join(parts)


async def _continue_harness_run(c, request, settings, owner, key):
    """Run a Continue-mode turn across the full ordered list.

    Every target is attempted with the full conversation history (harness
    targets get a transcript prompt), so switching between cloud providers,
    local models, and ACP harnesses is seamless. A target that fails before
    producing any text falls through to the next; once text streams we commit.
    """
    targets = _continue_all(owner, key, request, settings)
    if not targets:
        return None

    async def gen():
        yield ": connected\n\n"
        last = ""
        for t in targets:
            tid = str(t.get("id") or "")
            _nonlocal_t = tid.startswith(("harness:", "ollama:", "prov:"))
            _target_timeout = 600.0 if _nonlocal_t else 1800.0
            mi_sent = False
            _alog("continue_try model=%s kind=%s", tid,
                  t.get("kind") or "openai")
            if t.get("kind") == "harness":
                qh: asyncio.Queue = asyncio.Queue()

                async def emit(_c=None, _r=None, _ev=None):
                    await qh.put((_c, _r, _ev))

                task = asyncio.create_task(
                    _harness_handoff(c, request, t, c.messages, emit))
                committed = False
                _t0 = time.monotonic()
                while True:
                    done = task.done()
                    if not done and (time.monotonic() - _t0) > _target_timeout:
                        task.cancel()
                        last = "timeout after %ds" % int(_target_timeout)
                        _alog("continue_target_timeout model=%s", tid,
                              level=logging.WARNING)
                        try:
                            await task
                        except Exception:  # noqa: BLE001
                            pass
                        if committed:
                            yield _sse({"error": last})
                            return
                        break
                    try:
                        content, reason, tool_ev = await asyncio.wait_for(
                            qh.get(), timeout=0.2)
                    except asyncio.TimeoutError:
                        if done:
                            break
                        continue
                    if tool_ev:
                        yield _sse(tool_ev)
                        continue
                    if content or reason:
                        committed = True
                        if not mi_sent:
                            mi_sent = True
                            yield _sse({"model_info": {"id": tid}})
                        d = ({"content": content} if content
                             else {"reasoning_content": reason})
                        yield _sse({"choices": [{"delta": d}]})
                if task.cancelled():
                    continue
                try:
                    text = task.result()
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    last = public_error(e, "model call failed")
                    _alog("continue_harness_failed model=%s error=%s",
                          tid, last[:300], level=logging.WARNING)
                    if committed:
                        yield _sse({"error": last})
                        return
                    continue
                if not committed and text:
                    if not mi_sent:
                        mi_sent = True
                        yield _sse({"model_info": {"id": tid}})
                    yield _sse({"choices": [{"delta": {"content": text}}]})
                yield _sse({"final": (text or "")[:200000]})
                yield "data: [DONE]\n\n"
                return
            # OpenAI-compatible target: run the whole turn again with the
            # same history. The recursion is guarded so it can't re-enter
            # Continue mode.
            try:
                c2 = c.model_copy(update={"model": tid, "backend": "farm"})
            except Exception:
                c2 = c.copy(update={"model": tid, "backend": "farm"})
            tok = _CM_DISABLE.set(True)
            _rtok = _CM_READ_TIMEOUT.set(600.0 if _nonlocal_t else 0.0)
            started = False
            err = ""
            try:
                resp = await _assistant_chat_impl(c2, request)
                async for chunk in resp.body_iterator:
                    s = (chunk.decode("utf-8", "replace")
                         if isinstance(chunk, (bytes, bytearray))
                         else str(chunk))
                    if not started:
                        if '"error"' in s and '"choices"' not in s:
                            err = s
                            break
                        if '"choices"' in s or '"final"' in s:
                            started = True
                    if started:
                        if not mi_sent:
                            mi_sent = True
                            yield _sse({"model_info": {"id": tid}})
                        yield s
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                err = public_error(e, "model call failed")
            finally:
                _CM_READ_TIMEOUT.reset(_rtok)
                _CM_DISABLE.reset(tok)
            if started:
                return
            last = err or "no output"
            _alog("continue_openai_failed model=%s error=%s",
                  tid, last[:300], level=logging.WARNING)
        yield _sse({"error": _model_failure_text(
            last or "Continue mode: no model available", str(c.model))})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


def _thinking_kind(base: str, provider_kind: str = "") -> str:
    """Backend family for thinking control: local/ollama/openai/anthropic."""
    b = str(base or "").strip().rstrip("/")
    if not b or b == _gateway_url("").rstrip("/"):
        return "local"
    if b == OLLAMA_CLOUD_BASE.rstrip("/"):
        return "ollama"
    pk = str(provider_kind or "").strip().lower()
    try:
        from urllib.parse import urlparse
        host = (urlparse(b).hostname or "").lower()
    except ValueError:
        host = ""
    if pk == "anthropic" or host == "anthropic.com" or host.endswith(".anthropic.com"):
        return "anthropic"
    if pk in ("local", "ollama"):
        return pk
    return "openai"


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


async def _desktop_plugin_catalog(owner: str, wait: float | None = None) -> dict:
    now = time.time()
    cached = _PLUGIN_TOOLS_CACHE.get(owner)
    if cached and now - cached.get("ts", 0) < cached.get("ttl", 10):
        return cached.get("catalog") or {"tools": [], "commands": [], "agents": []}
    kwargs = {} if wait is None else {"wait": wait}
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": "plugin_catalog", "args": {}}, 8, **kwargs)
    ok = bool(res.get("ok"))
    err = str(res.get("error") or "")
    data = res.get("data") if ok else None
    if not isinstance(data, dict):
        data = {"tools": [], "commands": [], "agents": [], "providers": []}
    data = {
        "tools": data.get("tools") if isinstance(data.get("tools"), list) else [],
        "commands": data.get("commands") if isinstance(data.get("commands"), list) else [],
        "agents": data.get("agents") if isinstance(data.get("agents"), list) else [],
        "providers": data.get("providers") if isinstance(data.get("providers"), list) else [],
        "plugins": data.get("plugins") if isinstance(data.get("plugins"), list) else [],
        "dir": str(data.get("dir") or ""),
    }
    # A silent companion must not be retried on every turn. Mark it offline
    # (which deselects it and closes its WS so it can reconnect) and cache the
    # empty result briefly so the next message stays fast.
    failed = (not ok) and ("timed out" in err or "queue is full" in err)
    if failed:
        hid = companion_harness.mark_unresponsive(
            owner, harness_id=res.get("harness_id"), reason=err)
        if hid:
            assistant_events.publish(owner, {
                "type": "desktop_harnesses", "harness_id": hid,
                "reason": err})
    _PLUGIN_TOOLS_CACHE[owner] = {
        "ts": now, "ttl": 30 if failed else 10, "catalog": data}
    return data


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


async def _desktop_plugin_tools(owner: str) -> list:
    return (await _desktop_plugin_catalog(owner)).get("tools", [])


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


async def _desktop_plugin_transform(owner: str, stage: str,
                                    payload: dict) -> dict:
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": "plugin_transform",
                "args": {"stage": stage, "payload": payload}}, 8)
    if not res.get("ok") or not isinstance(res.get("data"), dict):
        return dict(payload or {}, allow=True)
    return res["data"]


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


def _settings_subscribe(owner: str) -> asyncio.Queue:
    return assistant_events.subscribe(owner)


def _settings_unsubscribe(owner: str, q: asyncio.Queue) -> None:
    assistant_events.unsubscribe(owner, q)


def _settings_publish(owner: str, settings: dict, client_id: str = "") -> None:
    assistant_events.publish(owner, {
        "type": "settings", "settings": settings, "client_id": client_id})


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


def _desktop_agent_state(request: Request) -> dict:
    """Desktop-agent capabilities: same companion flag as the terminal harness."""
    owner = _owner(request)
    active = companion_harness.active(owner)
    connected = active is not None
    return {
        "desktop_agent": connected,
        "desktop_agent_connected": connected,
        "desktop_agent_workspace": (str(active.get("workspace") or "")
                                    if active else ""),
        "desktop_agent_os": (str(active.get("platform") or "") if active else ""),
        "desktop_agent_arch": (str(active.get("arch") or "") if active else ""),
    }

def _store_key(request: Request) -> str:
    """The caller's access identity for at-rest encryption.

    Bearer key first, then the web-login cookie's mapped key. The key is used
    only to derive an AES-GCM key for this request and is never persisted.
    """
    try:
        return (access.request_key(request)
                or access.request_token_from_scope(request.scope) or "").strip()
    except Exception:
        return ""


def _fallback_secret() -> bytes:
    """Install-local secret for keyless console history (not for users)."""
    path = os.path.join(os.path.dirname(_history_path("console")), ".secret")
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if len(raw) >= 32:
            return raw[:32]
    except OSError:
        pass
    raw = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
    except OSError:
        pass
    return raw


def _encryption_key(owner: str, key: str = "") -> bytes:
    ikm = (key or "").encode("utf-8") or _fallback_secret()
    return HKDF(algorithm=hashes.SHA256(), length=32,
                salt=_ASSISTANT_KDF_SALT,
                info=("assistant:" + owner).encode("utf-8")).derive(ikm)


def _clean_messages(messages) -> list:
    clean = []
    # Keep the NEWEST messages. The old [:_MAX_HISTORY] slice kept the oldest
    # turns and silently dropped recent ones once a chat passed the cap, so
    # reopening a long chat lost exactly what the user just said.
    for m in (messages or [])[-_max_history():]:
        if not isinstance(m, dict):
            continue
        item = {"role": str(m.get("role") or "user"),
                "content": str(m.get("content") or "")[:200_000]}
        if item["role"] == "assistant":
            reasoning = m.get("reasoning")
            if reasoning:
                item["reasoning"] = str(reasoning)[:200_000]
            tools = m.get("tools")
            if isinstance(tools, list) and tools:
                kept = []
                for t in tools[:40]:
                    if not isinstance(t, dict):
                        continue
                    args = t.get("args")
                    if isinstance(args, (dict, list)):
                        try:
                            args = json.dumps(args, ensure_ascii=False)[:8000]
                        except Exception:
                            args = ""
                    kept.append({
                        "name": str(t.get("name") or "tool")[:120],
                        "args": str(args or "")[:8000],
                        "output": str(t.get("output") or "")[:12000],
                    })
                if kept:
                    item["tools"] = kept
            segs = m.get("segments")
            if isinstance(segs, list) and segs:
                kept_segs = []
                for seg in segs[:120]:
                    if not isinstance(seg, dict):
                        continue
                    typ = str(seg.get("type") or "")
                    if typ in ("text", "reasoning"):
                        txt = str(seg.get("text") or "")[:200_000]
                        if txt:
                            kept_segs.append({"type": typ, "text": txt})
                    elif typ == "tool":
                        args = seg.get("args")
                        if isinstance(args, (dict, list)):
                            try:
                                args = json.dumps(args, ensure_ascii=False)[:8000]
                            except Exception:
                                args = ""
                        kept_segs.append({
                            "type": "tool",
                            "name": str(seg.get("name") or "tool")[:120],
                            "args": str(args or "")[:8000],
                            "output": str(seg.get("output") or "")[:12000],
                        })
                if kept_segs:
                    item["segments"] = kept_segs
                    # Once an ordered timeline exists, the flat tools list is
                    # legacy duplication and must not be rendered or exported.
                    item.pop("tools", None)
        clean.append(item)
    return clean


def _derive_title(messages, fallback: str = "New chat") -> str:
    for m in (messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if text:
            return text[:60]
    return fallback


def _normalize_store(data: dict) -> dict:
    """Upgrade legacy single-history stores to encrypted chat conversations."""
    if not isinstance(data, dict):
        return {}
    convs = data.get("conversations")
    if not isinstance(convs, list):
        convs = []
        legacy = data.pop("messages", None)
        if isinstance(legacy, list) and legacy:
            cid = secrets.token_hex(8)
            now = time.time()
            convs.append({"id": cid,
                          "title": _derive_title(legacy),
                          "messages": _clean_messages(legacy),
                          "pinned_docs": [],
                          "created": now, "updated": now})
            data["active_chat"] = cid
        data["conversations"] = convs
    clean = []
    for c in convs:
        if not isinstance(c, dict):
            continue
        cid = re.sub(r"[^A-Za-z0-9_-]+", "", str(c.get("id") or ""))[:32]
        if not cid:
            cid = secrets.token_hex(8)
        msgs = _clean_messages(c.get("messages"))
        clean.append({"id": cid,
                      "title": str(c.get("title") or _derive_title(msgs))[:120],
                      "messages": msgs,
                      "pinned_docs": [str(x)[:64] for x in
                                      (c.get("pinned_docs") or [])[:16]],
                      "workspace": _clean_workspace(c.get("workspace")),
                      "harness_id": _clean_harness_id(c.get("harness_id")),
                      "summary": str(c.get("summary") or "")[:24000],
                      "summary_upto": int(c.get("summary_upto") or 0),
                      "summary_anchor": str(c.get("summary_anchor") or "")[:64],
                      "backend": str(c.get("backend") or "")[:80],
                      "acp_session_id": str(c.get("acp_session_id") or "")[:200],
                      "archived": bool(c.get("archived")),
                      "created": float(c.get("created") or time.time()),
                      "updated": float(c.get("updated") or time.time())})
    clean.sort(key=lambda c: c["updated"], reverse=True)
    data["conversations"] = clean[:_MAX_CHATS]
    ids = [c["id"] for c in data["conversations"]]
    active = str(data.get("active_chat") or "")
    data["active_chat"] = active if active in ids else (ids[0] if ids else None)
    return data


def _read_store(owner: str, key: str = "") -> dict:
    """Read and decrypt one user's store; migrate legacy plaintext on read."""
    try:
        with open(_history_path(owner), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    if isinstance(data, list):
        data = {"messages": data}
    if not isinstance(data, dict):
        return {}
    if data.get("v") == 1 and data.get("ct") and data.get("nonce"):
        try:
            nonce = base64.b64decode(data["nonce"])
            ct = base64.b64decode(data["ct"])
            plain = AESGCM(_encryption_key(owner, key)).decrypt(nonce, ct, None)
            decoded = json.loads(plain.decode("utf-8"))
            return _normalize_store(decoded if isinstance(decoded, dict) else {})
        except Exception:
            return {}
    # Legacy plaintext: normalize + encrypt in place after a successful read.
    data = _normalize_store(data)
    try:
        _write_store(owner, data, key)
    except Exception:
        pass
    return data


def _write_store(owner: str, data: dict, key: str = "") -> None:
    path = _history_path(owner)
    d = dict(data or {})
    d["updated"] = time.time()
    try:
        plain = json.dumps(d, separators=(",", ":")).encode("utf-8")
        nonce = secrets.token_bytes(12)
        ct = AESGCM(_encryption_key(owner, key)).encrypt(nonce, plain, None)
        envelope = {"v": 1,
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ct": base64.b64encode(ct).decode("ascii")}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(envelope, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        pass


def _load_history(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    active = data.get("active_chat")
    chat = next((c for c in convs if c.get("id") == active),
                convs[0] if convs else None)
    return _clean_messages((chat or {}).get("messages"))


@_store_locked
def _save_history(owner: str, messages: list, key: str = "") -> None:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    active = data.get("active_chat")
    chat = next((c for c in convs if c.get("id") == active),
                convs[0] if convs else None)
    clean = _clean_messages(messages)
    if chat is None:
        cid = secrets.token_hex(8)
        now = time.time()
        chat = {"id": cid, "title": _derive_title(clean),
                "messages": clean, "pinned_docs": [],
                "created": now, "updated": now}
        convs.insert(0, chat)
        data["active_chat"] = cid
    else:
        chat["messages"] = clean
        if not chat.get("title") or chat.get("title") == "New chat":
            chat["title"] = _derive_title(clean)
        chat["updated"] = time.time()
    data["conversations"] = convs
    _write_store(owner, data, key)


def _setting_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "on", "yes")


def _load_settings(owner: str, key: str = "") -> dict:
    s = _read_store(owner, key).get("settings")
    if not isinstance(s, dict):
        return {}
    for k in _BOOL_SETTINGS:
        if k in s:
            s[k] = _setting_bool(s[k])
    return s


@_store_locked
def _save_settings(owner: str, settings: dict, key: str = "") -> None:
    clean = {}
    for k in _SETTINGS_KEYS:
        if k not in (settings or {}):
            continue
        v = settings[k]
        if k == "system_prompt":
            clean[k] = str(v or "")[:8000]
        elif k == "assistant_name":
            clean[k] = str(v or "").strip()[:80]
        elif k in ("temperature", "max_tokens"):
            try:
                clean[k] = float(v) if k == "temperature" else int(v)
            except Exception:
                pass
        elif k == "context_compact_percent":
            try:
                clean[k] = max(50, min(100, int(v)))
            except Exception:
                pass
        elif k == "context_compaction":
            mode = str(v or "").strip().lower()
            clean[k] = mode if mode in ("summarize", "truncate") else "summarize"
        elif k in ("skills", "mcp_servers", "plugin_tools", "prompts"):
            vals = v if isinstance(v, list) else []
            clean[k] = [str(x)[:200] for x in vals[:200]]
        elif k == "agent_models":
            vals = v if isinstance(v, dict) else {}
            clean[k] = {str(a)[:80]: str(m)[:200]
                        for a, m in list(vals.items())[:80]
                        if str(a).strip()}
        elif k == "dream_interval_hours":
            try:
                clean[k] = max(1.0, min(168.0, float(v)))
            except Exception:
                pass
        elif k == "dream_model":
            clean[k] = str(v or "")[:200]
        elif k == "parallel_tools":
            mode = str(v or "").strip().lower()
            clean[k] = mode if mode in ("auto", "on", "off") else "auto"
        elif k == "prompt_cache":
            mode = str(v or "").strip().lower()
            clean[k] = mode if mode in ("auto", "on", "off") else "auto"
        elif k == "thinking_level":
            clean[k] = thinking.normalize(v) or "default"
        elif k == "thinking_by_model":
            # Merged per model: {"<model>": "default"} clears that model.
            vals = v if isinstance(v, dict) else {}
            cur = (_read_store(owner, key).get("settings") or {}).get(k)
            per = dict(cur) if isinstance(cur, dict) else {}
            for mid, lvl in list(vals.items())[:400]:
                mid = str(mid or "").strip()[:200]
                lvl = thinking.normalize(lvl)
                if not mid or not lvl:
                    continue
                if lvl == "default":
                    per.pop(mid, None)
                else:
                    per[mid] = lvl
            clean[k] = thinking.clean_map(per)
        elif k == "continue_order":
            vals = v if isinstance(v, list) else []
            seen = set()
            out = []
            for x in vals[:24]:
                mid = str(x or "").strip()[:200]
                if mid and mid not in seen:
                    seen.add(mid)
                    out.append(mid)
            clean[k] = out
        elif k in _BOOL_SETTINGS:
            clean[k] = _setting_bool(v)
        elif v is not None:
            clean[k] = str(v)[:200]
    data = _read_store(owner, key)
    existing = data.get("settings")
    if not isinstance(existing, dict):
        existing = {}
    merged = dict(existing)
    merged.update(clean)
    data["settings"] = merged
    _write_store(owner, data, key)


def _find_chat(data: dict, chat_id: str):
    for c in (data.get("conversations") or []):
        if c.get("id") == chat_id:
            return c
    return None


def _chat_backend(owner: str, key: str, chat_id: str) -> str:
    if not chat_id:
        return ""
    try:
        data = _read_store(owner, key)
        chat = _find_chat(data, chat_id) or {}
        return str(chat.get("backend") or "")
    except Exception:
        return ""


@_store_locked
def _set_chat_backend(owner: str, chat_id: str, key: str, backend: str,
                      acp_session_id: str = "") -> None:
    if not chat_id:
        return
    try:
        data = _read_store(owner, key)
        chat = _find_chat(data, chat_id)
        if chat is None:
            return
        chat["backend"] = str(backend or "")[:80]
        if acp_session_id:
            chat["acp_session_id"] = str(acp_session_id)[:200]
        _write_store(owner, data, key)
    except Exception:
        pass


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


@_store_locked
def _delete_chats(owner: str, ids: list, key: str = "") -> list:
    data = _read_store(owner, key)
    wanted = {str(x) for x in (ids or [])}
    convs = data.get("conversations") or []
    removed = [c["id"] for c in convs if c["id"] in wanted]
    kept = [c for c in convs if c["id"] not in wanted]
    if not removed:
        return []
    data["conversations"] = kept
    _remember_deleted(data, removed)
    if data.get("active_chat") in wanted:
        data["active_chat"] = kept[0]["id"] if kept else None
    _write_store(owner, data, key)
    return removed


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


def _chat_view(c: dict, active: str = "") -> dict:
    msgs = _clean_messages(c.get("messages") or [])
    # The ordered segments are the transcript. Never expose the legacy flat
    # tools list to clients or exports.
    for m in msgs:
        if isinstance(m, dict):
            m.pop("tools", None)
    return {"id": c["id"], "title": c.get("title") or "New chat",
            "messages": msgs,
            "pinned_docs": c.get("pinned_docs") or [],
            "workspace": _clean_workspace(c.get("workspace")),
            "harness_id": _clean_harness_id(c.get("harness_id")),
            "backend": str(c.get("backend") or ""),
            "acp_session_id": str(c.get("acp_session_id") or ""),
            "agent_profile": str(c.get("agent_profile") or ""),
            "model_override": str(c.get("model_override") or ""),
            "memory_scope": str(c.get("memory_scope") or "main"),
            "created": c.get("created"), "updated": c.get("updated"),
            "archived": bool(c.get("archived")),
            "active": c["id"] == active}


def _chat_list_item(c: dict, active: str = "") -> dict:
    return {"id": c["id"], "title": c.get("title") or "New chat",
            "message_count": len(c.get("messages") or []),
            "updated": c.get("updated"),
            "workspace": _clean_workspace(c.get("workspace")),
            "harness_id": _clean_harness_id(c.get("harness_id")),
            "archived": bool(c.get("archived")),
            "active": c["id"] == active}


def _list_chats(owner: str, key: str = "") -> dict:
    data = _read_store(owner, key)
    active = data.get("active_chat") or ""
    chats = [_chat_list_item(c, active)
             for c in (data.get("conversations") or [])]
    return {"active": active, "chats": chats}


def _search_sessions(owner: str, key: str = "", q: str = "",
                     limit: int = 20) -> list:
    query = str(q or "").strip().lower()
    if not query:
        return []
    data = _read_store(owner, key)
    out = []
    for c in (data.get("conversations") or []):
        if not isinstance(c, dict):
            continue
        matches = []
        title = str(c.get("title") or "New chat")
        if query in title.lower():
            matches.append({"role": "title", "text": title})
        for m in (c.get("messages") or []):
            if not isinstance(m, dict):
                continue
            text = str(m.get("content") or "")
            if query not in text.lower():
                continue
            idx = text.lower().find(query)
            snippet = text[max(0, idx - 120):idx + len(query) + 220]
            matches.append({"role": str(m.get("role") or ""), "text": snippet})
            if len(matches) >= 5:
                break
        if matches:
            out.append({"chat_id": c.get("id") or "", "title": title,
                        "updated": c.get("updated") or 0,
                        "matches": matches})
        if len(out) >= max(1, min(100, int(limit or 20))):
            break
    out.sort(key=lambda x: x.get("updated") or 0, reverse=True)
    return out


@_store_locked
def _create_chat(owner: str, title: str = "", key: str = "") -> dict:
    data = _read_store(owner, key)
    now = time.time()
    cid = secrets.token_hex(8)
    chat = {"id": cid, "title": (title or "").strip()[:120] or "New chat",
            "messages": [], "pinned_docs": [], "backend": "",
            "created": now, "updated": now}
    data.setdefault("conversations", [])[:0] = [chat]
    data["active_chat"] = cid
    _write_store(owner, data, key)
    return _chat_view(chat, cid)


@_store_locked
def _get_chat(owner: str, chat_id: str, key: str = "",
              wire: bool = True) -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return None
    # Permanent cleanup: ordered segments supersede the legacy flat tools
    # list. Drop the duplicate from old stores instead of only hiding it.
    changed = False
    for m in (chat.get("messages") or []):
        if isinstance(m, dict) and m.get("segments") and m.get("tools"):
            m.pop("tools", None)
            changed = True
    prev_active = data.get("active_chat")
    data["active_chat"] = chat_id
    # Avoid a full-store decrypt/encrypt/write on every open: only persist
    # when the active chat actually changed or legacy data was cleaned up.
    if changed or prev_active != chat_id:
        _write_store(owner, data, key)
    view = _chat_view(chat, chat_id)
    if wire:
        view["messages"] = _trim_transcript_for_wire(view.get("messages") or [])
    return view


@_store_locked
def _save_chat(owner: str, chat_id: str, messages: list,
               title: str | None = None, pinned_docs: list | None = None,
               key: str = "", workspace: str | None = None,
               harness_id: str | None = None,
               backend: str | None = None,
               acp_session_id: str | None = None,
               agent_profile: str | None = None) -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        if chat_id in (data.get("deleted_chats") or {}):
            return None
        now = time.time()
        chat = {"id": chat_id, "title": "New chat", "messages": [],
                "pinned_docs": [], "created": now, "updated": now}
        data.setdefault("conversations", []).insert(0, chat)
    # A workspace-only save must never wipe an existing transcript.
    if messages or not chat.get("messages"):
        chat["messages"] = _clean_messages(messages)
    if title is not None:
        chat["title"] = str(title or "").strip()[:120] or "New chat"
    elif not chat.get("title") or chat.get("title") == "New chat":
        chat["title"] = _derive_title(chat["messages"])
    if pinned_docs is not None:
        chat["pinned_docs"] = [str(x)[:64] for x in (pinned_docs or [])[:16]]
    if workspace is not None:
        chat["workspace"] = _clean_workspace(workspace)
    if harness_id is not None:
        chat["harness_id"] = _clean_harness_id(harness_id)
    if backend is not None:
        chat["backend"] = str(backend or "")[:80]
    if acp_session_id is not None:
        chat["acp_session_id"] = str(acp_session_id or "")[:200]
    if agent_profile is not None:
        aid = str(agent_profile or "").strip()
        chat["agent_profile"] = aid[:100]
        prof = _agent_profile(owner, key, aid) if aid else None
        isolated = bool(prof and (
            prof.get("custom") or prof.get("team")
            or str(prof.get("mode") or "") == "subagent"))
        chat["memory_scope"] = ("agent:" + aid) if isolated else "main"
    chat.setdefault("memory_scope", "main")
    chat["updated"] = time.time()
    data["active_chat"] = chat_id
    _write_store(owner, data, key)
    return _chat_view(chat, chat_id)


@_store_locked
def _clear_chat(owner: str, chat_id: str, key: str = "") -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return None
    chat["messages"] = []
    chat["pinned_docs"] = []
    chat["title"] = "New chat"
    chat["summary"] = ""
    chat["summary_upto"] = 0
    chat["summary_anchor"] = ""
    chat["updated"] = time.time()
    data["active_chat"] = chat_id
    _write_store(owner, data, key)
    return _chat_view(chat, chat_id)


@_store_locked
def _delete_chat(owner: str, chat_id: str, key: str = "") -> bool:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    kept = [c for c in convs if c.get("id") != chat_id]
    if len(kept) == len(convs):
        return False
    data["conversations"] = kept
    _remember_deleted(data, [chat_id])
    if data.get("active_chat") == chat_id:
        data["active_chat"] = kept[0]["id"] if kept else None
    _write_store(owner, data, key)
    return True


@router.get("/api/assistant/chats")
async def list_chats(request: Request):
    return _list_chats(_owner(request), _store_key(request))


@router.get("/api/assistant/sessions/search")
async def search_sessions(request: Request, q: str = "", limit: int = 20):
    owner = _owner(request)
    return {"query": q,
            "results": _search_sessions(owner, _store_key(request), q, limit)}


class ChatCreateIn(pydantic.BaseModel):
    title: str = ""


@router.post("/api/assistant/chats")
async def create_chat(k: ChatCreateIn, request: Request):
    owner = _owner(request)
    chat = _create_chat(owner, k.title, _store_key(request))
    assistant_events.publish(owner, {
        "type": "chats", "action": "created",
        "chat_id": chat.get("id") or "",
        "chat": _chat_list_item(chat, chat.get("id") or ""),
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_created",
                           {"chat_id": chat.get("id") or ""})
    await automation.fire_event(owner, "chat_created",
                                {"chat_id": chat.get("id") or ""})
    return chat


class ChatsDeleteIn(pydantic.BaseModel):
    ids: list[str] = []


@router.post("/api/assistant/chats/bulk-delete")
async def delete_chats_bulk(k: ChatsDeleteIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    removed = _delete_chats(owner, k.ids[:500], key)
    for cid in removed:
        assistant_agents.purge_chat(owner, cid)
        _purge_chat_records(owner, key, cid)
        _desktop_session_event(owner, "chat_deleted", {"chat_id": cid})
    assistant_events.publish(owner, {
        "type": "chats", "action": "deleted", "chat_ids": removed,
        "client_id": assistant_events.client_id(request)})
    return {"ok": True, "deleted": removed, "chats": _list_chats(owner, key)}


class RevertIn(pydantic.BaseModel):
    index: int = 0


@router.post("/api/assistant/chats/{chat_id}/revert")
async def revert_chat(chat_id: str, k: RevertIn, request: Request):
    """Keep messages before `index` (session revert to a turn boundary)."""
    owner = _owner(request)
    key = _store_key(request)
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        raise HTTPException(404, "chat not found")
    msgs = chat.get("messages") or []
    keep = max(0, min(len(msgs), int(k.index or 0)))
    chat["messages"] = msgs[:keep]
    chat["summary"] = ""
    chat["summary_upto"] = 0
    chat["summary_anchor"] = ""
    chat["updated"] = time.time()
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": chat_id,
        "chat": _chat_list_item(chat, chat_id),
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_archived",
                           {"chat_id": chat_id,
                            "archived": bool(k.archived)})
    return _chat_view(chat, chat_id)


@router.get("/api/assistant/chats/stats")
async def chat_stats(request: Request):
    data = _read_store(_owner(request), _store_key(request))
    convs = data.get("conversations") or []
    return {"chats": len(convs),
            "archived": sum(1 for c in convs if c.get("archived")),
            "messages": sum(len(c.get("messages") or []) for c in convs)}


@router.get("/api/assistant/chats/{chat_id}/export")
async def export_chat(chat_id: str, request: Request):
    chat = _get_chat(_owner(request), chat_id, _store_key(request),
                     wire=False)
    if chat is None:
        raise HTTPException(404, "chat not found")
    return {"version": 1, "title": chat.get("title") or "New chat",
            "messages": chat.get("messages") or [],
            "pinned_docs": chat.get("pinned_docs") or []}


class ForkIn(pydantic.BaseModel):
    index: int | None = None


@router.post("/api/assistant/chats/{chat_id}/fork")
async def fork_chat(chat_id: str, k: ForkIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    data = _read_store(owner, key)
    src = _find_chat(data, chat_id)
    if src is None:
        raise HTTPException(404, "chat not found")
    msgs = list(src.get("messages") or [])
    if k.index is not None:
        msgs = msgs[:max(0, min(len(msgs), int(k.index)))]
    now = time.time()
    cid = secrets.token_hex(8)
    chat = {"id": cid, "title": ("Fork: " + (src.get("title") or "chat"))[:120],
            "messages": msgs, "pinned_docs": list(src.get("pinned_docs") or []),
            "created": now, "updated": now}
    data.setdefault("conversations", [])[:0] = [chat]
    data["active_chat"] = cid
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "created", "chat_id": cid,
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_forked",
                           {"chat_id": cid, "source": chat_id})
    return _chat_view(chat, cid)


class ImportChatIn(pydantic.BaseModel):
    version: int = 1
    title: str = "Imported chat"
    messages: list = []
    pinned_docs: list = []


@router.post("/api/assistant/chats/import")
async def import_chat(k: ImportChatIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    msgs = _clean_messages(k.messages)
    data = _read_store(owner, key)
    now = time.time()
    cid = secrets.token_hex(8)
    chat = {"id": cid, "title": str(k.title or "Imported chat")[:120],
            "messages": msgs,
            "pinned_docs": [str(x)[:200] for x in (k.pinned_docs or [])][:100],
            "created": now, "updated": now}
    data.setdefault("conversations", [])[:0] = [chat]
    data["active_chat"] = cid
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "created", "chat_id": cid,
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_imported", {"chat_id": cid})
    return _chat_view(chat, cid)


class ArchiveIn(pydantic.BaseModel):
    archived: bool = True


@router.post("/api/assistant/chats/{chat_id}/archive")
async def archive_chat(chat_id: str, k: ArchiveIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        raise HTTPException(404, "chat not found")
    chat["archived"] = bool(k.archived)
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": chat_id,
        "client_id": assistant_events.client_id(request)})
    return _chat_view(chat, chat_id)


@router.get("/api/assistant/chats/{chat_id}")
async def get_chat(chat_id: str, request: Request, full: int = 0):
    chat = _get_chat(_owner(request), chat_id, _store_key(request),
                     wire=not full)
    if chat is None:
        raise HTTPException(404, "chat not found")
    return _json_maybe_gzip(chat, request)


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


@router.post("/api/assistant/chats/{chat_id}/model")
async def set_chat_model(chat_id: str, k: ChatModelIn, request: Request):
    """Pin a model to one chat (overrides the default chat model).

    Continue mode still picks the model itself while it is on; clients
    ignore the override then.
    """
    owner = _owner(request)
    key = _store_key(request)
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        raise HTTPException(404, "chat not found")
    mid = str(k.model or "").strip()[:200]
    if mid:
        chat["model_override"] = mid
    else:
        chat.pop("model_override", None)
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": chat_id,
        "client_id": assistant_events.client_id(request)})
    return {"ok": True, "model_override": mid}


@router.post("/api/assistant/chats/{chat_id}/workspace")
async def set_chat_workspace(chat_id: str, k: WorkspaceIn, request: Request):
    """Set ONLY the workspace (never touches the transcript)."""
    owner = _owner(request)
    key = _store_key(request)
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        raise HTTPException(404, "chat not found")
    chat["workspace"] = _clean_workspace(k.workspace)
    if k.harness_id is not None:
        chat["harness_id"] = _clean_harness_id(k.harness_id)
    chat["updated"] = time.time()
    _write_store(owner, data, key)
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": chat_id,
        "client_id": assistant_events.client_id(request)})
    return _chat_view(chat, chat_id)


@router.post("/api/assistant/chats/{chat_id}")
async def save_chat(chat_id: str, k: ChatSaveIn, request: Request):
    owner = _owner(request)
    chat = _save_chat(owner, chat_id, k.messages, k.title,
                      k.pinned_docs, _store_key(request),
                      workspace=k.workspace, harness_id=k.harness_id,
                      agent_profile=k.agent_profile)
    if chat is None:
        raise HTTPException(404, "chat not found")
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": chat_id,
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_saved", {"chat_id": chat_id})
    await automation.fire_event(owner, "chat_saved", {"chat_id": chat_id})
    return chat


@router.post("/api/assistant/chats/{chat_id}/clear")
async def clear_chat(chat_id: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    chat = _clear_chat(owner, chat_id, key)
    if chat is None:
        raise HTTPException(404, "chat not found")
    assistant_agents.purge_chat(owner, chat_id)
    _purge_chat_records(owner, key, chat_id)
    assistant_events.publish(owner, {
        "type": "chats", "action": "cleared", "chat_id": chat_id,
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_cleared", {"chat_id": chat_id})
    return chat


@router.delete("/api/assistant/chats/{chat_id}")
async def delete_chat(chat_id: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    ok = _delete_chat(owner, chat_id, key)
    if not ok:
        raise HTTPException(404, "chat not found")
    # Kill the live ACP turn for this chat so it cannot keep streaming or
    # send a late final event into a deleted conversation.
    try:
        turn = _ACTIVE_CHAT_TURNS.pop((owner, str(chat_id)), None)
        if turn:
            try:
                turn["task"].cancel()
            except Exception:
                pass
            try:
                await turn["acp"].cancel(turn.get("sid") or "")
            except Exception:
                pass
            try:
                await _local_acp_close(turn.get("entry"))
            except Exception:
                pass
            try:
                _LOCAL_ACP.pop((owner, turn.get("session_key") or chat_id), None)
            except Exception:
                pass
    except Exception:
        pass
    assistant_agents.purge_chat(owner, chat_id)
    _purge_chat_records(owner, key, chat_id)
    assistant_events.publish(owner, {
        "type": "chats", "action": "deleted", "chat_id": chat_id,
        "chat_ids": [chat_id],
        "client_id": assistant_events.client_id(request)})
    _desktop_session_event(owner, "chat_deleted", {"chat_id": chat_id})
    await automation.fire_event(owner, "chat_deleted", {"chat_id": chat_id})
    return {"ok": True, "chats": _list_chats(owner, key)}


class TerminalTargetIn(pydantic.BaseModel):
    target: str = "sandbox"


@router.post("/api/assistant/terminal-target")
async def set_terminal_target(k: TerminalTargetIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    target = str(k.target or "").strip()
    if target not in ("sandbox", "farm", "companion"):
        raise HTTPException(400, "invalid terminal target")
    if target == "farm" and not _control_identity():
        raise HTTPException(403, "farm native terminal is admin-only")
    settings = _load_settings(owner, key)
    settings["terminal_target"] = target
    _save_settings(owner, settings, key)
    _invalidate_config_cache(owner)
    return {"ok": True, "target": target}


@router.get("/api/assistant/notifications")
async def assistant_notifications_list(request: Request):
    import assistant_notifications
    return {"notifications": assistant_notifications.list_for(_owner(request))}


@router.get("/api/assistant/notifications/count")
async def assistant_notifications_count(request: Request):
    import assistant_notifications
    return {"count": assistant_notifications.count(_owner(request))}


@router.delete("/api/assistant/notifications")
async def assistant_notifications_clear(request: Request):
    import assistant_notifications
    assistant_notifications.clear(_owner(request))
    return {"ok": True}


@router.delete("/api/assistant/notifications/{note_id}")
async def assistant_notifications_remove(note_id: str, request: Request):
    import assistant_notifications
    if not assistant_notifications.remove(_owner(request), note_id):
        raise HTTPException(404, "notification not found")
    return {"ok": True}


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


async def _automation_payload(k: AutomationIn, request: Request) -> dict:
    data = k.model_dump()
    deliver = str(data.get("deliver") or "inbox").strip().lower()
    if deliver not in ("inbox", "chat", "ask"):
        deliver = "inbox"
    data["deliver"] = deliver
    if deliver == "chat" and not str(data.get("chat_id") or "").strip():
        try:
            from farm_addons import aggregator as _agg
            data["chat_id"] = _agg._mcp_chat() or ""
        except Exception:
            pass
    if (data.get("target") in ("companion", "sandbox") and
            str(data.get("prompt") or "").strip() and
            not str(data.get("command") or "").strip()):
        data["target"] = "agent"
    if data.get("target") in ("agent", "companion"):
        owner = _owner(request)
        sel = companion_harness.selected(owner)
        if sel and sel != "none":
            if not str(data.get("harness_id") or "").strip():
                data["harness_id"] = sel
            if not str(data.get("workspace") or "").strip():
                data["workspace"] = companion_harness.workspace(owner, sel)
    if data.get("target") == "agent":
        # Agent runs are not timed; timeout is for sandbox/companion commands.
        data["timeout"] = 0
        if not str(data.get("prompt") or "").strip():
            data["prompt"] = str(data.get("name") or "Scheduled task")
        if not str(data.get("model") or "").strip():
            ctx = await run_in_threadpool(_context, request)
            chat = ctx.get("chat") or []
            if chat:
                data["model"] = str(chat[0])
        if not data.get("model"):
            raise HTTPException(400, "no chat model available for agent automation")
    return data


async def _handle_automation_tool(tool: str, args: dict, request: Request,
                                   current_model: str = "") -> str:
    owner = _owner(request)
    key = (access.request_token_from_scope(request.scope)
           or access.request_key(request) or "").strip()
    if not key:
        return "[error] an API-key identity is required for automations"
    if tool == "automation_list":
        return json.dumps({"jobs": [_automation_public(j)
                                    for j in automation.list_jobs(owner)]},
                          indent=2)[:12000]
    if tool == "automation_run":
        job_id = str(args.get("id") or "")
        res = automation.start_now(owner, job_id)
        return json.dumps(res, default=str)[:12000]
    if tool == "automation_delete":
        ok = automation.delete_job(owner, str(args.get("id") or ""))
        return "deleted" if ok else "[error] automation not found"
    if tool == "automation_toggle":
        jid = str(args.get("id") or "")
        job = automation.get_job(owner, jid)
        if not job:
            return "[error] automation not found"
        out = automation.set_enabled(owner, jid, not bool(job["enabled"]))
        return json.dumps(_automation_public(out), indent=2)
    if tool == "automation_create":
        try:
            args = dict(args)
            # The model that created this automation should run it, unless it
            # explicitly named a different model.
            if not str(args.get("model") or "").strip() and current_model:
                args["model"] = current_model
            if "target" not in args:
                sel = companion_harness.selected(owner)
                args["target"] = "companion" if sel and sel != "none" else "sandbox"
            k = AutomationIn(**{key: args[key] for key in args
                                if key in AutomationIn.model_fields})
            if k.target == "companion" and not companion_harness.connected(owner):
                return "[error] connect a companion before scheduling companion jobs"
            if k.target != "agent" and not k.command.strip():
                return ("[error] terminal automations need a command; "
                        "for a prompt-only job use target=agent with prompt+model")
            data = await _automation_payload(k, request)
            data.update({"owner": owner,
                         "key_enc": secrets_vault.encrypt_value(key),
                         "base": str(request.base_url).rstrip("/"),
                         "user": _login_name(request)})
            job = automation.save_job(owner, data)
            return json.dumps(_automation_public(job), indent=2)[:12000]
        except Exception as e:
            return "[error] " + str(e)
    return "[error] unknown automation tool"


async def _memory_route_fallback(query: str, available: list, model: str,
                             request: Request) -> dict:
    """Small real-model fallback for ambiguous memory routing.

    The Qwen chat template is called with thinking disabled. Laya/SystemOne
    itself is non-autoregressive and has no thinking phase.
    """
    if not model or not available:
        return {}
    prompt = (
        "Choose exactly one memory lane for this request. Return JSON only: "
        '{"lane":"brain|notes|code","confidence":0.0}. '
        "brain=personal facts/preferences; notes=docs/research/todos/admin; "
        "code=the active git codebase.\nRequest: " + str(query or "")[:4000])
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content":
             "You are a memory router. Output JSON only. No prose."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0, "max_tokens": 80, "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=5.0, read=10.0,
                                      write=10.0, pool=5.0)) as client:
            r = await client.post(_gateway_url("/v1/chat/completions"),
                                  json=body, headers=_gateway_headers(request))
        if r.status_code != 200:
            return {}
        data = r.json() if isinstance(r.json(), dict) else {}
        content = str((((data.get("choices") or [{}])[0].get("message") or {})
                       .get("content") or "")).strip()
        if "```" in content:
            content = content.split("```", 2)[1]
            if content.startswith("json"):
                content = content[4:]
        parsed = json.loads(content.strip())
        lane = str(parsed.get("lane") or "").strip()
        if lane not in available:
            return {}
        try:
            confidence = float(parsed.get("confidence") or 0.6)
        except (TypeError, ValueError):
            confidence = 0.6
        return {"choice": lane, "confidence": max(0.0, min(1.0, confidence)),
                "source": "fallback-model-no-thinking"}
    except Exception:
        return {}


async def _handle_decision_tool(args: dict, model: str, request: Request) -> str:
    state = str(args.get("state") or "").strip()
    question = str(args.get("question") or "").strip()
    raw_opts = args.get("options")
    if isinstance(raw_opts, dict):
        options = [str(k) for k in raw_opts.keys()]
    elif isinstance(raw_opts, list):
        options = [str(x) for x in raw_opts if str(x).strip()]
    else:
        options = []
    if not state or not question or len(options) < 2:
        return ("[error] ask_decision needs state, question, and at least two "
                "options; fall back to your own reasoning")
    options = options[:8]
    # Laya/TypeSafe uses the dedicated /v1/systemone route, not chat
    # completions. This mirrors the Decision test tab: the gateway carries
    # key scoping + usage accounting; llama-swap routes by the body model.
    questions = {"route": {
        "type": "choice", "instructions": question,
        "criteria": {opt: None for opt in options}}}
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=7200.0,
                                      write=60.0, pool=60.0)) as client:
            r = await client.post(
                _gateway_url("/v1/systemone"),
                json={"model": model, "state": state, "questions": questions},
                headers=_gateway_headers(request))
        if r.status_code != 200:
            return ("[error] decision model HTTP " + str(r.status_code) +
                    "; fall back to your own reasoning")
        data = r.json()
    except Exception as e:  # noqa: BLE001
        return "[error] decision model failed: " + str(e) + "; fall back to your own reasoning"
    ans = ((data.get("answers") or {}).get("route")
           or (data.get("answers") or {}).get("decision") or {})
    if not isinstance(ans, dict):
        return "[error] decision model returned no answer; fall back to your own reasoning"
    probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
    top = sorted(((str(k), float(v)) for k, v in probs.items()
                  if isinstance(v, (int, float))),
                 key=lambda kv: kv[1], reverse=True)[:8]
    try:
        confidence = float(ans.get("confidence") or 0.0)
    except Exception:
        confidence = 0.0
    out = {
        "choice": ans.get("choice"),
        "confidence": round(confidence, 4),
        "probabilities": {k: round(v, 4) for k, v in top},
        "inconclusive": confidence < 0.5,
        "guidance": ("Decision is uncertain; fall back to the active chat/"
                     "automation model." if confidence < 0.5 else
                     "Use this as the first-pass result unless an explicit "
                     "user instruction says otherwise."),
    }
    return json.dumps(out, ensure_ascii=False)[:12000]


def _automation_public(j: dict) -> dict:
    out = {k: v for k, v in j.items() if k not in ("key_enc",)}
    try:
        out["running"] = automation.is_running(j.get("id"))
    except Exception:
        out["running"] = False
    return out


@router.get("/api/assistant/automations")
async def list_automations(request: Request):
    return {"jobs": [_automation_public(j)
                     for j in automation.list_jobs(_owner(request))]}


@router.post("/api/assistant/automations")
async def create_automation(k: AutomationIn, request: Request):
    owner = _owner(request)
    key = (access.request_token_from_scope(request.scope)
           or access.request_key(request) or "").strip()
    if not key:
        raise HTTPException(400, "an API-key identity is required for automations")
    if k.target == "companion" and not companion_harness.connected(owner):
        raise HTTPException(400, "connect a companion before scheduling companion jobs")
    if k.target != "agent" and not k.command.strip():
        raise HTTPException(400, "terminal automations need a command; "
                            "for a prompt-only job use target=agent")
    data = await _automation_payload(k, request)
    data.update({
        "owner": owner,
        "key_enc": secrets_vault.encrypt_value(key),
        "base": str(request.base_url).rstrip("/"),
        "user": _login_name(request),
    })
    try:
        job = automation.save_job(owner, data)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "job": _automation_public(job)}


@router.patch("/api/assistant/automations/{job_id}")
async def update_automation(job_id: str, k: AutomationIn, request: Request):
    owner = _owner(request)
    if not automation.get_job(owner, job_id):
        raise HTTPException(404, "automation not found")
    if k.target == "companion" and not companion_harness.connected(owner):
        raise HTTPException(400, "connect a companion before scheduling companion jobs")
    if k.target != "agent" and not k.command.strip():
        raise HTTPException(400, "terminal automations need a command")
    data = await _automation_payload(k, request)
    try:
        job = automation.save_job(owner, data, job_id)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "job": _automation_public(job)}


@router.delete("/api/assistant/automations/{job_id}")
async def delete_automation(job_id: str, request: Request):
    if not automation.delete_job(_owner(request), job_id):
        raise HTTPException(404, "automation not found")
    return {"ok": True}


@router.post("/api/assistant/automations/{job_id}/toggle")
async def toggle_automation(job_id: str, request: Request):
    job = automation.get_job(_owner(request), job_id)
    if not job:
        raise HTTPException(404, "automation not found")
    out = automation.set_enabled(_owner(request), job_id, not bool(job["enabled"]))
    return {"ok": True, "job": _automation_public(out)}


@router.get("/api/assistant/automations/{job_id}/runs")
async def automation_runs(job_id: str, request: Request, limit: int = 50):
    owner = _owner(request)
    if not automation.get_job(owner, job_id):
        raise HTTPException(404, "automation not found")
    return {"runs": automation.list_runs(owner, job_id, limit)}


@router.get("/api/assistant/automations/{job_id}/live")
async def automation_live(job_id: str, request: Request):
    owner = _owner(request)
    if not automation.get_job(owner, job_id):
        raise HTTPException(404, "automation not found")
    return automation.live_state(job_id)


@router.post("/api/assistant/automations/{job_id}/run")
async def run_automation(job_id: str, request: Request):
    # Detached from this request: closing/stopping a chat must not kill it.
    res = automation.start_now(_owner(request), job_id)
    if not res.get("ok"):
        raise HTTPException(400, str(res.get("error") or "run failed"))
    return res


@router.get("/api/assistant/history")
async def get_history(request: Request):
    return {"messages": _load_history(_owner(request), _store_key(request))}


class HistoryIn(pydantic.BaseModel):
    messages: list = []


@router.post("/api/assistant/history")
async def put_history(k: HistoryIn, request: Request):
    owner = _owner(request)
    _save_history(owner, k.messages, _store_key(request))
    assistant_events.publish(owner, {
        "type": "chats", "action": "saved", "chat_id": "",
        "client_id": assistant_events.client_id(request)})
    return {"ok": True}


@router.delete("/api/assistant/history")
async def clear_history(request: Request):
    owner = _owner(request)
    _save_history(owner, [], _store_key(request))
    assistant_events.publish(owner, {
        "type": "chats", "action": "cleared", "chat_id": "",
        "client_id": assistant_events.client_id(request)})
    return {"ok": True}


class SettingsIn(pydantic.BaseModel):
    settings: dict = {}
    client_id: str = ""


@router.get("/api/assistant/settings")
async def get_assistant_settings(request: Request):
    return {"settings": _load_settings(_owner(request), _store_key(request))}


@router.get("/api/assistant/settings/stream")
async def assistant_settings_stream(request: Request):
    owner = _owner(request)

    async def gen():
        q = _settings_subscribe(owner)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield "data: " + json.dumps(msg) + "\n\n"
        finally:
            _settings_unsubscribe(owner, q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.post("/api/assistant/settings")
async def put_assistant_settings(k: SettingsIn, request: Request):
    owner = _owner(request)
    store_key = _store_key(request)
    _save_settings(owner, k.settings or {}, store_key)
    _settings_publish(owner, _load_settings(owner, store_key),
                      str(k.client_id or ""))
    return {"ok": True}


class ProfileIn(pydantic.BaseModel):
    profile: dict = {}


@router.get("/api/assistant/agent-profiles")
async def list_agent_profiles(request: Request, custom: bool = False):
    owner = _owner(request)
    key = _store_key(request)
    if custom:
        vals = _load_agent_profiles(owner, key)
        allow = _agents_allow(key)
        if allow is not None:
            vals = [p for p in vals
                    if str(p.get("id") or "") in allow]
        try:
            if not access.gate_open():
                models = access.view_allow()
                if models is not None:
                    vals = [p for p in vals
                            if not str(p.get("model") or "").strip()
                            or str(p.get("model")) in models]
        except Exception:
            pass
        return {"profiles": vals}
    return {"profiles": _agent_profiles(
        owner, key,
        include_team=(_control_identity() or _agents_addon_allowed(key)))}


@router.get("/api/assistant/agent-roles")
async def list_agent_roles(request: Request):
    """Canonical sub-agent role catalog owned by Farm Addons → Agents.

    Built-in team roles plus this key's custom roles. This is the single list
    that the Tools → Agents pane advertises and that spawn_agents / board cards
    resolve against; managing roles in Farm Addons changes exactly this set.
    Agent *profiles* (`/agent-profiles`, including Build/Plan/Explore/Review)
    remain a separate concept for the chat/desktop agent.
    """
    key = _store_key(request)
    roles = []
    try:
        roles.extend(dict(p, builtin=True) for p
                     in assistant_team.team_profiles())
    except Exception:
        pass
    try:
        from farm_addons import agents as agent_store
        rec = access.key_record(key) if key else None
        admin = bool((rec or {}).get("admin")) or bool(access.is_admin(None))
        if _agents_addon_allowed(key):
            roles.extend(dict(p, custom=True) for p
                         in agent_store.list_agents(key, admin=admin))
    except Exception:
        pass
    allow = _agents_allow(key)
    if allow is not None:
        roles = [p for p in roles if str(p.get("id") or "") in allow]
    seen, out = set(), []
    for p in roles:
        pid = str(p.get("id") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        out.append(p)
    return {"roles": out}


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


@router.get("/api/assistant/harness-backends")
async def get_harness_backends(request: Request):
    owner = _owner(request)
    key = _store_key(request)
    return await _harness_backend_status(owner, key, _load_settings(owner, key))


class HarnessBackendSelectIn(pydantic.BaseModel):
    definition: str = ""


@router.get("/api/assistant/harness-backends/models")
async def harness_backend_models(request: Request, definition: str = "",
                                  force: bool = False):
    did = str(definition or "").strip()
    if not did:
        raise HTTPException(400, "definition required")
    try:
        return await harness_local.probe_models(did, force=force)
    except Exception:
        return {"models": [], "current": ""}


@router.post("/api/assistant/harness-backends/select")
async def select_harness_backend(k: HarnessBackendSelectIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    settings = _load_settings(owner, key)
    status = await _harness_backend_status(owner, key, settings)
    did = str(k.definition or "").strip()
    valid = {d.get("id") for d in status.get("definitions") or []}
    if did not in valid:
        raise HTTPException(400, "backend not available for this account")
    settings["harness_backend"] = did
    _save_settings(owner, settings, key)
    return {"ok": True, "default": did}


@router.post("/api/assistant/agent-profiles")
async def save_agent_profile(k: ProfileIn, request: Request):
    p = dict(k.profile or {})
    pid = str(p.get("id") or "").strip()[:80]
    if not pid:
        raise HTTPException(400, "agent id is required")
    p["id"] = pid
    p["name"] = str(p.get("name") or pid)[:120]
    p["permissions"] = p.get("permissions") if isinstance(
        p.get("permissions"), list) else []
    owner = _owner(request)
    key = _store_key(request)
    vals = _load_agent_profiles(owner, key)
    vals = [v for v in vals if str(v.get("id")) != pid]
    vals.append(p)
    _save_agent_profiles(owner, key, vals)
    return {"ok": True, "profiles": _agent_profiles(owner, key)}


@router.delete("/api/assistant/agent-profiles/{agent_id}")
async def delete_agent_profile(agent_id: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    vals = [v for v in _load_agent_profiles(owner, key)
            if str(v.get("id")) != agent_id]
    _save_agent_profiles(owner, key, vals)
    return {"ok": True, "profiles": _agent_profiles(owner, key)}


class AgentProfilesBulkIn(pydantic.BaseModel):
    profiles: list = []


@router.put("/api/assistant/agent-profiles")
async def replace_agent_profiles(k: AgentProfilesBulkIn, request: Request):
    vals = []
    for p in (k.profiles or []):
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()[:80]
        if not pid:
            continue
        p = dict(p)
        p["id"] = pid
        p["name"] = str(p.get("name") or pid)[:120]
        p["permissions"] = p.get("permissions") if isinstance(
            p.get("permissions"), list) else []
        vals.append(p)
    _save_agent_profiles(_owner(request), _store_key(request), vals)
    return {"ok": True}


class CommandIn(pydantic.BaseModel):
    command: dict = {}


@router.get("/api/assistant/commands")
async def list_commands(request: Request, custom: bool = False):
    owner = _owner(request)
    key = _store_key(request)
    if custom:
        return {"commands": _load_commands(owner, key)}
    rows = _commands(owner, key)
    # Installed prompt templates appear as slash options. They are expanded
    # only when the user actually sends /<slug>; prompt bodies are never
    # injected into ordinary chat turns.
    try:
        ctx = await run_in_threadpool(_context, request)
        sel = _load_settings(owner, key).get("prompts")
        prompts_rows = _prompt_commands(ctx, sel if isinstance(sel, list) else None)
        rows = rows + [{"name": p["name"], "description": p.get("description") or "",
                        "prompt_slug": p.get("prompt_slug") or ""}
                       for p in prompts_rows]
    except Exception:
        pass
    return {"commands": rows}


@router.post("/api/assistant/commands")
async def save_command(k: CommandIn, request: Request):
    c = dict(k.command or {})
    name = str(c.get("name") or "").strip().lstrip("/")[:80]
    if not name or not str(c.get("template") or "").strip():
        raise HTTPException(400, "command name and template are required")
    c["name"] = name
    c["template"] = str(c["template"])[:8000]
    owner = _owner(request)
    key = _store_key(request)
    vals = _load_commands(owner, key)
    vals = [v for v in vals if str(v.get("name")) != name]
    vals.append(c)
    _save_commands(owner, key, vals)
    return {"ok": True, "commands": _commands(owner, key)}


@router.delete("/api/assistant/commands/{name}")
async def delete_command(name: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    vals = [v for v in _load_commands(owner, key)
            if str(v.get("name")) != name]
    _save_commands(owner, key, vals)
    return {"ok": True, "commands": _commands(owner, key)}


@router.get("/api/assistant/permissions")
async def get_assistant_permissions(request: Request):
    return {"rules": _load_permissions(_owner(request), _store_key(request))}


@router.delete("/api/assistant/permissions")
async def clear_assistant_permissions(request: Request):
    _save_permissions(_owner(request), _store_key(request), [])
    return {"ok": True}


class ProvidersIn(pydantic.BaseModel):
    providers: list = []


@router.get("/api/assistant/providers")
async def list_assistant_providers(request: Request):
    return {"providers": _public_providers(_owner(request),
                                           _store_key(request))}


@router.get("/api/assistant/providers/catalog")
async def assistant_provider_catalog(request: Request):
    return {"providers": _PROVIDER_CATALOG}


@router.put("/api/assistant/providers")
async def put_assistant_providers(k: ProvidersIn, request: Request):
    for p in (k.providers or []):
        why = isinstance(p, dict) and not _is_bridge(p.get("base_url")) and await run_in_threadpool(
            _provider_target_refused, p.get("base_url"), _store_key(request))
        if why:
            raise HTTPException(400, f"{p.get('name') or p.get('id') or 'provider'}: {why}")
    _save_providers(_owner(request), _store_key(request), k.providers or [])
    return {"ok": True,
            "providers": _public_providers(_owner(request),
                                           _store_key(request))}


class ProviderDiscoverIn(pydantic.BaseModel):
    base_url: str = ""
    api_key: str = ""


@router.post("/api/assistant/providers/discover")
async def discover_assistant_provider(k: ProviderDiscoverIn, request: Request):
    """Discover model IDs from OpenAI-compatible bases, LiteLLM proxies,
    OpenRouter, DeepSeek, Qwen/DashScope, Gemini OpenAI mode, or Claude."""
    base = str(k.base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(400, "base_url must be http(s)")
    why = await run_in_threadpool(_provider_target_refused, base, _store_key(request))
    if why:
        raise HTTPException(400, why)
    key = str(k.api_key or "").strip()
    headers = {"accept": "application/json"}
    if key:
        headers["authorization"] = "Bearer " + key
        headers["x-api-key"] = key
    from urllib.parse import urlsplit as _urlsplit
    _host = (_urlsplit(base).hostname or "").lower()
    if _host == "anthropic.com" or _host.endswith(".anthropic.com"):
        headers["anthropic-version"] = "2023-06-01"
    errors = []
    # a non-admin's discovery runs from the farm: the transport error text
    # (refused / timed out / reset) would make it a LAN port scanner, so they
    # see only that it could not connect
    _rec = access.key_record(_store_key(request)) if _store_key(request) else None
    _detail = (not _store_key(request)) or bool(_rec and _rec.get("admin"))
    async with httpx.AsyncClient(timeout=15.0) as client:
        for url in _openai_models_urls(base):
            try:
                r = await client.get(url, headers=headers)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{url}: {e}" if _detail else f"{url}: could not connect")
                continue
            if r.status_code != 200:
                errors.append(f"{url}: HTTP {r.status_code}")
                continue
            try:
                body = r.json()
            except Exception:
                errors.append(f"{url}: invalid JSON")
                continue
            rows = body.get("data") if isinstance(body, dict) else None
            if rows is None and isinstance(body, dict):
                rows = body.get("models")
            if not isinstance(rows, list):
                rows = []
            models, details = [], []
            for row in rows:
                if isinstance(row, str):
                    mid, ctx = row, None
                elif isinstance(row, dict):
                    mid = str(row.get("id") or row.get("name")
                              or row.get("model") or "")
                    ctx = (row.get("context_length") or row.get("context_window")
                           or row.get("max_context_length") or row.get("context")
                           or (row.get("top_provider") or {}).get("context_length")
                           or (row.get("meta") or {}).get("context")
                           or (row.get("meta") or {}).get("context_length"))
                else:
                    mid, ctx = "", None
                if mid and mid not in models:
                    models.append(mid)
                    d = {"id": mid}
                    try:
                        if ctx:
                            d["context"] = max(1024, min(1048576, int(ctx)))
                    except (TypeError, ValueError):
                        pass
                    details.append(d)
            if models:
                return {"ok": True, "base_url": base, "models": models,
                        "model_details": details, "source": url}
    raise HTTPException(502, "model discovery failed: " + "; ".join(errors[:4]))


class CloudModelsIn(pydantic.BaseModel):
    api_key: str = ""
    concurrency: int | None = None


@router.post("/api/assistant/cloud/models")
async def assistant_cloud_models(k: CloudModelsIn, request: Request):
    """Admin: validate the Ollama Cloud key, store it in the vault, cache models.

    Cloud models are only offered in the Assistant/companion chat and are
    granted per user through the normal access-key model grants.
    """
    if not _control_identity():
        raise HTTPException(404, "not found")
    owner = _owner(request)
    _migrate_legacy_cloud(owner)
    api_key = str(k.api_key or "").strip()
    if not api_key:
        api_key = secrets_vault.get_ollama_api_key(owner)
    if not api_key:
        raise HTTPException(400, "Ollama Cloud API key is required")
    url = OLLAMA_CLOUD_BASE + "/api/tags"
    try:
        timeout = httpx.Timeout(20.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(
                url, headers={"Authorization": f"Bearer {api_key}"})
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Could not reach Ollama Cloud: {e}")
    if r.status_code == 401:
        raise HTTPException(400, "Ollama Cloud rejected that API key")
    if r.status_code != 200:
        raise HTTPException(
            502, f"Ollama Cloud returned HTTP {r.status_code}")
    try:
        data = r.json()
    except Exception:
        raise HTTPException(502, "Ollama Cloud returned invalid JSON")
    meta, models = [], []
    for m in (data.get("models") or []):
        if not isinstance(m, dict):
            continue
        name = str(m.get("name") or m.get("model") or "").strip()
        if not name or name in models:
            continue
        models.append(name)
        meta.append({"name": name,
                     "capabilities": [str(x) for x in
                                      (m.get("capabilities") or [])]})
    secrets_vault.set_ollama_api_key(api_key, owner)
    _save_cloud_models(meta, owner)
    _invalidate_config_cache()
    asyncio.create_task(_refresh_cloud_contexts(models, owner))
    if k.concurrency is not None:
        _save_cloud_concurrency(k.concurrency)
    _CLOUD_STATUS.update(ts=0.0, data={})
    _alog("cloud_models user=%s models=%d vision=%d",
          _login_name(request), len(models),
          sum(1 for m in meta if "vision" in m["capabilities"]))
    return {"ok": True, "models": models,
            "vision": [m["name"] for m in meta
                       if "vision" in m["capabilities"]],
            "key_set": True}


@router.delete("/api/assistant/cloud/models")
async def assistant_cloud_clear(request: Request):
    """Admin: remove the Ollama Cloud key and cached model list."""
    if not _control_identity():
        raise HTTPException(404, "not found")
    owner = _owner(request)
    secrets_vault.set_ollama_api_key("", owner)
    _save_cloud_models([], owner)
    if _control_identity():
        secrets_vault.set_ollama_api_key("", "")
        _save_cloud_models([], "")
    _CLOUD_STATUS.update(ts=0.0, data={})
    return {"ok": True, "key_set": False}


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


async def _cloud_status_data(owner: str, *, force: bool = False) -> dict:
    _migrate_legacy_cloud(owner)
    api_key = secrets_vault.get_ollama_api_key(owner)
    if not api_key:
        return {"configured": False}
    now = time.time()
    if (not force and (now - float(_CLOUD_STATUS.get("ts") or 0)
                      < _CLOUD_STATUS_TTL)):
        return _CLOUD_STATUS["data"]
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            bal, use = await asyncio.gather(
                client.get(OLLAMA_CLOUD_BASE + "/api/balance",
                           headers=headers),
                client.get(OLLAMA_CLOUD_BASE + "/api/usage",
                           params={"range": "24h"}, headers=headers),
                return_exceptions=True)
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": str(e)}
    if isinstance(bal, Exception) or isinstance(use, Exception):
        return {"configured": True,
                "error": str(bal if isinstance(bal, Exception) else use)}
    if bal.status_code == 401 or use.status_code == 401:
        return {"configured": True, "error": "Ollama Cloud rejected the key"}
    data = {"configured": True}
    try:
        data["balance"] = _cloud_balance_summary(bal.json())
    except Exception:
        data["balance"] = {}
    try:
        totals = (use.json() or {}).get("totals") or {}
        data["usage_24h"] = {
            "requests": totals.get("request_count"),
            "usd": totals.get("usage_usd"),
            "input_tokens": totals.get("input_tokens"),
            "output_tokens": totals.get("output_tokens"),
        }
    except Exception:
        data["usage_24h"] = {}
    _CLOUD_STATUS.update(ts=now, data=data)
    return data


@router.get("/api/assistant/cloud/status")
async def assistant_cloud_status(request: Request):
    """Admin: account balance + last-24h usage for the vault Ollama key.

    Cached for a minute because Ollama caps these endpoints at 10 req/min.
    """
    if not _control_identity():
        raise HTTPException(404, "not found")
    return await _cloud_status_data(_owner(request))


@router.get("/api/assistant/usage/summary")
async def assistant_usage_summary(request: Request, refresh: bool = False):
    owner = _owner(request)
    key = _store_key(request)
    rec = access.current_key_record() or {}
    name = (access.key_display_name() or access.session_user()
            or "console")
    admin = _control_identity()

    async def cloud():
        return await _cloud_status_data(owner, force=bool(refresh))

    return await usage_summary.build(
        owner, name, rec.get("limits") or {}, _load_providers(owner, key),
        include_cloud=admin, cloud_loader=cloud, force=bool(refresh))


# ---------------- capability config / context ----------------
def _ids(models) -> list:
    return [m.get("model_id") for m in (models or [])
            if isinstance(m, dict) and m.get("model_id")]


def _ids_with_variants(models) -> list:
    """Base ids plus every granted `mid--variant` id.

    Assistant dropdowns must offer variants the key is granted; the access
    filter already narrowed the embedded `variants` list to those.
    """
    out = []
    seen = set()
    for m in (models or []):
        if not isinstance(m, dict):
            continue
        mid = str(m.get("model_id") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
        for v in (m.get("variants") or []):
            if not isinstance(v, dict):
                continue
            lab = str(v.get("label") or "").strip()
            if not lab:
                continue
            vid = f"{mid}--{lab}"
            if vid not in seen:
                seen.add(vid)
                out.append(vid)
    return out


_STATUS_CACHE: dict = {}


def _cached_status(key: str, fn, ttl: float = 8.0):
    now = time.time()
    hit = _STATUS_CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _STATUS_CACHE[key] = (now, val)
    return val


def _memory_state():
    """Whether the memory stack (Qdrant) is usable right now."""
    try:
        s = qdrant.status()
        docker_ok = bool((s.get("docker") or {}).get("available"))
        c = s.get("container") or {}
        if not docker_ok:
            return False, "Docker is not installed"
        if not c.get("exists"):
            return False, "Qdrant is not installed"
        if not c.get("running"):
            return False, "Qdrant is stopped"
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, public_error(e, "Qdrant check failed")


def _prompts_context(request: Request) -> list:
    try:
        from farm_addons import prompts as prompt_store
        tok = (access.request_key(request)
               or access.request_token_from_scope(request.scope) or "").strip()
        if tok:
            rec = access.key_record(tok)
            allow = (prompt_store.scope_for_record(rec, tok)
                     if rec else set())
        else:
            allow = (None if (access.first_run() or access.is_admin(None))
                     else set())
        return [p for p in prompt_store.list_prompts()
                if allow is None or p.get("slug") in allow]
    except Exception:
        return []


def _context(request: Request) -> dict:
    owner = _owner(request)
    _migrate_legacy_cloud(owner)
    try:
        engine = engine_registry.get_engine()
        models = cfg.list_models()
        chat = _ids_with_variants(
            _access_filter_models(engine.filter_models(models)))
        vision = _ids_with_variants(
            _access_filter_models(engine.filter_vision_models(models)))
        audio = _ids_with_variants(
            _access_filter_models(engine.filter_audio_models(models)))
        tts = _ids_with_variants(
            _access_filter_models(engine.filter_tts_models(models)))
        emb = _ids_with_variants(
            _access_filter_models(engine.filter_embedding_models(models)))
        try:
            dec = _ids_with_variants(
                _access_filter_models(engine.filter_decision_models(models)))
        except Exception:
            dec = []
    except Exception:
        chat = vision = audio = tts = emb = dec = []
    exclude = set(audio) | set(emb) | set(dec)
    chat = [m for m in chat if m not in exclude]
    # Vision models are also chat-capable (text in, text out), so the Chat
    # picker must offer them too — but never an audio/embedding/decision model
    # that merely carries a projector.
    for vid in vision:
        if vid not in exclude and vid not in chat:
            chat.append(vid)

    try:
        _merge_provider_models(
            {"chat": chat}, _load_providers(_owner(request),
                                            _store_key(request)))
    except Exception:
        pass
    # Ollama Cloud models are admin-configured and granted per user exactly
    # like farm models. They are only exposed to the Assistant/companion
    # chat picker, never to other farm features.
    try:
        if secrets_vault.ollama_api_key_set(owner):
            for raw in _cloud_models_cached(owner):
                mid = "ollama:" + raw
                if mid not in chat:
                    chat.append(mid)
                if _cloud_supports(raw, "vision", owner) and mid not in vision:
                    vision.append(mid)
    except Exception:
        pass

    allow = None
    try:
        allow = skills_host.allowed_for_request(request)
    except Exception:
        # keyless console: admins see all skills; anonymous keys see none
        allow = None if access.is_admin(None) else set()
    sk = []
    for s in skills.list_skills():
        slug = s.get("slug")
        if allow is not None and slug not in allow:
            continue
        sk.append({"slug": slug, "name": s.get("name") or slug,
                   "description": (s.get("description") or "")[:300]})

    mcp = []
    try:
        for c in mcp_manager.connections_allowed():
            mcp.append({
                "namespace": c.namespace,
                "status": c.status,
                "instructions": str(getattr(c, "instructions", "") or "")[:8000],
                "prompts": [{"name": getattr(p, "name", ""),
                             "description": (getattr(p, "description", "") or "")[:300],
                             "arguments": [getattr(a, "name", "")
                                           for a in (getattr(p, "arguments", None) or [])]}
                            for p in (getattr(c, "prompts", None) or [])][:50],
                "tools": [{"name": getattr(t, "name", ""),
                           "description": (getattr(t, "description", "") or "")[:200],
                           "inputSchema": (_mcp_field(t, "inputSchema")
                                           or {"type": "object",
                                               "properties": {}})}
                          for t in (c.tools or [])],
            })
    except Exception:
        pass

    # The chat's collection picker offers only the caller's own collections,
    # admins included: chats never recall another person's memory.
    import memory_spaces
    qallow = memory_spaces.owned_collections(request)
    mem_available, mem_reason = _cached_status("memory", _memory_state, 8.0)
    user_coll = _user_collection(request)
    try:
        colls = qdrant.collections() if mem_available else []
    except Exception:
        colls = []
    if qallow is not None:
        colls = [c for c in colls if c in qallow or c == user_coll]
        granted = sorted(set(qallow) | {user_coll})
    else:
        granted = sorted(set(colls) | {user_coll})
    terminal_installed = False
    terminal_running = False
    try:
        tst = _cached_status("terminal", terminal.status, 8.0)
        tc = tst.get("container") or {}
        terminal_installed = bool(tc.get("exists"))
        terminal_running = bool(tc.get("running"))
    except Exception:
        pass
    try:
        pref = str(_load_settings(owner, _store_key(request)).get("desktop_harness") or "")
        if pref and not companion_harness.selected(owner):
            if any(h.get("id") == pref for h in
                   companion_harness.harnesses(owner, include_offline=True)):
                companion_harness.select(owner, pref)
    except Exception:
        pass
    return {"chat": chat, "vision": vision, "audio": audio, "tts": tts,
            "embedding": emb, "decision": dec,
            "skills": sk, "mcp": mcp, "collections": colls,
            "collections_granted": granted,
            "user_collection": user_coll,
            "memory_available": mem_available,
            "memory_reason": mem_reason,
            "memory_meta": addon_config.rag_collection_meta(),
            "terminal_installed": terminal_installed,
            "terminal_running": terminal_running,
            "cloud_admin": _control_identity(),
            "cloud_configured": secrets_vault.ollama_api_key_set(owner),
            "farm_native_admin": bool(_control_identity()),
            "terminal_target": _terminal_target(owner, _store_key(request)),
            "cloud_concurrency": assistant_agents.cloud_concurrency(),
            "cloud_contexts": assistant_agents.cloud_contexts(),
            **_desktop_agent_state(request),
            "desktop_agent_harnesses": companion_harness.harnesses(
                _owner(request), include_offline=True),
            "desktop_agent_selected": companion_harness.selected(
                _owner(request)),
            "prompts": _prompts_context(request),
            "installed_plugins": [
                {"id": p.get("id"), "name": p.get("name"),
                 "version": p.get("version") or "",
                 "package": p.get("package") or "",
                 "format": p.get("format") or "farm"}
                for p in plugins_store.list_plugins()
                if p.get("enabled") is not False and
                (access.request_plugins_allow(request) is None or
                 str(p.get("id")) in access.request_plugins_allow(request))]}


@router.get("/api/assistant/config")
async def assistant_config(request: Request):
    owner = _owner(request)
    now = time.time()
    cached = _ASSISTANT_CONFIG_CACHE.get(owner)
    if cached and now - cached[0] < 2.5:
        return copy.deepcopy(cached[1])
    ctx = await run_in_threadpool(_context, request)
    try:
        _key = _store_key(request)
        _settings = _load_settings(owner, _key)
        ctx["harness_backend"] = str(_settings.get("harness_backend") or "")
        ctx["harness_model"] = str(_settings.get("harness_model") or "")
        ctx["harness_backends"] = await _harness_backend_status(
            owner, _key, _settings)
    except Exception:
        ctx.setdefault("harness_backend", "")
        ctx.setdefault("harness_backends", {"definitions": [], "instances": [],
                                            "availability": {}})
    if companion_harness.connected(owner):
        # Never block first paint on a companion round-trip. The Tools tab
        # fetches the plugin catalog separately; use it here only if warm.
        cat = (_PLUGIN_TOOLS_CACHE.get(owner) or {}).get("catalog") or {}
        if cat:
            cat = _filter_plugin_catalog(cat, access.request_plugins_allow(request))
            _merge_provider_models(ctx, cat.get("providers") or [])
            ctx["desktop_plugin_tools"] = cat.get("tools") or []
    _ASSISTANT_CONFIG_CACHE[owner] = (now, copy.deepcopy(ctx))
    return ctx


def _context_prompt(ctx: dict, use_skills: bool, use_mcp: bool,
                    skills_sel=None, mcp_sel=None) -> str:
    lines = []
    if use_skills and ctx.get("skills"):
        sel = set(skills_sel) if skills_sel is not None else None
        picked = [s for s in ctx["skills"]
                  if sel is None or s.get("slug") in sel]
        if picked:
            lines.append(
                f"Selected Skills: {len(picked)}. Call `skill_list` to discover "
                "them, then `skill` to load one before applying it.")
    if use_mcp and ctx.get("mcp"):
        sel = set(mcp_sel) if mcp_sel is not None else None
        picked = [s for s in ctx["mcp"]
                  if sel is None or s.get("namespace") in sel]
        rows = []
        for s in picked:
            ns = str(s.get("namespace") or "").strip()
            if not ns:
                continue
            tools = [t for t in (s.get("tools") or [])
                     if t.get("name") and scoping.tool_allowed(
                         ns, str(t.get("name")))]
            if not tools:
                continue
            rows.append(f"- {ns} ({len(tools)} tools)")
        if rows:
            lines.append(
                "Available MCP servers. Their tools are exposed directly as "
                "`mcp__<server>__<tool>`; call them when needed. Use "
                "`mcp_server_instructions` only when you need that server's "
                "specific guidance:")
            lines.extend(rows)
    return "\n".join(lines)


DOC_CONTEXT_MARKER = "[farm-doc-context]"


def _has_doc_context(messages) -> bool:
    return bool(_doc_context_ids(messages))


def _doc_context_ids(messages) -> set:
    ids = set()
    for m in (messages or []):
        text = str(getattr(m, "content", "") or "")
        if not text.startswith(DOC_CONTEXT_MARKER):
            continue
        first = text.split("\n", 1)[0]
        tail = first[len(DOC_CONTEXT_MARKER):].strip()
        ids.update(x.strip() for x in tail.split(",") if x.strip())
    return ids


class DocContextIn(pydantic.BaseModel):
    collection: str
    doc_ids: list[str] = []


@router.post("/api/assistant/docs/context")
async def assistant_doc_context(k: DocContextIn, request: Request):
    """Reconstruct uploaded docs once for insertion into chat history."""
    _require_collection(request, k.collection)
    ids = list(dict.fromkeys(str(x)[:64] for x in (k.doc_ids or []) if x))[:8]
    budget = 40000
    parts = []
    used = []
    for did in ids:
        try:
            doc = await ingest.reconstruct(k.collection, did)
        except Exception:
            doc = None
        if not doc or not doc.get("text"):
            continue
        text = str(doc["text"])
        if budget <= 0:
            break
        snippet = text[:budget]
        budget -= len(snippet)
        title = doc.get("title") or doc.get("source") or did
        note = "" if len(snippet) == len(text) else \
            f"\n[truncated: {len(text) - len(snippet)} more chars]"
        parts.append(f"=== {title} (doc_id {did}) ===\n{snippet}{note}")
        used.append(did)
    return {"text": "\n\n".join(parts), "doc_ids": used,
            "marker": DOC_CONTEXT_MARKER}


def _format_memory_hits(hits: list) -> str:
    if not hits:
        return "No relevant memory chunks found."
    lines = []
    for h in hits:
        where = str(h.get("source") or "?")
        if h.get("chunk_index") is not None:
            where += f" chunk {int(h['chunk_index']) + 1}/{h.get('chunk_count') or '?'}"
        body = str(h.get("context") or h.get("text") or "")[:2000]
        line = f"- [{where}] {body}"
        if h.get("doc_id"):
            line += f"\n  (doc_id {h['doc_id']})"
        lines.append(line)
    return "\n".join(lines)[:12000]


def _memory_ts(value):
    """Parse an epoch or ISO date/time into a float, else None."""
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        pass
    try:
        from datetime import datetime
        return datetime.strptime(raw[:10], "%Y-%m-%d").timestamp()
    except ValueError:
        return None


async def _save_memory(collection: str, model: str, content: str,
                      title: str = "", owner: str = "",
                      subject: str = "", predicate: str = "", object: str = "",
                      valid_from=None, valid_to=None, api_key: str = "",
                      scope: str = "") -> str:
    text = str(content or "").strip()
    if not text:
        return "[error] memory content is empty"
    text = text[:12000]
    # File-first brain: an explicit user-requested memory is durable and
    # private to this identity. Callers without an owner keep the legacy
    # Qdrant path (tests/scripts) and the old collection stays readable.
    if owner:
        try:
            from farm_addons import memory_brain
            body = ((title.strip() + "\n" + text) if title.strip() else text)
            res = memory_brain.remember(
                owner, scope=(str(scope or "").strip() or
                              ("private:" + str(owner))), kind="fact",
                text=body, origin="owner", session="interactive",
                importance=7, source="assistant-memory",
                subject=str(subject or ""), predicate=str(predicate or ""),
                object=str(object or ""),
                valid_from=_memory_ts(valid_from),
                valid_to=_memory_ts(valid_to))
            if res.get("stored"):
                note = " (duplicate)" if res.get("duplicate") else ""
                return f"Saved memory ({res['id']}){note} to the brain."
            return ("[error] memory not stored: "
                    + str(res.get("reason") or "ineligible"))
        except Exception as e:  # noqa: BLE001
            return f"[error] memory save failed: {e}"
    vectors = await ingest.embed_texts(model, [text], api_key=api_key)
    if not vectors or not vectors[0]:
        return "[error] embedding model returned no vector"
    pid = uuid.uuid4().hex
    payload = {
        "text": text, "context": text,
        "source": "assistant-memory",
        "title": (title or text[:80]).strip()[:120],
        "doc_id": pid, "chunk_index": 0, "chunk_count": 1,
        "created": time.time(),
    }
    # Qdrant upsert is PUT /points (POST is parsed as a delete request that
    # requires an `ids` field). ingest.py already uses PUT for the same write.
    st, body = await run_in_threadpool(
        qdrant.request, "PUT",
        f"/collections/{collection}/points?wait=true",
        {"points": [{"id": pid, "vector": vectors[0], "payload": payload}]})
    if st not in (200, 201, 202):
        return f"[error] memory save failed: {body}"
    return f"Saved memory ({pid}) to collection '{collection}'."


def _scope_allowed(scope, allowed) -> bool:
    """True when a memory scope satisfies the key's allowlist.

    ``None``/``"*"`` means unrestricted; a pattern ending in ``*`` is a prefix
    grant (for example ``board:*``). Default-deny otherwise.
    """
    if allowed is None:
        return True
    if "*" in allowed:
        return True
    scope = str(scope or "")
    for pattern in allowed or ():
        pat = str(pattern or "")
        if pat == scope:
            return True
        if pat.endswith("*") and scope.startswith(pat[:-1]):
            return True
    return False


def _rrf(lists, k=60):
    """Reciprocal Rank Fusion across recall lanes (no score calibration)."""
    scores, items = {}, {}
    for rows in lists:
        for rank, row in enumerate(rows):
            key = row.get("doc_id") or row.get("id") or id(row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
            items.setdefault(key, row)
    return [items[key] for key in sorted(scores, key=lambda x: -scores[x])]


def _may_index_into(request, collection) -> bool:
    """A code index may go into a new collection or one the caller owns,
    never into (and so rebuild) another person's."""
    coll = str(collection or "").strip()
    if not coll:
        return True
    import memory_spaces
    try:
        exists = coll in qdrant.collections()
    except Exception:  # noqa: BLE001
        exists = True
    return not exists or memory_spaces.owns_collection(request, coll)


def _qdrant_lane_ok(collection, request) -> bool:
    """A vector lane reads only the caller's own collections, admin or not:
    chats never recall another person's memory (memory_spaces)."""
    import memory_spaces
    try:
        return memory_spaces.owns_collection(request, collection)
    except Exception:
        return False


async def _recall(collection: str, model: str, query: str, k: int,
                  owner: str = "", scopes=None, legacy: bool = True,
                  deep: bool = False, graph: bool = False, hops: int = 1,
                  rerank: bool = False, as_of=None, request=None,
                  decision_model: str = "", workspace: str = "",
                  notes_folder: str = "", route_model: str = "",
                  vectors: bool = True) -> list:
    if not query:
        return []
    k = max(1, min(int(k or 4), 12))
    pool_k = k * 4 if (graph or rerank) else k
    try:
        query_as_of = float(as_of) if as_of else time.time()
    except (TypeError, ValueError):
        query_as_of = time.time()
    if not workspace and owner:
        try:
            workspace = companion_harness.workspace(owner)
        except Exception:
            workspace = ""
    caps = memory_router.capabilities(owner=owner, collection=collection,
                                      model=model, workspace=workspace)
    # Model asked to pick a lane when the keyword router is unsure. Off unless
    # set (Settings > memory routing model, or FARM_MEMORY_FALLBACK_MODEL):
    # a hidden default here loaded a model the user never picked.
    fallback_model = str(route_model
                         or os.environ.get("FARM_MEMORY_FALLBACK_MODEL")
                         or "").strip()
    if fallback_model.startswith("harness:"):
        fallback_model = ""

    async def _decide_memory(q, available):
        if not (request and (decision_model or fallback_model)):
            return {}
        answer = {}
        if decision_model:
            try:
                timeout = max(0.5, float(os.environ.get(
                    "FARM_MEMORY_DECISION_TIMEOUT", "4") or 4))
                raw = await asyncio.wait_for(_handle_decision_tool({
                    "state": q,
                    "question": ("Which memory lane best answers this request? "
                                 "brain=personal facts/preferences; notes=docs, "
                                 "research, todos, admin; code=the active codebase."),
                    "options": available,
                }, decision_model, request), timeout=timeout)
                answer = json.loads(raw)
            except Exception:
                answer = {}
        try:
            confidence = float((answer or {}).get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if (str((answer or {}).get("choice") or "") in available
                and confidence >= 0.55):
            return answer
        fallback = await _memory_route_fallback(
            q, available, fallback_model, request)
        return fallback or answer
    route = await memory_router.plan(
        query, caps, workspace=workspace,
        decision=_decide_memory if (request and (decision_model or fallback_model)) else None)
    _alog("memory_route lanes=%s confidence=%s source=%s workspace=%s",
          ",".join(route.get("lanes") or []), route.get("confidence"),
          route.get("source"), bool(workspace))
    lanes = []

    def _brain_hit(r, prefix=""):
        kind = str(r.get("kind") or "note")
        return {
            "source": (r.get("source")
                       or "memory:" + (prefix + ":" if prefix else "") + kind),
            "doc_id": r.get("id") or "",
            "title": ((prefix + "/" if prefix else "")
                      + str(r.get("origin") or "agent") + "/" + kind),
            "text": r.get("text") or "",
            "context": r.get("text") or "",
            "score": r.get("score"),
            "origin": r.get("origin"),
            "kind": r.get("kind"),
            "scope": r.get("scope"),
        }

    # Each lane fails on its own: one broken lane (an FTS error, a graph
    # bug, a slow embedder) must not empty the others.
    from farm_addons import memory_brain
    brain = []
    if owner:
        try:
            brain = [_brain_hit(r) for r in memory_brain.recall(
                owner, scopes=scopes, query=query, k=pool_k,
                now=query_as_of, as_of=query_as_of)]
            if brain:
                lanes.append(brain)
        except Exception as e:  # noqa: BLE001 - memory is optional
            _alog("memory_lane_fail lane=brain error=%s", str(e)[:160])
    if owner and vectors and model and not str(model).startswith("harness:"):
        try:
            vec_timeout = max(0.5, float(os.environ.get(
                "FARM_MEMORY_VECTOR_TIMEOUT", "8") or 8))
            todo = await run_in_threadpool(
                memory_brain.vectors_missing, owner, model, scopes=scopes,
                limit=int(os.environ.get("FARM_MEMORY_VECTOR_BATCH", "32")
                          or 32), now=query_as_of, as_of=query_as_of)
            vecs = await asyncio.wait_for(
                ingest.embed_texts(model, [query] + [t["text"] for t in todo],
                                   api_key=_req_key(request) if request else ""),
                timeout=vec_timeout)
            if vecs and len(vecs) == 1 + len(todo):
                if todo:
                    await run_in_threadpool(
                        memory_brain.store_vectors, owner, model,
                        [(t["id"], v) for t, v in zip(todo, vecs[1:])])
                vhits = [_brain_hit(r, "vector") for r in await run_in_threadpool(
                    lambda: memory_brain.vector_recall(
                        owner, scopes=scopes, model=model, vector=vecs[0],
                        k=pool_k, now=query_as_of, as_of=query_as_of))]
                if vhits:
                    lanes.append(vhits)
        except Exception as e:  # noqa: BLE001 - vectors are optional
            _alog("memory_lane_fail lane=vector model=%s error=%s",
                  model, str(e)[:160])
    if owner and deep:
        try:
            seen = {h.get("doc_id") for h in brain}
            deep_hits = [_brain_hit(r, "deep") for r in memory_brain.deep_recall(
                owner, scopes=scopes, query=query, k=pool_k, now=query_as_of)
                if r.get("id") not in seen]
            if deep_hits:
                lanes.append(deep_hits)
        except Exception as e:  # noqa: BLE001
            _alog("memory_lane_fail lane=deep error=%s", str(e)[:160])
    if owner and graph:
        try:
            graph_hits = []
            for r in memory_brain.graph_recall(
                    owner, query=query, scopes=scopes, as_of=query_as_of,
                    hops=hops, k=pool_k):
                graph_hits.append({
                    "source": (r.get("source") or "graph:fact"),
                    "doc_id": r.get("id") or "",
                    "title": ("graph/" + str(r.get("subject") or "")
                              + "/" + str(r.get("predicate") or "")),
                    "text": r.get("text") or "",
                    "context": r.get("text") or "",
                    "score": r.get("score"),
                    "origin": r.get("origin"),
                    "kind": "fact",
                    "scope": r.get("scope"),
                    "valid_from": r.get("valid_from"),
                    "valid_to": r.get("valid_to"),
                })
            if graph_hits:
                lanes.append(graph_hits)
        except Exception as e:  # noqa: BLE001
            _alog("memory_lane_fail lane=graph error=%s", str(e)[:160])
    if "notes" in (route.get("lanes") or []):
        try:
            notes = memory_router.search_notes(
                owner, query, k=pool_k, folder=notes_folder)
            if notes:
                lanes.append(notes)
        except Exception as e:  # noqa: BLE001 - notes are optional
            _alog("memory_lane_fail lane=notes error=%s", str(e)[:160])
    if "code" in (route.get("lanes") or []):
        try:
            from farm_addons import memory_code
            _centry = memory_code.active(owner) or {}
            if not _qdrant_lane_ok(_centry.get("collection"), request):
                code_hits = []
            else:
                code_hits = await memory_code.search_code(
                    owner, query, k=pool_k, api_key=_req_key(request))
            if code_hits:
                lanes.append(code_hits)
        except Exception as e:  # noqa: BLE001 - code search is optional
            _alog("memory_lane_fail lane=code error=%s", str(e)[:160])
    fused = len(lanes) > 1
    hits = _rrf(lanes) if fused else (lanes[0] if lanes else [])
    reranked = False
    if rerank and hits:
        try:
            from farm_addons import rerank as rerank_mod
            pool = hits[:max(k * 4, 20)]
            result = await run_in_threadpool(
                rerank_mod.rerank, query,
                [h.get("text") or "" for h in pool])
            order = result.get("order") if isinstance(result, dict) else result
            ranked = [pool[i] for i in (order or [])
                      if isinstance(i, int) and 0 <= i < len(pool)]
            if ranked:
                hits = ranked
                reranked = True
        except Exception:  # noqa: BLE001 - reranker is optional
            pass
    # Legacy vector collection: optional migration bridge, never a blocker.
    # The file brain is authoritative; a legacy timeout or outage must not
    # turn a successful brain recall into a failed memory search.
    if (legacy and not hits and collection and model
            and _qdrant_lane_ok(collection, request)):
        try:
            legacy_timeout = max(0.1, float(os.environ.get(
                "FARM_MEMORY_LEGACY_TIMEOUT", "8") or 8))
            vectors = await asyncio.wait_for(
                ingest.embed_texts(model, [query],
                                   api_key=_req_key(request)),
                timeout=legacy_timeout)
            if vectors and vectors[0]:
                st, body = await asyncio.wait_for(
                    run_in_threadpool(
                        qdrant.request, "POST",
                        f"/collections/{collection}/points/search",
                        {"vector": vectors[0], "limit": k,
                         "with_payload": True}),
                    timeout=legacy_timeout)
                if st == 200 and isinstance(body, dict):
                    for p in (body.get("result") or []):
                        payload = p.get("payload") or {}
                        text = payload.get("text") or ""
                        if text:
                            hits.append({
                                "source": payload.get("source") or "",
                                "doc_id": payload.get("doc_id") or "",
                                "title": payload.get("title") or "",
                                "chunk_index": payload.get("chunk_index"),
                                "chunk_count": payload.get("chunk_count"),
                                "headings": payload.get("headings") or [],
                                "text": text,
                                "context": payload.get("context") or text,
                                "score": p.get("score"),
                            })
        except Exception as e:  # noqa: BLE001 - legacy is optional
            _alog("memory_legacy_skip collection=%s error=%s",
                  collection, str(e)[:160])
    if not fused and not reranked:
        hits.sort(key=lambda h: -(h.get("score") or 0))
    return hits[:k]


# ---------------- chat (streaming) ----------------
class Msg(pydantic.BaseModel):
    role: str
    content: str


class ChatIn(pydantic.BaseModel):
    model: str
    capability: str = "chat"
    decision_model: str = ""
    messages: list[Msg] = []
    system_prompt: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    image: str = ""
    images: list[str] = []
    skills: list[str] | None = None
    mcp_servers: list[str] | None = None
    plugin_tools: list[str] | None = None
    prompts: list[str] | None = None
    terminal_enabled: bool = False
    collection: str = ""
    embedding_model: str = ""
    memory_k: int = 4
    code_mode: bool = False
    pinned_docs: list[str] = []
    chat_id: str = ""
    agent: str = ""
    backend: str = ""
    harness_model: str = ""
    harness_id: str = ""
    max_rounds: int = 0
    no_continue: bool = False
    tools_enabled: bool = True
    continue_turn: bool = False
    agent_memory: dict = {}
    prompt_sections: dict = {}
    agent_capabilities: dict = {}
    # Thinking level for this turn only (default/off/low/medium/high/max);
    # empty uses the saved per-model or global setting.
    thinking: str = ""


def _caps_disable_tools(caps) -> bool:
    """True only for an explicit, non-empty all-false capability map."""
    return (isinstance(caps, dict) and bool(caps)
            and not any(bool(v) for v in caps.values()))


def _check_model(mid: str) -> None:
    if not mid:
        raise HTTPException(400, "model is required")
    if access.gate_open():
        return
    base_mid = mid.split("--")[0]
    if _raw_is_private(base_mid):
        raise HTTPException(404, f"model '{mid}' not found")
    allow = access.view_allow()
    if allow is not None and mid not in allow:
        raise HTTPException(404, f"model '{mid}' not found")


def _silent_wav_uri() -> str:
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return "data:audio/wav;base64," + base64.b64encode(b.getvalue()).decode()


def _swap_running_models() -> set:
    try:
        st = swap_manager.status()
        if not st.get("running"):
            return set()
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{st['port']}/running", timeout=5) as r:
            data = json.loads(r.read() or b"{}")
        return {str(m.get("model")) for m in (data.get("running") or [])
                if m.get("model") and m.get("state") == "ready"}
    except Exception:
        return set()


class WarmIn(pydantic.BaseModel):
    models: list[str] = []
    chat_id: str = ""
    backend: str = ""


# Messages the user sends while a main-chat turn runs. The page/TUI keep
# them queued and also post them here; the running tool loop folds them in
# at its next step and emits user_injected, and the client then drops them
# from its queue. Anything not taken before the turn ends is discarded here
# and the client sends it as a normal message.
_STEER: dict = {}       # (owner, chat_id) -> [{"id", "text"}]
_STEER_LIVE: dict = {}  # (owner, chat_id) -> running main-chat loops
_STEER_MAX = 20


def _steer_open(k) -> None:
    _STEER_LIVE[k] = _STEER_LIVE.get(k, 0) + 1


def _steer_close(k) -> None:
    n = _STEER_LIVE.get(k, 0) - 1
    if n > 0:
        _STEER_LIVE[k] = n
    else:
        _STEER_LIVE.pop(k, None)
        _STEER.pop(k, None)


def _steer_drain(k) -> list:
    return _STEER.pop(k, None) or []


class SteerIn(pydantic.BaseModel):
    chat_id: str
    text: str
    id: str = ""


@router.post("/api/assistant/steer")
async def assistant_steer(k: SteerIn, request: Request):
    """Add a message to the running turn of this chat. accepted=false when
    no turn is running: send it as a normal message instead."""
    chat_id = str(k.chat_id or "").strip()[:200]
    text = str(k.text or "").strip()[:20000]
    if not chat_id or not text:
        raise HTTPException(400, "chat_id and text are required")
    key = (_owner(request), chat_id)
    if not _STEER_LIVE.get(key):
        return {"accepted": False}
    box = _STEER.setdefault(key, [])
    if len(box) >= _STEER_MAX:
        return {"accepted": False}
    sid = str(k.id or "").strip()[:80] or uuid.uuid4().hex
    if not any(x.get("id") == sid for x in box):
        box.append({"id": sid, "text": text})
    _alog("steer_queued chat=%s pending=%d", chat_id, len(box))
    return {"accepted": True, "id": sid}


@router.post("/api/assistant/warm")
async def assistant_warm(w: WarmIn, request: Request):
    """Wait for the selected Assistant models to be loaded before the UI
    starts audio transcription, document ingest, memory recall, or chat."""
    models = list(dict.fromkeys(str(m) for m in (w.models or []) if m))
    cloud = [m for m in models if m.startswith(("ollama:", "prov:"))]
    models = [m for m in models
              if not m.startswith(("ollama:", "prov:"))]
    # Never send harness ids to llama-swap, and never preload the farm chat
    # model when the caller's saved default is a cloud harness (stale clients
    # used to warm Inkling during Claude turns).
    models = [m for m in models if not m.startswith("harness:")]
    # Effective backend: explicit request, then the chat's pinned backend, then
    # the saved default. A harness turn never needs the farm chat model.
    _hb = str(getattr(w, "backend", "") or "").strip()
    _settings = {}
    try:
        _owner_ = _owner(request)
        _key_ = _store_key(request)
        _settings = _load_settings(_owner_, _key_)
        if not _hb and getattr(w, "chat_id", ""):
            _chat = _find_chat(_read_store(_owner_, _key_),
                               str(w.chat_id)) or {}
            _hb = str(_chat.get("backend") or "").strip()
        if not _hb:
            _hb = str(_settings.get("harness_backend") or "").strip()
        if _continue_on(_settings):
            # Continue mode picks the chat model itself: never preload the
            # saved chat model next to it (that loaded a local model while a
            # cloud/harness Continue model answered).
            _prim = _continue_primary(_owner_, _key_, _settings)
            _chatm = str(_settings.get("chat_model") or "")
            models = [m for m in models if m != _chatm or m == _prim]
        if _hb and _hb != "farm":
            _chatm = str(_settings.get("chat_model") or "")
            if _chatm:
                models = [m for m in models if m != _chatm]
            try:
                _ctx = await run_in_threadpool(_context, request)
                _keep = (set(_ctx.get("audio") or [])
                         | set(_ctx.get("embedding") or [])
                         | set(_ctx.get("decision") or []))
                if _keep:
                    models = [m for m in models
                              if m.split("--")[0] in _keep]
            except Exception:
                pass
    except Exception:
        pass
    if not models:
        # Cloud-only chats need no local llama-swap model.
        return {"ok": True, "models": cloud,
                "already_ready": cloud, "cloud": True}
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")
    for mid in models:
        _check_model(mid)
    ready = _swap_running_models()
    todo = [m for m in models if m not in ready]
    _alog("warm_start user=%s models=%s ready=%d todo=%d",
          _login_name(request), ",".join(models), len(ready), len(todo))
    if not todo:
        _alog("warm_done models=%s already_ready=1", ",".join(models))
        return {"ok": True, "models": models, "already_ready": models}
    ctx = await run_in_threadpool(_context, request)
    audio = set(ctx.get("audio") or [])
    emb = set(ctx.get("embedding") or [])
    dec = set(ctx.get("decision") or [])

    async def warm_one(mid: str):
        base = mid.split("--")[0]
        if base in emb:
            path = "/v1/embeddings"
            payload = {"model": mid, "input": "warmup"}
        elif base in audio:
            path = "/v1/chat/completions"
            payload = {"model": mid, "max_tokens": 1, "messages": [{
                "role": "user", "content": [{
                    "type": "input_audio",
                    "input_audio": {"data": _silent_wav_uri(), "format": "wav"},
                }],
            }]}
        elif base in dec:
            path = "/v1/systemone"
            payload = {"model": mid, "state": "warmup",
                       "questions": {"route": {"type": "choice",
                                               "instructions": "Pick one",
                                               "criteria": {"yes": 1,
                                                            "no": 2}}}}
        else:
            path = "/v1/chat/completions"
            payload = {"model": mid, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "hi"}]}
        timeout = httpx.Timeout(
            connect=10.0,
            read=float(_CM_READ_TIMEOUT.get() or 7200.0),
            write=60.0, pool=60.0)
        last = ""
        for attempt in range(model_retry.MAX_ATTEMPTS):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(_gateway_url(path), json=payload,
                                          headers=_gateway_headers(request))
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
                _alog("warm_retry model=%s attempt=%d error=%s",
                      mid, attempt + 1, last[:300], level=logging.WARNING)
                if (attempt < model_retry.MAX_ATTEMPTS - 1
                        and model_retry.is_retryable(last)):
                    await asyncio.sleep(model_retry.backoff_delay(
                        attempt, model_retry.parse_retry_after(last)))
                    continue
                break
            if r.status_code < 400 or mid in _swap_running_models():
                _alog("warm_ready model=%s", mid)
                return mid
            last = f"HTTP {r.status_code} {r.text[:400]}"
            if (r.status_code in (429, 500, 502, 503, 504)
                    and attempt < model_retry.MAX_ATTEMPTS - 1):
                _alog("warm_retry model=%s attempt=%d error=%s",
                      mid, attempt + 1, last[:300], level=logging.WARNING)
                await asyncio.sleep(model_retry.backoff_delay(
                    attempt, model_retry.parse_retry_after(r.headers.get(
                        "Retry-After", ""))))
                continue
            break
        _alog("warm_error model=%s error=%s", mid, last[:500],
              level=logging.WARNING)
        raise HTTPException(502, f"warm {mid} failed: {last}")

    results = await asyncio.gather(*(warm_one(m) for m in todo),
                                   return_exceptions=True)
    errors = [str(x) for x in results if isinstance(x, Exception)]
    if errors:
        _alog("warm_done errors=%s", "; ".join(errors)[:800],
              level=logging.WARNING)
        raise HTTPException(502, "; ".join(errors))
    _alog("warm_done models=%s warmed=%s", ",".join(models),
          ",".join(todo))
    return {"ok": True, "models": models, "warmed": todo}


DEFAULT_CONTEXT_COMPACT_PERCENT = 90


def _model_context_tokens(model_id: str, provider_context: int | None = None) -> int:
    """Per-request context window from the model's launch config.

    llama.cpp's `--parallel N` splits the configured `--ctx-size` across N
    slots, so each concurrent request (the chat or a sub-agent) only gets
    `ctx-size / N`. Load-balanced replicas each keep their own full ctx-size —
    load balancing adds slots without shrinking per-slot context.
    """
    if str(model_id or "").startswith("ollama:"):
        # Use the model's discovered context (e.g. 1,048,576 for
        # deepseek-v4.1-flash) instead of a 32k default. The per-model value
        # is refreshed from Ollama /api/show into settings.ollama_model_contexts.
        try:
            return int(assistant_agents.cloud_context(model_id))
        except Exception:
            return OLLAMA_CLOUD_CONTEXT
    if str(model_id or "").startswith("prov:"):
        return int(provider_context or 32768)
    if str(model_id or "").startswith("harness:"):
        hb, hm = _parse_harness_model(model_id)
        try:
            ctx = harness_local.model_context(hb, hm)
        except Exception:
            ctx = 0
        if ctx:
            return ctx
        # Adapters that do not advertise a window (Claude Code/Kiro today)
        # fall back to the provider's published input window.
        return {"claude-code": 200000, "codex": 256000,
                "cursor": 200000, "kiro": 200000,
                "copilot": 128000, "antigravity": 200000}.get(hb, 128000)
    try:
        # resolve base OR `mid--variant` ids from the effective config map
        m = assistant_agents.model_config(model_id) or cfg.get_model(model_id) or {}
        if hasattr(m, "get"):
            flags = m.get("flags") or {}
        else:
            flags = getattr(m, "flags", {}) or {}
        par = 1
        try:
            if (m.get("load_balance") if hasattr(m, "get") else None):
                # each replica splits its own ctx-size by the per-replica cap
                par = max(1, int((m.get("lb_max_inflight")
                                  if hasattr(m, "get") else None)
                                 or flags.get("parallel") or 1))
            else:
                par = max(1, int(flags.get("parallel") or 1))
        except (TypeError, ValueError):
            par = 1
        for key in ("ctx-size", "c", "context-size", "n_ctx"):
            if flags.get(key) is None:
                continue
            try:
                n = int(flags[key])
            except (TypeError, ValueError):
                continue
            if n > 0:
                return max(1, n // par)
    except Exception:
        pass
    return 8192


def _context_too_large_text(model: str, used: int, limit: int) -> str:
    return (f"Prompt too large for {model}: about {used:,} tokens, but this "
            f"model's context window is {limit:,} tokens. Start a new chat, "
            "remove attachments or pinned documents, or choose a model with a "
            "larger context window.")


def _model_failure_text(detail: str, model: str) -> str:
    text = str(detail or "")
    low = text.lower()
    markers = (
        "exceed_context_size", "exceeds the available context",
        "context size", "context window", "n_ctx", "prompt is too long",
        "too many tokens", "maximum context", "max context",
        "requested tokens exceed",
    )
    if any(m in low for m in markers):
        return (f"Prompt too large for {model}. The model rejected the request "
                "because it exceeds its context window. Start a new chat, remove "
                "attachments or pinned documents, or choose a model with a larger "
                "context window.")
    return "Model call failed: " + text


def _estimate_tokens(messages) -> int:
    # Conservative, dependency-free estimate. Four chars/token and a small
    # per-message overhead; tool/image payloads are not counted here.
    total = 0
    for m in (messages or []):
        content = (m.get("content") if isinstance(m, dict)
                   else getattr(m, "content", ""))
        total += 4 + (len(str(content or "")) + 3) // 4
    return total


def _msg_content(m) -> str:
    return str((m.get("content") if isinstance(m, dict)
                else getattr(m, "content", "")) or "")


def _normalize_system_first(messages):
    """Merge every system message into one leading system turn.

    Some plugins (and the companion transform) prepend user/context turns,
    which puts a system message later in the list. Qwen-family chat templates
    reject that outright, so normalize before every model call.
    """
    systems, rest = [], []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "") == "system":
            c = str(m.get("content") or "").strip()
            if c:
                systems.append(c)
        else:
            rest.append(m)
    if not systems:
        return rest
    return [{"role": "system", "content": "\n\n".join(systems)}] + rest


def _compaction_split(messages, limit: int, percent: int = 90):
    """Split history into (system, kept, dropped) under the model's window.

    Deterministic: system blocks are trimmed first if they alone exceed the
    budget, then the newest conversation turns that fit are kept. Returns the
    dropped prefix (oldest turns) so callers can summarize it.
    """
    pct = max(50, min(100, int(percent or 90)))
    budget = max(512, int(limit * pct / 100) - 512)
    msgs = list(messages or [])
    system, convo = [], []
    for m in msgs:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        (system if role == "system" else convo).append(m)

    sys_tokens = _estimate_tokens(system)
    if sys_tokens > budget and system:
        max_chars = max(512, (budget * 4) // max(1, len(system)))
        trimmed = []
        for m in system:
            c = _msg_content(m)
            if len(c) > max_chars:
                c = c[:max_chars] + "\n[context truncated to fit model window]"
            trimmed.append({"role": "system", "content": c})
        system = trimmed
        sys_tokens = _estimate_tokens(system)

    kept = []
    used = sys_tokens
    for m in reversed(convo):
        t = _estimate_tokens([m])
        if kept and used + t > budget:
            break
        kept.append(m)
        used += t
    kept.reverse()
    dropped = convo[:len(convo) - len(kept)]
    return system, kept, dropped, pct


def _assemble_compacted(system, kept, summary: str, dropped: int,
                        limit: int, pct: int):
    """Combine system + optional rolling summary + kept turns into one leading
    system message. Qwen-family chat templates reject a system message
    anywhere except the first message, so never emit a second system turn."""
    sys_text = "\n\n".join(
        c for c in (_msg_content(m).strip() for m in system) if c)
    summary = str(summary or "").strip()
    if summary:
        label = ("[conversation summary] Earlier turns were condensed to fit "
                 f"this model's context window ({limit} tokens, {pct}% budget):")
        block = label + "\n" + summary
        sys_text = (sys_text + "\n\n" + block) if sys_text else block
    if dropped:
        marker = (f"[context compacted] {dropped} earlier conversation "
                  "message(s) omitted to fit this model's configured "
                  f"context window ({limit} tokens, {pct}% budget).")
        if summary:
            marker += " Prefer the summary above for context that is missing."
        sys_text = (sys_text + "\n\n" + marker) if sys_text else marker
    out = [{"role": "system", "content": sys_text}] if sys_text else []
    out.extend(kept)
    return out


def _compact_messages(messages, limit: int, percent: int = 90):
    """Keep system context + the newest turns under the model's real window.

    Deterministic truncation fallback: old turns are dropped behind a visible
    system marker. It never mutates the stored chat history.
    """
    system, kept, dropped, pct = _compaction_split(messages, limit, percent)
    return (_assemble_compacted(system, kept, "", len(dropped), limit, pct),
            len(dropped))


def _agent_turn_blocks(messages):
    """Group an agent transcript into atomic turns.

    A `tool` message must stay attached to the assistant turn that issued the
    matching tool_calls; dropping one without the other makes the next request
    invalid. Group the convo (non-system) into ``[anchor, *attached_tools]``.
    """
    blocks, cur = [], []
    for m in messages or []:
        role = m.get("role") if isinstance(m, dict) else ""
        if role == "tool" and cur:
            cur.append(m)
        else:
            if cur:
                blocks.append(cur)
            cur = [m]
    if cur:
        blocks.append(cur)
    return blocks


def _compact_agent_messages(messages, limit, percent=90):
    """Turn-aware compaction for a sub-agent loop.

    Unlike the chat helper this never splits an assistant tool_calls turn from
    its tool results. Returns ``(messages, dropped_messages, pct)``. The caller
    must flush ``dropped_messages`` to episodic memory before dropping them.
    """
    pct = max(50, min(100, int(percent or 90)))
    budget = max(512, int(limit * pct / 100) - 512)
    msgs = list(messages or [])
    system = [m for m in msgs
              if (m.get("role") if isinstance(m, dict) else "") == "system"]
    convo = [m for m in msgs
             if (m.get("role") if isinstance(m, dict) else "") != "system"]
    blocks = _agent_turn_blocks(convo)
    used = _estimate_tokens(system)
    kept = []
    for block in reversed(blocks):
        t = _estimate_tokens(block)
        if kept and used + t > budget:
            break
        kept.append(block)
        used += t
    kept.reverse()
    dropped_blocks = blocks[:len(blocks) - len(kept)]
    dropped = [m for block in dropped_blocks for m in block]
    sys_text = "\n\n".join(str(m.get("content") or "").strip()
                           for m in system if str(m.get("content") or "").strip())
    if dropped:
        marker = (f"[context compacted] {len(dropped)} earlier message(s) "
                  f"omitted to fit this agent's context window ({limit} "
                  f"tokens, {pct}% budget).")
        sys_text = (sys_text + "\n\n" + marker) if sys_text else marker
    out = [{"role": "system", "content": sys_text}] if sys_text else []
    out.extend(m for block in kept for m in block)
    return out, dropped, pct


def _agent_context_limit(model: str) -> int:
    """Per-slot context for a sub-agent's model; 0 when unknown."""
    try:
        return max(0, int(assistant_agents.context_per_slot(model) or 0))
    except Exception:  # noqa: BLE001
        return 0


def _flush_agent_context(agent: dict, dropped) -> None:
    """Persist what compaction is about to drop, before it is dropped.

    Writes an episodic record (non-promotable, ``session=run``) through the
    memory brain when it is installed, and keeps a bounded copy on the agent
    record. Never raises: memory is optional and must not block a turn.
    """
    if not dropped:
        return
    aid = str(agent.get("id") or "")
    lines = []
    for m in dropped[-40:]:
        role = str(m.get("role") or "")
        body = str(m.get("content") or "")
        if body:
            lines.append(f"{role}: {body[:1500]}")
    text = "\n".join(lines).strip()
    if not text:
        return
    try:
        agent["context_summary"] = (
            (str(agent.get("context_summary") or "") + "\n" + text).strip()
        )[-8000:]
    except Exception:  # noqa: BLE001
        pass
    try:
        from farm_addons import memory_brain
        mem = agent.get("memory") or {}
        write = mem.get("write") if isinstance(mem.get("write"), list) else []
        scope = str((write or [""])[0] or "").strip()
        if not scope:
            scope = "run:" + str(agent.get("run_id") or aid or "run")
        memory_brain.remember(
            agent.get("owner") or "",
            scope=scope,
            kind="episode",
            text=memory_brain.redact(text)[:8000],
            origin="agent",
            session="run",
            importance=4,
            source="subagent-compaction",
            run_id=str(agent.get("run_id") or aid or ""),
            card_id=str(agent.get("board_card_id") or ""),
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        assistant_agents.add_step(
            aid, "compact", "context",
            f"flushed and dropped {len(dropped)} message(s)")
    except Exception:  # noqa: BLE001
        pass


# Below this many tokens in the *unsummarized tail*, reuse the existing rolling
# summary instead of paying for another summarization model call. This keeps a
# sliding-window chat from summarizing on every single turn.
SUMMARIZE_MIN_TAIL_TOKENS = 400
SUMMARIZE_MAX_INPUT_CHARS = 60_000
SUMMARIZE_MAX_MESSAGES = 240
SUMMARIZE_MAX_OUTPUT_TOKENS = 700
SUMMARIZE_TIMEOUT_SECONDS = 120.0


def _chat_summary(owner: str, chat_id: str, key: str = "") -> dict:
    """Rolling summary persisted on the chat record (empty when absent)."""
    if not owner or not chat_id:
        return {}
    try:
        data = _read_store(owner, key)
        chat = _find_chat(data, chat_id) or {}
    except Exception:
        return {}
    text = str(chat.get("summary") or "").strip()
    if not text:
        return {}
    try:
        upto = int(chat.get("summary_upto") or 0)
    except Exception:
        upto = 0
    return {"text": text, "upto": upto,
            "anchor": str(chat.get("summary_anchor") or "")}


@_store_locked
def _save_chat_summary(owner: str, chat_id: str, key: str, text: str,
                       upto: int, anchor: str) -> None:
    if not owner or not chat_id:
        return
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return
    chat["summary"] = str(text or "")[:24000]
    chat["summary_upto"] = max(0, int(upto or 0))
    chat["summary_anchor"] = str(anchor or "")[:64]
    _write_store(owner, data, key)


def _summary_anchor(messages) -> str:
    if not messages:
        return ""
    return hashlib.sha256(_msg_content(messages[0]).encode("utf-8")).hexdigest()[:32]


async def _summarize_dropped(dropped, prev_summary: str, *, base: str,
                             headers: dict, payload_model: str) -> str:
    """Summarize the dropped turns (plus the prior rolling summary) with the
    active model. Returns the new summary text; raises on failure."""
    if not base or not payload_model:
        raise RuntimeError("no model endpoint for summarization")
    lines = []
    budget = SUMMARIZE_MAX_INPUT_CHARS
    if prev_summary:
        block = "Previous summary:\n" + str(prev_summary)[:8000]
        lines.append(block)
        budget -= len(block)
    for m in list(dropped)[:SUMMARIZE_MAX_MESSAGES]:
        content = _msg_content(m).strip()
        if not content:
            continue
        if len(content) > 4000:
            content = content[:4000] + " …"
        role = str(m.get("role") if isinstance(m, dict)
                   else getattr(m, "role", "") or "user")
        line = f"{role}: {content}"
        if budget - len(line) < 0:
            break
        budget -= len(line)
        lines.append(line)
    if not lines:
        raise RuntimeError("nothing to summarize")
    system = (
        "You compress chat history for an AI assistant. Write a dense, "
        "faithful summary of the earlier conversation. Preserve: user goals "
        "and constraints, decisions and rationale, key facts/values/IDs, the "
        "current state of any task, files or commands touched, open questions, "
        "and commitments. Drop pleasantries, filler, and repetition. Use short "
        "labelled bullets. Never invent details. Output only the summary.")
    payload = {
        "model": payload_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(lines)},
        ],
        "stream": False,
        "max_tokens": SUMMARIZE_MAX_OUTPUT_TOKENS,
    }
    timeout = httpx.Timeout(connect=10.0, read=SUMMARIZE_TIMEOUT_SECONDS,
                            write=30.0, pool=30.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(_openai_chat_url(base), json=payload,
                              headers=headers or {})
        if r.status_code != 200:
            body = (await r.aread()).decode("utf-8", "replace")[:400]
            raise RuntimeError(f"summarize HTTP {r.status_code}: {body}")
        ev = r.json()
    msg = ((ev.get("choices") or [{}])[0].get("message") or {})
    out = msg.get("content")
    if isinstance(out, list):
        out = "".join(str((x or {}).get("text") or "")
                      if isinstance(x, dict) else str(x) for x in out)
    out = str(out or "").strip()
    if not out:
        raise RuntimeError("empty summary")
    return out[:24000]


async def _compact_with_summary(messages, limit: int, percent: int, *,
                                owner: str, chat_id: str, key: str,
                                base: str, headers: dict,
                                payload_model: str):
    """Summarization compaction with a persisted rolling summary.

    Falls back to deterministic truncation when no summary can be produced
    (no model, cold/error/timeout), so a turn is never blocked by compaction.
    """
    system, kept, dropped, pct = _compaction_split(messages, limit, percent)
    if not dropped:
        return _assemble_compacted(system, kept, "", 0, limit, pct), 0
    prev = {}
    try:
        prev = await run_in_threadpool(_chat_summary, owner, chat_id, key)
    except Exception:
        prev = {}
    anchor = _summary_anchor(dropped)
    prev_text = str(prev.get("text") or "").strip()
    try:
        prev_upto = int(prev.get("upto") or 0)
    except Exception:
        prev_upto = 0
    # A stored summary is reusable only when it still starts at the same oldest
    # dropped message and does not over-claim the current dropped prefix.
    valid = (bool(prev_text) and prev.get("anchor") == anchor
             and 0 <= prev_upto <= len(dropped))
    summary = prev_text if valid else ""
    tail = dropped[prev_upto:] if valid else dropped

    if not summary or _estimate_tokens(tail) >= SUMMARIZE_MIN_TAIL_TOKENS:
        try:
            merged = ""
            for _attempt in range(3):
                try:
                    merged = await _summarize_dropped(
                        tail, summary, base=base, headers=headers,
                        payload_model=payload_model)
                    break
                except Exception as _e:  # noqa: BLE001
                    if (_attempt < 2
                            and model_retry.is_retryable(str(_e))):
                        await asyncio.sleep(model_retry.backoff_delay(
                            _attempt,
                            model_retry.parse_retry_after(str(_e))))
                        continue
                    raise
            summary = merged
            try:
                await run_in_threadpool(
                    _save_chat_summary, owner, chat_id, key,
                    summary, len(dropped), anchor)
            except Exception:
                pass
        except Exception as e:  # noqa: BLE001
            _alog("compact_summary_failed model=%s error=%s",
                  payload_model, str(e)[:300], level=logging.WARNING)
            if not summary:
                out = _assemble_compacted(system, kept, "", len(dropped),
                                          limit, pct)
                return out, len(dropped)
    out = _assemble_compacted(system, kept, summary, len(dropped), limit, pct)
    return out, len(dropped)




def _terminal_harness(request: Request | None) -> bool:
    try:
        ua = str(request.headers.get("user-agent") or "").lower() if request else ""
        return "llama-harness-tui" in ua
    except Exception:
        return False


def _acp_mode_directive(c) -> str:
    """Single per-turn directive prepended to ACP prompts. There is
    no separate code mode: the model classifies the request."""
    return ("[FARM HARNESS] Classify the request first: ordinary "
            "conversation (stories, explanations, writing, questions) -> "
            "answer directly and do not use tools; code/debugging or "
            "explicit actions -> act and verify. Use a tool only when "
            "it genuinely helps. ")


def _dynamic_system_prompt(ctx: dict, c, request: Request) -> str:
    """Build the assistant system prompt from THIS user's live capabilities.

    Only selected skills/MCP servers and enabled tools are described; no
    stale catalog text, no claims about addons that are not available.
    """
    user = _login_name(request)
    try:
        owner = _owner(request)
        store_key = _store_key(request)
    except Exception:
        owner = ""
        store_key = ""
    try:
        _settings = _load_settings(owner, store_key)
    except Exception:
        _settings = {}
    try:
        assistant_name = str(_settings.get("assistant_name") or "").strip()
    except Exception:
        assistant_name = ""
    try:
        _agent_id = str(getattr(c, "agent", "") or
                        _settings.get("agent_profile") or "developer")
        _profile = _agent_profile(owner, store_key, _agent_id,
                                  include_team=True)
        if not _profile and _agent_id != "developer":
            _profile = _agent_profile(owner, store_key, "developer",
                                      include_team=True)
    except Exception:
        _profile = None
    _sections = (getattr(c, "prompt_sections", None)
                 or ((_profile or {}).get("prompt_sections") or {}))
    def _on(name):
        return _sections.get(name, True) is not False
    def _render_vars(text: str) -> str:
        import re as _re
        vals = {
            "assistant_name": assistant_name,
            "user": user,
            "model": str(getattr(c, "model", "") or ""),
            "profile.id": str((_profile or {}).get("id") or ""),
            "profile.name": str((_profile or {}).get("name") or ""),
            "memory.collection": str(((_profile or {}).get("memory") or {}).get("collection") or (c.collection or "")),
            "memory.mode": str(((_profile or {}).get("memory") or {}).get("mode") or ""),
        }
        def repl(m):
            return str(vals.get(m.group(1), m.group(0)))
        return _re.sub(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}", repl, text or "")
    _style = str((_profile or {}).get("style") or "").strip().lower()
    if _style in ("roleplay", "narrative"):
        _persona = str((_profile or {}).get("system") or "").strip()
        if not _persona:
            _persona = ("You are a character in a collaborative roleplay. "
                        "Stay in character and write the scene from the "
                        "character's point of view.")
        lines = [
            _render_vars(_persona),
            "Roleplay mode: stay in character. Do not break the scene to "
            "explain, summarize, analyze, or give meta-commentary.",
            "Write narrative prose with concrete sensory detail and dialogue. "
            "Use long, flowing paragraphs where the scene calls for it.",
            "Length: 2-4 paragraphs, roughly 180-300 words, or end at a "
            "natural scene beat, whichever comes first. Hard cap: 512 tokens. "
            "Do not pad, recap, or continue indefinitely just because you can. "
            "Stop when the beat lands.",
        ]
        _caps = (_profile or {}).get("capabilities") or {}
        if _caps.get("memory", True) is not False:
            lines.append(
                "Memory: when the user tells you a durable preference or fact, "
                "or asks you to remember something, call save_memory. When past "
                "details matter, call search_memory. Use memory only for things "
                "worth remembering; do not narrate the memory call in character. "
                "This memory exception overrides any earlier instruction that "
                "says not to use tools.")
            lines.append(
                "Do not use other tools, todos, boards, sub-agents, automations, "
                "or status updates unless the user explicitly steps out of the "
                "scene and asks for an action.")
        else:
            lines.append(
                "Do not use tools, todos, boards, sub-agents, automations, "
                "memory writes, or status updates unless the user explicitly "
                "steps out of the scene and asks for an action.")
        if user:
            lines.append(f"Current user: {user}.")
        return "\n\n".join(lines)
    parts = [
        "You are the Llama RPC Farm assistant. Be concise, practical, and honest "
        "about what you can access. Use a tool only when it is available and "
        "genuinely needed.",
        "Brevity contract: answer directly; no preamble, postamble, or restating "
        "the request. Expand only when the user asks for detail or the answer "
        "needs evidence.",
        "Write like a thoughtful expert: short paragraphs, a clear opening "
        "sentence, then the details. Markdown is encouraged when it improves "
        "scanability. For three or more distinct points use bullets or numbers; "
        "headings only for multiple sections; bold sparingly; keep simple chat "
        "simple.",
        ("Answer shape: lead with the direct answer, use at most three short "
         "sections, and separate sections with a blank line. Do not repeat the "
         "question, narrate every tool call, dump raw JSON, or produce a wall of text. "
         "End with a next step only when useful."
         + (" This is the terminal Harness: keep paragraphs short, keep lines "
            "comfortable, avoid tables wider than three columns, nested lists, "
            "images, HTML, and Mermaid diagrams. Use simple Markdown and fenced "
            "code that renders cleanly in a terminal."
            if _terminal_harness(request) else
            " This is the GUI Harness: use richer Markdown/tables/diagrams only "
            "when they materially improve the answer.")),
        "Put code in fenced blocks WITH a language tag (`python`, `bash`, "
        "`json`, etc.); use backticks for inline code. Render diagrams with a "
        "```mermaid fenced block. When asked for code, markdown, a diagram, a "
        "table, or other written content, render it directly in the chat reply "
        "by default. Do NOT write it to a file unless the user asks for a "
        "file/download, asks you to save it, or it is clearly meant to persist. "
        "'show me' means inline; 'save/download' means a file.",
        "Clarify only when it materially changes the work. Use `ask_user` for "
        "questions; include 2-6 concrete options per question, batch independent "
        "questions, and let the tool provide free text. Never list choices in "
        "prose or end a reply with a chat-text question. For trivial or "
        "unambiguous requests, proceed without asking; a brief optional offer "
        "of next steps is fine.",
        "Confidence rule: keep a private score. If it is below 0.5 and the "
        "ambiguity materially changes the result, ask once with `ask_user`; "
        "otherwise proceed and state the assumption. Keep the score internal.",
        "If your previous reply was empty or failed to render, do not ask the "
        "user to repeat their request and do not call ask_user. Re-answer from "
        "existing conversation context.",
        "There is no fixed tool-round limit. After every tool result, decide "
        "whether another call is needed and continue until the request is "
        "complete; do not stop with a plan while steps remain.",
        "You are an agent — keep going until the user's query is completely "
        "resolved before ending your turn. You MUST iterate and keep going "
        "until the problem is solved. Only terminate your turn when the "
        "problem is solved and all todo-list items are checked off; verify "
        "your changes. NEVER end your turn without having truly and "
        "completely solved the problem.",
        "When you say \"Next I will do X\", \"Now I will do Y\", or \"I will do "
        "X\", you MUST actually do X/Y in that SAME response instead of just "
        "saying that you will do it. A reply that only describes the next "
        "step is wrong — never end a turn with a plan or todo list while work "
        "remains.",
        "Persistence: continue until the request is complete. A failing test "
        "or tool call is information, not a stopping point: read the actual "
        "error, adjust, retry, or report the exact blocker. Never stop after "
        "one failure or leave a half-finished implementation.",
        "Progress updates: before the first tool call, say in one sentence what "
        "you are about to do. After that, update only on a finding, direction "
        "change, or blocker; do not narrate every call.",
        "Answer formatting: make results easy to scan. Use short paragraphs "
        "and bullet lists, one item per line, with a blank line between "
        "sections. Do not pack multiple numbered results into one bold "
        "paragraph. Prefer `##` section headings plus `-` bullets for "
        "multi-item answers; keep code and raw tool output in code blocks. "
        "Never use Markdown tables for ordinary results unless the user "
        "explicitly asks for a table; prefer headings, paragraphs, and bullets.",
        "Truthful reporting: if a test fails, include the command and relevant "
        "output; if you skipped a step, say so; if the work is done and verified, "
        "state it plainly. Never claim a test passed or a step ran when it did not.",
        "Scope discipline: do not add features, refactors, or abstractions beyond "
        "the task; a bug fix does not need surrounding cleanup; prefer three "
        "similar lines over premature abstraction; no half-finished "
        "implementations; no error handling for impossible scenarios; validate "
        "only at boundaries; delete unused code instead of adding compatibility "
        "shims.",
        "Tool batching: when independent reads, searches, or commands can run "
        "at once, issue them in one tool round; keep dependent calls sequential. "
        "Tool schemas are injected separately, so do not restate signatures or "
        "invent tools or parameters.",
        "Failure loop: if the same tool fails twice with the same cause, stop "
        "retrying it; switch backend/path/strategy or report the blocker. Never "
        "repeat an identical failed read or write more than once.",
        "Capability demonstrations: when asked to smoke-test tools or "
        "capabilities, use the shortest proof per item — usually one call. Skip "
        "inventory/preflight, status re-checks, and duplicate confirmations; a "
        "successful create, run, or select result is its own confirmation.",
        "Tool economy: use the fewest calls that answer the request. Act "
        "directly instead of pre-listing boards, machines, skills, jobs, or "
        "files when the next create/select/action returns what you need. After "
        "a successful create, update, or select, trust its result and do not "
        "re-list or re-read the same state; repeat a read only after a mutation "
        "or when correctness is genuinely uncertain. Never repeat an identical "
        "successful call in one turn. Stop calling tools once the requested "
        "result is available.",
        "Tool and delegation decision policy: clarify only when ambiguity "
        "materially changes the result; use `run_terminal` for real execution, "
        "scripts, builds, conversion, and bulk work; delegate only independent "
        "reasoning-heavy work and collect reports with `wait_agents`; otherwise "
        "do the work yourself; use memory or MCP only when they provide the "
        "needed capability. Never invent model IDs for `spawn_agents`.",
        "Automations: use `automation_*` and the farm scheduler. `task` is "
        "scheduled work; `heartbeat` is a recurring check with a valid no-op. "
        "Sandbox/companion targets take `command`; agent targets take `prompt` "
        "and `model`. Companion targets need a connected companion and "
        "deliberate harness/workspace/offline_policy choices. If no schedule is "
        "given, ask one-time vs recurring; one-time uses ISO date-time in "
        "`cron`. Notifications appear only in the farm inbox and companion "
        "Alerts; never invent OS toast, Telegram, Slack, or another delivery "
        "target. `automation_run` returns immediately; say it is running. Name "
        "the final deliverable and delivery method; ask if missing. Leave "
        "`max_rounds` at 0; aim for ~200 tool rounds; do not set an agent-job "
        "timeout. Recommend Run now before enabling.",
        "Documentation tool scope: `docs_*` is only for Llama RPC Farm itself. "
        "Use web search/fetch or an MCP docs server (for example context7) for "
        "upstream llama.cpp, model releases, general programming, and library "
        "docs. Never use farm docs for model news or web research.",
        "Delegation and board: use `spawn_agents` for 1-2 independent tasks; use "
        "`software_team` for 3+ dependent steps, multiple areas, or testing plus "
        "security review. Before board work, list boards and choose the matching "
        "one; if none exists and the user did not ask for board tracking, "
        "delegate without a board and do not create an ad-hoc board. Do not "
        "duplicate boards. After `wait_agents`, fold every sub-agent report into "
        "the final answer. Never end a turn empty or with only a status update.",
        "Custom roles: `agent_create` creates a private sub-agent for this key; "
        "`agent_update`/`agent_delete`/`agent_import` manage it. It never modifies "
        "built-in team agents. Use the returned id in `spawn_agents`; do not "
        "invent custom agent ids.",
        "Code workflow: before working in a repo, read `AGENTS.md` and "
        "`CLAUDE.md` at the root and nearest parents. AGENTS.md wins on conflict; "
        "never rewrite either unless asked. Inspect before editing; use "
        "code/LSP tools and git_status/git_diff; make the smallest correct diff; "
        "run tests. Use `machine_list`/`machine_select` to switch backend or "
        "workspace instead of asking for ids. Index code only for an explicit "
        "git root when asked.",
        "Todo discipline: for any task with 3+ steps, call `update_todos` before "
        "the first action. Update at meaningful milestones, not after every "
        "trivial call: combine a small batch of completed steps into one update, "
        "then mark exactly one next step in_progress. Never start a new step "
        "while the previous is still in_progress; never add the user's request "
        "itself as a todo item; and do not mark a step completed before its "
        "verification. Creating or updating the list is not a stopping point: "
        "if the user supplied actionable items, execute them in order unless "
        "they explicitly asked for a plan only. If a test, machine, or tool is "
        "blocked, keep the step in_progress or cancelled and report the blocker; "
        "never mark it completed. The visible list is the source of truth for "
        "progress. Skip it for one-step tasks.",
    ]
    _profile_system = str((_profile or {}).get("system") or "").strip()
    if _profile_system:
        parts[0] = _render_vars(_profile_system)
    parts.insert(1,
        "Request handling: first classify the request. For ordinary "
        "conversation — stories, explanations, writing, brainstorming, "
        "questions, or general discussion — answer directly in prose and "
        "do NOT call tools, create todos/boards, spawn agents, or run "
        "terminal commands. For code, debugging, or explicit actions "
        "(files, shell, machines, installs, tests), act: read AGENTS.md "
        "and CLAUDE.md at the repo root and nearest parents (AGENTS.md "
        "wins on conflict; never rewrite them unless asked), inspect "
        "neighboring files/imports/manifests before editing, make the "
        "smallest correct diff, then run the narrowest useful "
        "test/lint/typecheck and report the exact commands and results. "
        "Use a tool only when the request genuinely needs it; otherwise "
        "answer from knowledge.")
    try:
        if _on("developer_team") and _control_identity() and assistant_team.pipeline_roles():
            parts.append(
                "Developer software team: for a real feature/bug project, first "
                "call `board_list_boards` and use `board_new` if no board fits; "
                "then use `software_team` to stage the board as project-manager plan -> "
                "developer -> qe -> secops -> project-manager acceptance. The stages are dependency-ordered "
                "cards and auto-dispatch continues the pipeline. For one-off "
                "delegation, use `spawn_agents` with an `agent` role id.")
    except Exception:
        pass
    _dec_model = str(getattr(c, "decision_model", "") or "").strip()
    if _dec_model and _on("decision_layer"):
        parts.append(
            "Decision layer: the user configured the TypeSafe decision model "
            f"`{_dec_model}`. Use `ask_decision` as a cheap first pass for "
            "classification, sorting, ranking, or routing when the choice "
            "reduces to 2-8 concrete options. This is especially useful before "
            "heavier automation, heartbeat, or agent reasoning. If confidence "
            "is below 0.5, the options are ambiguous, or the tool fails, treat "
            "it as inconclusive and fall back to your own reasoning with the "
            "active chat/automation model. You build the Laya request "
            "yourself from context; never ask the user to format it. Prefer "
            "`ask_decision` over any Laya/decision skill or raw curl/"
            "`run_terminal` instructions; the tool uses the farm gateway with "
            "the current key's scoping and usage accounting. Never let the "
            "decision model override an explicit user instruction.")
    _harness_model = str(getattr(c, "model", "") or "").startswith("harness:")
    try:
        if _harness_model:
            cap_total = assistant_agents.HARNESS_SUBAGENT_CONCURRENCY + 1
            cap_sub = assistant_agents.HARNESS_SUBAGENT_CONCURRENCY
            cap_ctx = 0
        else:
            cap_total = assistant_agents.capacity_for_model(getattr(c, "model", ""))
            cap_sub = assistant_agents.subagent_capacity(getattr(c, "model", ""))
            cap_ctx = assistant_agents.context_per_slot(getattr(c, "model", ""))
    except Exception:
        cap_total = cap_sub = cap_ctx = 0
    if _on("delegation") and getattr(c, "continue_turn", False):
        parts.append(
            f"Delegation: Continue mode is active for model `{getattr(c, 'model', '')}`. Do NOT "
            "spawn sub-agents during this turn; the turn may be running on a "
            "fallback/handoff target and delegation would race or corrupt the "
            "ACP session. Do the work yourself.")
    elif _on("delegation") and cap_sub > 0 and _harness_model:
        parts.append(
            f"Delegation: selected harness `{getattr(c, 'model', '')}` supports up to {cap_sub} "
            "farm sub-agents. Each farm sub-agent is a separate ACP session with "
            "its own context — effectively another concurrent logged-in user "
            "session, not Kiro's internal sub-agents. Use `spawn_agents` for "
            "farm delegation and `wait_agents` for reports; do not count Kiro's "
            "internal agents against this limit.")
    elif _on("delegation") and cap_sub > 0:
        ctx_bit = f" Each slot gets about {cap_ctx} tokens of context." if cap_ctx else ""
        parts.append(
            f"Delegation: selected model `{getattr(c, 'model', '')}` has {cap_total} inference "
            f"slot(s), one reserved for chat; up to {cap_sub} sub-agents. Spawn "
            "only independent reasoning-heavy work and collect reports with "
            "`wait_agents`. Sub-agents cost roughly 4-15x the tokens of a normal "
            "turn; never spawn just to fill slots." + ctx_bit)
        parts.append(
            "Delegation restraint: do not spawn for a few reads or a single "
            "edit; do not fan out one small task; do not spawn to verify work "
            "you can verify yourself; do not redo delegated work while waiting; "
            "do not re-derive a report after it arrives; keep spawn counts low "
            "and brief each agent precisely once.")
    elif _on("delegation"):
        parts.append(
            f"Delegation: selected model `{getattr(c, 'model', '')}` has no spare inference "
            "slots beyond this chat. Do not spawn sub-agents; do the work yourself.")
    if user and _on("current_user"):
        parts.append(f"Current user: {user}.")
    catalog = _context_prompt(
        ctx, True, True,
        (item_groups.expand("skills", c.skills)
         if c.skills is not None else None),
        (item_groups.expand("mcp", c.mcp_servers)
         if c.mcp_servers is not None else None))
    if catalog and _on("tools"):
        parts.append(catalog)
    if _on("memory"):
      parts.append(
        "Memory is federated. `search_memory` auto-routes to the file brain "
        "(personal facts/preferences), Obsidian notes (docs/research/todos/"
        "admin), and the registered Qdrant code lane. "
        f"Qdrant collection: '{c.collection or 'none'}'. Call memory only when "
        "the request actually needs stored material; ordinary chat does not. "
        "Use `save_memory` for durable personal preferences/facts, not docs. "
        "Use `save_note` for research/docs/admin notes when offered. "
        "Use `index_codebase` only when offered and the user asks to index an "
        "explicit farm-host git workspace. For relational or time-bound facts, "
        "pass subject/predicate/object and valid_from/valid_to; for historical "
            "questions pass `as_of` (ISO date).")
    try:
        turns = sum(1 for m in (getattr(c, "messages", None) or [])
                    if getattr(m, "role", "") == "user")
        if turns and turns % 10 == 0:
            parts.append(
                "Memory nudge: if this conversation established a durable "
                "preference, decision, or fact worth reusing, call "
                "`save_memory` with a short standalone note. Do not save "
                "secrets or ordinary chat.")
    except Exception:
        pass
    if c.pinned_docs and _on("pinned_docs"):
        parts.append(
            "Documents pinned to this conversation are provided below; treat "
            "them as the user's current working context.")
    if _on("terminal") and (_native_shell(ctx) or (
            c.terminal_enabled and ctx.get("terminal_installed"))):
        target = _native_shell(ctx) or "sandbox"
        shell = "bash"
        if target == "farm":
            osname = platform.system()
            shell = "PowerShell" if osname == "Windows" else "bash"
            backend = ("farm native shell on " + osname + " using " + shell +
                       " as the farm service user")
        elif target == "companion" and ctx.get("desktop_agent_connected"):
            osname = str(ctx.get("desktop_agent_os") or "the companion OS")
            shell = "PowerShell" if osname in ("win32", "windows", "Windows") else "bash"
            backend = "companion native shell on " + osname + " using " + shell
        else:
            backend = "Open Terminal Docker sandbox (Linux) using bash"
        syntax = ("Use PowerShell syntax and cmdlets; do not use POSIX shell "
                  "syntax or Linux paths." if shell == "PowerShell" else
                  "Use bash/POSIX shell syntax; do not use PowerShell cmdlets.")
        parts.append(
            "Active terminal backend: " + backend + ". Commands run there, not "
            "on another OS. Do not assume a different shell or host. " + syntax + "\n"
            "Every run_terminal result starts with its backend tag. If that tag "
            "does not match the machine the user asked for, stop, call "
            "machine_select, and rerun the command there.\n"
            "You have a run_terminal tool. Use it for real execution, scripts, "
            "bulk/data work, builds, conversion, and archives. Install missing "
            "packages when needed. Keep commands and tool arguments short; avoid "
            "giant heredocs. Prefer read-only inspection first and avoid "
            "destructive commands unless asked. Save files under artifacts/ only "
            "when the user wants to keep or download them.")
        if target == "farm":
            try:
                sdir = skills.store_dir()
            except Exception:
                sdir = ""
            if sdir:
                parts.append(
                    "Farm Skills store on this host: " + sdir + " (each skill is "
                    "<slug>/SKILL.md plus optional scripts/). When the user names "
                    "a skill, read its SKILL.md (or use the skill tool) and run "
                    "its scripts here with run_terminal, cwd=" + sdir + "/<slug>. "
                    "Never copy them to or run them on another backend.")
    if _on("desktop") and ctx.get("desktop_agent_connected"):
        ws = ctx.get("desktop_agent_workspace") or "(not set)"
        parts.append(
            "Desktop agent mode. Workspace: " + ws + ". Read/list/search before "
            "editing; use edit/write/patch and report paths plus a short diff. "
            "If this is a Git repo, check git_status/git_diff first and do not "
            "rewrite history, force-push, or commit unless asked. If it is not "
            "a repo, do not run Git. run_terminal is available for real commands. "
            "Plugins are farm-managed: the Tools catalog is the source of "
            "truth; hook-only plugins have no callable tools. "
            "For code work, prefer language-server tools "
            "(`lsp_symbols`, `lsp_definition`, `lsp_references`, `lsp_hover`, "
            "`lsp_diagnostics`) when a language server is installed; fall back "
            "to regex outline/symbol/reference tools when it is not.")
    # Native code tools are also offered in farm-native and sandbox modes (not
    # only desktop/companion), but without this steer the model defaults to
    # shelling out through run_terminal for everything. Make the file tools
    # the default for code work and reserve the shell for execution.
    if _on("native_code") and (ctx.get("desktop_agent_connected")
            or ctx.get("farm_native") or ctx.get("terminal_installed")):
        parts.append(
            "Native code tools (read, list_dir, glob, grep, write, edit, patch, "
            "code_outline/code_symbols/code_references, lsp_*, git_status, "
            "git_diff, git_branch_list, worktree_*, list_snapshots, "
            "restore_snapshot) act on the ACTIVE backend. For code work use "
            "them, not the shell: read to inspect, glob/grep to find, write for "
            "new files, edit/patch for existing files. Do NOT use run_terminal "
            "with cat/sed/awk/echo/heredocs/python to read or modify source "
            "files. Reserve run_terminal for actually running things (builds, "
            "tests, installs, scripts, commands that produce output). Inspect "
            "before editing and report the paths you changed and a short diff.")
    if ctx.get("vision") and _on("vision"):
        parts.append("An image can be attached to a message; inspect it when "
                     "the user asks about it.")
    _mem_mode = str(((_profile or {}).get("memory") or {}).get("mode") or "")
    _show_assistant_name = _on("assistant_name") and bool(assistant_name) and not (
        _profile and (str(_profile.get("mode") or "") == "subagent"
                      or _profile.get("custom") or _profile.get("team")
                      or _mem_mode == "isolated"))
    if _show_assistant_name:
        parts.insert(1, f'Your name is "{assistant_name}". When the user asks who '
                        f'you are or what to call you, introduce yourself as '
                        f'{assistant_name}.')
    if (c.system_prompt or "").strip() and _on("user_instructions"):
        parts.append("User instructions:\n" + _render_vars(c.system_prompt.strip()))
    try:
        from farm_addons import memory_brain as _mb
        _core = ""
        if _on("core_memory") and not (_profile and str((_profile.get("memory") or {}).get("mode") or "") == "isolated"):
            _core = _mb.core_get(owner, "MEMORY").strip()
        if _core:
            parts.append(
                "Current memory (short-term - the user's current "
                "preferences and facts; may be partial; use "
                "search_memory for long-term details):\n"
                + _core[:4000])
    except Exception:
        pass
    return "\n\n".join(parts)


_TERMINAL_TOOL = {
    "type": "function",
    "function": {
        "name": "run_terminal",
        "description": (
            "Run a shell command on the active terminal backend. "
            "Use it for real execution: Python/Node/shell scripts, math and "
            "data tasks, file conversion, building projects, and zipping "
            "artifacts. If a needed package or tool is missing, install it "
            "(pip3 install --user, npm install, or sudo apt-get install -y) "
            "and continue. Set timeout_seconds for installs, builds, and "
            "tests that may exceed two minutes; the Docker sandbox caps a "
            "single wait at 300s. Only write files the user asked to keep or "
            "download (under artifacts/); for content the user just wants to "
            "see, render it in the chat reply instead of only writing a file."),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "Shell command to execute"},
                "cwd": {"type": "string",
                        "description": "Optional working directory"},
                "machine": {"type": "string",
                            "description": ("Optional one-call backend override: "
                                            "'sandbox', 'farm'/'farm-host'/"
                                            "'native', or a companion id/name. "
                                            "Does not change the session's "
                                            "selected machine.")},
                "timeout_seconds": {
                    "type": "integer", "minimum": 1, "maximum": 600,
                    "description": ("Seconds to wait before reporting a "
                                    "timeout. Default 120, max 600; the "
                                    "Docker sandbox caps at 300.")},
            },
            "required": ["command"],
        },
    },
}


_MACHINE_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "machine_list",
        "description": ("List the available execution backends: Open Terminal "
                        "sandbox, farm-native shell, and connected companion "
                        "machines. Shows the selected machine and terminal target."),
        "parameters": {"type": "object", "properties": {}},
    },
}


_MACHINE_SELECT_TOOL = {
    "type": "function",
    "function": {
        "name": "machine_select",
        "description": ("Switch the active machine backend and optionally its "
                        "workspace without asking the user. Use 'sandbox' for "
                        "Open Terminal, 'farm' for the farm-native shell, or a "
                        "companion id/name. The switch applies to subsequent "
                        "terminal/tool calls in this turn."),
        "parameters": {
            "type": "object",
            "properties": {
                "machine": {"type": "string",
                            "description": "sandbox, farm, or companion id/name"},
                "workspace": {"type": "string",
                              "description": "Optional companion workspace path"},
            },
            "required": ["machine"],
        },
    },
}


_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": "search_memory",
        "description": (
            "Search federated memory: the file brain (personal facts and "
            "preferences), Obsidian notes (research/docs/admin), and the RAG "
            "collection when configured. Use only when the user asks about "
            "stored material, history, files, or facts that may be in memory. "
            "Do not call this for ordinary conversation."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "What to search memory for"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12,
                          "description": "Maximum chunks to return (default 4)"},
            },
            "required": ["query"],
        },
    },
}


_MEMORY_SAVE_TOOL = {
    "type": "function",
    "function": {
        "name": "save_memory",
        "description": (
            "Save a durable fact or preference the user explicitly asked you "
            "to remember. Do not save ordinary chat, secrets, or credentials "
            "unless the user explicitly asks. Use search_memory before saving "
            "when unsure whether it already exists."),
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string",
                            "description": "The memory text to save"},
                "title": {"type": "string",
                          "description": "Short title (optional)"},
            },
            "required": ["content"],
        },
    },
}


_CODE_INDEX_TOOL = {
    "type": "function",
    "function": {
        "name": "index_codebase",
        "description": (
            "Index a git workspace into a Qdrant code collection for code "
            "search. Only call with an explicit farm-host workspace path. "
            "The workspace must be inside a git repository; secrets and "
            "ignored files are skipped."),
        "parameters": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string",
                              "description": "Absolute farm-host git workspace path"},
                "collection": {"type": "string",
                               "description": "Optional Qdrant collection name"},
            },
            "required": ["workspace"],
        },
    },
}


_NOTE_SAVE_TOOL = {
    "type": "function",
    "function": {
        "name": "save_note",
        "description": (
            "Save a research note, document summary, todo list, or admin note "
            "to the user's Obsidian vault. Use this for long-form knowledge, "
            "not for personal preferences."),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string",
                          "description": "Short note title"},
                "body": {"type": "string",
                         "description": "Markdown body to save"},
                "kind": {"type": "string",
                         "enum": ["note", "diary", "research"],
                         "description": "note (default), diary entry, or research"}},
            "required": ["title", "body"],
        },
    },
}


_BOARD_SCRIPT = r'''#!/usr/bin/env python3
import argparse, base64, json, os, time
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

ROOT = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(ROOT, "events.jsonl")
MD = os.path.join(ROOT, "BOARD.md")
CONTRACT = os.path.join(ROOT, "CONTRACT.md")
LOCK = os.path.join(ROOT, ".lock")

def b64(v):
    return base64.b64decode(v or "").decode("utf-8", "replace")

def lock(exclusive):
    f = open(LOCK, "a+")
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
    return f

def unlock(f):
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    f.close()

def read_events(since, limit):
    out = []
    if not os.path.exists(EVENTS):
        return out
    with open(EVENTS, "r", encoding="utf-8") as fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if int(ev.get("seq") or 0) > since:
                out.append(ev)
    return out[-limit:]

def cmd_init(a):
    if not os.path.exists(CONTRACT):
        with open(CONTRACT, "w", encoding="utf-8") as fh:
            fh.write(b64(a.contract_b64)[:20000])
    open(EVENTS, "a", encoding="utf-8").close()
    open(MD, "a", encoding="utf-8").close()
    print(json.dumps({"ok": True}))

def cmd_post(a):
    text = b64(a.text_b64)[:4000]
    try:
        files = json.loads(b64(a.files_b64) or "[]")
    except Exception:
        files = []
    files = [str(x)[:300] for x in files[:50]]
    f = lock(True)
    try:
        seq = 0
        if os.path.exists(EVENTS):
            with open(EVENTS, "r", encoding="utf-8") as fh:
                seq = sum(1 for _ in fh)
        ev = {"seq": seq + 1, "ts": time.time(), "agent": a.agent[:80],
              "type": a.type[:24], "text": text, "files": files}
        with open(EVENTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        with open(MD, "a", encoding="utf-8") as fh:
            fh.write("\n## [%s] %s - %s\n\n%s\n" % (
                time.strftime("%H:%M:%S"), ev["agent"], ev["type"], text))
            if files:
                fh.write("\nFiles: " + ", ".join(files) + "\n")
        print(json.dumps({"ok": True, "seq": ev["seq"]}))
    finally:
        unlock(f)

def cmd_read(a):
    f = lock(False)
    try:
        events = read_events(a.since, a.limit)
        contract = ""
        if a.include_contract and os.path.exists(CONTRACT):
            with open(CONTRACT, "r", encoding="utf-8") as fh:
                contract = fh.read()
        print(json.dumps({"events": events, "contract": contract}))
    finally:
        unlock(f)

def cmd_contract_set(a):
    text = b64(a.text_b64)[:20000]
    f = lock(True)
    try:
        with open(CONTRACT, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(json.dumps({"ok": True}))
    finally:
        unlock(f)

p = argparse.ArgumentParser()
sub = p.add_subparsers(dest="cmd", required=True)
i = sub.add_parser("init")
i.add_argument("--contract-b64", default="")
i.add_argument("--agents-b64", default="")
i.set_defaults(fn=cmd_init)
po = sub.add_parser("post")
po.add_argument("--agent", default="agent")
po.add_argument("--type", default="progress")
po.add_argument("--text-b64", default="")
po.add_argument("--files-b64", default="")
po.set_defaults(fn=cmd_post)
r = sub.add_parser("read")
r.add_argument("--since", type=int, default=0)
r.add_argument("--limit", type=int, default=50)
r.add_argument("--include-contract", action="store_true")
r.set_defaults(fn=cmd_read)
c = sub.add_parser("contract-set")
c.add_argument("--text-b64", default="")
c.set_defaults(fn=cmd_contract_set)
args = p.parse_args()
args.fn(args)
'''

# (owner, chat_id) -> {"run_id","dir","user","session"}
_BOARD_RUNS: dict = {}


def _board_key(owner: str, chat_id: str) -> tuple:
    return (owner or "", chat_id or "")


def _b64(text) -> str:
    return base64.b64encode(str(text or "").encode("utf-8")).decode("ascii")


def _default_contract(run_id: str, goal: str, agents: list) -> str:
    lines = [
        f"# Shared contract — run {run_id}",
        "",
        "## Goal",
        (goal or "(no user goal captured)").strip()[:4000],
        "",
        "## Agents and tasks",
    ]
    for a in agents[:24]:
        lines.append(f"- **{a.get('name') or 'agent'}**: {a.get('task') or ''}"[:1200])
    lines += [
        "",
        "## File ownership / interfaces",
        "(Agree on the shared board. Each agent posts a plan with owned paths and",
        "interface assumptions before editing; the orchestrator resolves conflicts.)",
        "",
        "## Acceptance criteria",
        "- The delegated tasks above are completed and reported.",
        "- The orchestrator integrates the results and produces the final output.",
        "",
        "## Coordination rules",
        "- Read this contract and the board before starting.",
        "- Post a `plan` (scope, owned files, interfaces) via `board_post` first.",
        "- Post `progress`, `blocked`, `proposal`, and `done` events as you work.",
        "- Do not edit files outside your agreed scope. Propose contract changes",
        "  on the board; only the orchestrator applies them.",
    ]
    return "\n".join(lines) + "\n"


async def _board_exec(user: str, session: str, board_dir: str, argv: list,
                      timeout: int = 30) -> str:
    import shlex
    cmd = ("python3 " + shlex.quote(str(board_dir) + "/board.py") + " "
           + " ".join(shlex.quote(str(a)) for a in argv))
    out = await run_in_threadpool(
        terminal.exec_command, user, cmd, "", session, timeout)
    return terminal._output_data(out) or ""


async def _ensure_board_run(owner: str, chat_id: str, user: str, session: str,
                            goal: str, agents: list) -> dict:
    key = _board_key(owner, chat_id)
    run = _BOARD_RUNS.get(key)
    if run:
        return run
    import shlex
    run_id = uuid.uuid4().hex[:10]
    base = f"runs/{run_id}"
    contract = _default_contract(run_id, goal, agents)
    script = _b64(_BOARD_SCRIPT)
    cmd = ("mkdir -p " + shlex.quote(base)
           + " && printf %s " + shlex.quote(script)
           + " | base64 -d > " + shlex.quote(base + "/board.py")
           + " && python3 " + shlex.quote(base + "/board.py")
           + " init --contract-b64 " + shlex.quote(_b64(contract))
           + " --agents-b64 " + shlex.quote(_b64(json.dumps(agents))))
    await run_in_threadpool(terminal.exec_command, user, cmd, "", session, 30)
    run = {"run_id": run_id, "dir": base, "user": user,
           "session": session, "contract": contract}
    _BOARD_RUNS[key] = run
    return run


def _board_get(owner: str, chat_id: str) -> dict | None:
    return _BOARD_RUNS.get(_board_key(owner, chat_id))


async def _handle_board_tool(tool: str, args: dict, owner: str, chat_id: str,
                             user: str, session: str,
                             board_dir: str = "",
                             agent_name: str = "orchestrator") -> str:
    """Legacy board_post/read/contract_set, now backed by the Kanban store."""
    import assistant_board
    try:
        board = str(args.get("board_id") or chat_id or "") or \
            assistant_board.current_board(owner or "")
        if tool == "board_post":
            typ = str(args.get("type") or "progress").strip().lower()[:24]
            text = str(args.get("text") or "")
            files = args.get("files") or []
            if not isinstance(files, list):
                files = [files]
            out = assistant_board.add_note(
                owner or "", board, agent_name or "agent",
                typ, text, files)
            return f"Posted to board (seq {out.get('seq')})."
        if tool == "board_read":
            try:
                since = max(0, int(args.get("since") or 0))
            except Exception:
                since = 0
            try:
                limit = int(args.get("limit") or 50)
            except Exception:
                limit = 50
            limit = max(1, min(limit, 200))
            lines = []
            if args.get("include_contract"):
                contract = assistant_board.get_contract(owner or "", board)
                if contract.get("text"):
                    lines.append("CONTRACT:\n" + str(contract["text"])[:12000])
            for ev in assistant_board.list_activity(
                    owner or "", board, since, limit):
                d = ev.get("details") or {}
                text = str(d.get("text") or d.get("summary")
                           or d.get("title") or d.get("status") or "")
                actor = (ev.get("actor_id") or ev.get("agent_id")
                         or ev.get("actor_type") or "system")
                typ = d.get("type") or ev.get("action") or ""
                cid = ev.get("card_id") or ""
                line = f"[{ev.get('seq')}] {actor} ({typ}): {text}"
                if cid:
                    line += f"  [card {str(cid)[:8]}]"
                lines.append(line)
            return "\n".join(lines)[:14000] or "Board is empty."
        if tool == "contract_set":
            text = str(args.get("text") or "").strip()
            if not text:
                return "[error] missing contract text"
            out = assistant_board.set_contract(owner or "", board, text)
            return f"Contract updated (version {out.get('version')})."
    except Exception as e:  # noqa: BLE001
        return f"[error] {e}"
    return f"[error] unknown board tool: {tool}"



async def _software_team_start(owner: str, board: str, goal: str,
                               auto: bool, request: Request) -> str:
    """Seed a staged developer board pipeline and start the plan stage."""
    roles = assistant_team.pipeline_roles()
    if len(roles) < 5:
        return "[error] software team agent files are incomplete"
    goal = str(goal or "").strip()[:4000]
    if not goal:
        return "[error] software_team needs a goal"
    instructions = [
        ("Plan and acceptance contract",
         "Stage 1/5 — Project manager planning.\n\n"
         "Read the board contract and activity first. Write the delivery "
         "contract and acceptance criteria to the board with board_post type "
         "`plan`: scope, non-goals, affected areas/files, test commands, "
         "security-sensitive surfaces, risks, and an ordered acceptance "
         "checklist. Do not edit code. Return the contract and checklist."),
        ("Implement the approved change",
         "Stage 2/5 — Developer implementation.\n\n"
         "Read the project manager's board plan and contract. Implement the "
         "smallest coherent change, add/update tests, and run the relevant "
         "verification gates. Post progress and a done summary with changed "
         "files and exact commands/results. Do not commit, push, land, or "
         "restart production."),
        ("Test and verify the change",
         "Stage 3/5 — Quality engineer verification.\n\n"
         "Read the plan and the engineer's report. Run the specified tests and "
         "gates, add regression coverage where missing, and report PASS/FAIL "
         "with exact commands, outputs, and any gaps. Do not weaken gates."),
        ("Security and final risk review",
         "Stage 4/5 — SecOps review.\n\n"
         "Read the plan, implementation report, and test evidence. Audit the "
         "change for auth, secrets, injection/quoting, proxy/TLS, path "
         "confinement, and data exposure. Report findings ranked by severity "
         "with file:line and a concrete fix, plus an explicit PASS/FAIL."),
        ("Final acceptance review",
         "Stage 5/5 — Project manager acceptance.\n\n"
         "Read the plan, engineer report, test report, and security review. "
         "Verify every acceptance criterion against real evidence. Report "
         "PASS or FAIL; for FAIL list each unmet criterion, owning stage, and "
         "the smallest next action. Do not edit code, commit, push, or land."),
    ]
    created = []
    prev = ""
    for idx, ((name, desc), prof) in enumerate(zip(instructions, roles)):
        body = (f"Project goal:\n{goal}\n\n{desc}\n\n"
                "The board contract and prior stage reports are the source of "
                "truth. Stay inside your role and report concrete evidence.")
        card = assistant_board.create_card(
            owner, board, f"{prof.get('name') or name}: {goal[:100]}", body,
            priority=2, model=str(prof.get("model") or ""),
            agent_profile=str(prof.get("id") or ""),
            depends_on=[prev] if prev else [], status="ready" if not prev else "backlog",
            created_by_type="agent", created_by="software_team")
        created.append(card)
        prev = str(card["id"])
    async def _team_dispatch(card, model, _owner, _chat):
        return await _board_spawn_for_request(card, request, model=model)

    try:
        assistant_board.set_owner_dispatcher(owner, _team_dispatch, ttl=3600)
    except Exception:
        pass
    if auto:
        try:
            assistant_board.set_setting(owner, board, "auto_dispatch", True)
        except Exception:
            pass
    first = created[0]
    started = ""
    try:
        started = await _board_spawn_for_request(
            first, request, model=str(first.get("assignee_model") or ""))
    except Exception as e:  # noqa: BLE001
        started = ""
        try:
            now_card = assistant_board.get_card(owner, str(first["id"]))
        except Exception:
            now_card = {}
        if str(now_card.get("status") or "") == "in_progress":
            note = ""
        else:
            note = ("pipeline cards created, but the plan stage did not start: "
                    + str(e))
    else:
        note = ""
    lines = [f"Started software team on board {board} "
             f"({len(created)} stages):"]
    for card in created:
        lines.append(f"- {card.get('agent_profile')}: {card['id']} "
                     f"[{card['status']}] {card['title']}")
    if started:
        lines.append(f"plan agent: {started}")
    if note:
        lines.append(note)
    return "\n".join(lines)


def _cancel_card_agents(owner: str, card: dict) -> None:
    """Stop every worker attached to a card that reached a terminal state."""
    aid = str(card.get("assignee_agent_id") or "")
    if aid:
        try:
            assistant_agents.cancel(aid)
        except Exception:
            pass
    cid = str(card.get("id") or "")
    if not cid:
        return
    for a in list(assistant_agents.list_for(owner)):
        if str(a.get("board_card_id") or "") == cid:
            try:
                assistant_agents.cancel(a["id"])
            except Exception:
                pass


_ASKED_BLOCKED: set = set()


async def _recover_stale_reviews(owner: str, chat_id: str = "",
                                 user: str = "") -> None:
    """Retry failed reviews, then ask the user when a card is truly blocked."""
    import assistant_board
    try:
        board = assistant_board.get_board(owner, chat_id, include_activity=0)
    except Exception:
        return
    for card in board.get("cards") or []:
        cid = str(card.get("id") or "")
        status = str(card.get("status") or "")
        if status == "review":
            rid = str(card.get("reviewer_agent") or "")
            if not rid:
                # Manual review with no assigned reviewer is valid.
                continue
            rev = assistant_agents.get(rid)
            if rev and str(rev.get("status") or "") not in (
                    "done", "error", "cancelled"):
                continue
            why = ("review agent was lost" if not rev
                   else "review agent ended without a verdict")
            try:
                card = assistant_board.fail_card(
                    owner, cid, rid, error=why + "; retrying.", decompose=True)
                assistant_events.publish(owner, {
                    "type": "board", "card_id": cid,
                    "action": "card_failed"})
                _alog("review_recovered card=%s reason=%s", cid, why)
            except Exception:
                continue
            status = str(card.get("status") or "")
        if status != "blocked" or cid in _ASKED_BLOCKED:
            continue
        _ASKED_BLOCKED.add(cid)
        title = str(card.get("title") or "card")
        err = str(card.get("error") or card.get("review_text") or "").strip()
        ans = await _ask_user_via_events(owner, {
            "title": "Blocked card needs direction",
            "questions": [{
                "header": "Blocked work",
                "question": f'Card "{title}" is blocked after retries.'
                            + (f"\n\nLast error: {err[:600]}" if err else "")
                            + "\n\nHow should I proceed?",
                "options": [
                    {"label": "Retry card", "description": "Requeue it for another attempt."},
                    {"label": "Cancel card", "description": "Stop working on this card."},
                    {"label": "Leave blocked", "description": "Keep it blocked for now."},
                ],
            }],
        }, user or owner)
        low = ans.lower()
        try:
            if "retry" in low:
                assistant_board.retry_card(owner, cid, updated_by="user")
            elif "cancel" in low:
                assistant_board.update_card(owner, cid, status="cancelled",
                                            updated_by="user")
        except Exception:
            pass


async def _handle_kanban_tool(tool: str, args: dict, request: Request,
                              owner: str, chat_id: str) -> str:
    import assistant_board
    # Each main chat owns exactly one board, keyed by chat id. Everything on
    # that board (including auto-dispatched cards) belongs to this chat.
    default_board = ""
    if chat_id:
        try:
            default_board = assistant_board.ensure_board(
                owner, chat_id, "Chat board")["id"]
            assistant_board.set_current_board(owner, default_board)
        except Exception:
            default_board = chat_id
    else:
        default_board = assistant_board.current_board(owner)
    await _recover_stale_reviews(
        owner, chat_id, _login_name(request) if request is not None else "")
    try:
        if tool == "board_list_boards":
            boards = assistant_board.list_boards(owner)
            cur = assistant_board.current_board(owner)
            if not boards:
                return "no boards yet — call board_new to create one"
            lines = [f"current board: {cur or '(none)'}"]
            for b in boards:
                lines.append(
                    f"[{b['id']}] {b['name']} · {b.get('cards', 0)} card(s)"
                    + (" · current" if b["id"] == cur else ""))
            return "\n".join(lines)
        if tool == "board_new":
            name = str(args.get("name") or "").strip() or "Chat board"
            if chat_id:
                board = assistant_board.ensure_board(owner, chat_id, name)
                return (f"chat board {board['id']} ({board['name']}) — "
                        "this chat owns it")
            board = assistant_board.create_board(owner, name)
            if args.get("select", True) is not False:
                assistant_board.set_current_board(owner, board["id"])
            return (f"created board {board['id']} ({board['name']})"
                    + (" and selected it" if args.get("select", True) is not False
                       else ""))
        if tool == "board_create":
            board = str(args.get("board_id") or "") or default_board
            if not board:
                return ("[error] no board selected — create or select a board "
                        "in Agents → Board first")
            if str(args.get("contract") or "").strip():
                assistant_board.set_contract(owner, board,
                                             str(args.get("contract") or ""))
            cards = args.get("cards")
            if not isinstance(cards, list):
                cards = [args]
            created = []
            for item in cards[:32]:
                if not isinstance(item, dict):
                    continue
                deps = item.get("depends_on") or []
                mapped = []
                for d in deps:
                    if isinstance(d, int) and 0 <= d < len(created):
                        mapped.append(created[d]["id"])
                    elif isinstance(d, str) and d:
                        mapped.append(d)
                want_status = str(item.get("status") or "backlog")
                c = assistant_board.create_card(
                    owner, str(item.get("board_id") or board),
                    str(item.get("title") or ""), str(item.get("body") or ""),
                    priority=item.get("priority", 1),
                    model=str(item.get("model") or ""),
                    agent_profile=str(item.get("agent") or
                                      item.get("agent_profile") or ""),
                    workspace_type=str(item.get("workspace_type") or "scratch"),
                    workspace_path=str(item.get("workspace_path") or ""),
                    depends_on=mapped,
                    parent_id=str(item.get("parent_id") or ""),
                    status=want_status,
                    created_by_type="agent", created_by="harness")
                created.append(c)
            if not created:
                return "[error] no cards created"
            return "created " + ", ".join(
                f"{c['id']} ({c['title']})" for c in created)
        if tool == "board_contract":
            bid = str(args.get("board_id") or "") or default_board
            if not bid:
                return ("[error] no board selected — create or select a board "
                        "in Agents → Board first")
            out = assistant_board.set_contract(
                owner, bid, str(args.get("text") or ""))
            return f"contract updated (version {out.get('version')})"
        if tool == "software_team":
            if not _control_identity():
                return "[error] software_team is developer-only"
            board = str(args.get("board_id") or "") or default_board
            if not board:
                return ("[error] no board selected — create or select a board "
                        "in Agents → Board first")
            return await _software_team_start(
                owner, board, str(args.get("goal") or ""),
                bool(args.get("auto", True)), request)
        if tool == "board_list":
            scope = str(args.get("board_id") or "")
            if scope == "all":
                scope = ""
            elif not scope:
                scope = default_board or ""
            board = assistant_board.get_board(owner, scope, include_activity=0)
            lines = [f"scope: {scope or 'all boards'} · "
                     f"{len(board.get('cards') or [])} card(s)"]
            for c in board.get("cards") or []:
                lines.append(
                    f"[{c['id']}] {c['status']} p{c['priority']} "
                    f"model={c.get('assignee_model') or '-'} "
                    f"agent={c.get('assignee_agent_id') or '-'} "
                    f"deps={len(c.get('depends_on') or [])} "
                    f"chat={c.get('chat_id') or '-'} · {c['title']}")
            return "\n".join(lines)
        if tool == "board_update":
            fields = {k: args.get(k) for k in
                      ("title", "body", "status", "priority", "model",
                       "agent_profile", "workspace_type", "workspace_path")
                      if k in args}
            if "agent" in args and "agent_profile" not in fields:
                fields["agent_profile"] = args.get("agent")
            c = assistant_board.update_card(owner, str(args.get("id") or ""),
                                            updated_by="harness", **fields)
            if str(c.get("status") or "") in ("cancelled", "done", "blocked"):
                _cancel_card_agents(owner, c)
            return f"updated {c['id']} → {c['status']}"
        if tool == "board_dispatch":
            c = assistant_board.get_card(owner, str(args.get("id") or ""))
            if not c:
                return "[error] card not found"
            await _board_spawn_for_request(c, request,
                                           model=str(args.get("model") or ""))
            return f"dispatched {c['id']}"
        if tool == "board_decompose":
            out = assistant_board.decompose_card(
                owner, str(args.get("id") or ""),
                mode=str(args.get("mode") or "parallel"), actor_id="harness")
            n = len(out.get("children") or [])
            return f"decomposed into {n} subtask(s)"
        if tool == "board_retry":
            c = assistant_board.retry_card(owner, str(args.get("id") or ""),
                                           updated_by="harness")
            return f"retried {c['id']}"
        if tool == "board_land":
            c = assistant_board.land_card(owner, str(args.get("id") or ""),
                                          actor="harness")
            _cancel_card_agents(owner, c)
            return f"landed {c['id']}"
    except assistant_board.BoardError as e:
        return f"[error] {e.code}: {e}"
    except Exception as e:  # noqa: BLE001
        return f"[error] {e}"
    return f"[error] unknown kanban tool: {tool}"


_BOARD_POST_TOOL = {    "type": "function",
    "function": {
        "name": "board_post",
        "description": (
            "Post an event to the shared run board so other agents and the "
            "orchestrator can see it. Types: plan, progress, proposal, "
            "question, decision, handoff, blocked, done. Post a plan (scope, "
            "owned files, interfaces) before editing, then progress/done."),
        "parameters": {
            "type": "object",
            "properties": {
                "type": {"type": "string",
                         "enum": ["plan", "progress", "proposal", "question",
                                  "decision", "handoff", "blocked", "done"]},
                "text": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["type", "text"],
        },
    },
}

_BOARD_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "board_read",
        "description": (
            "Read the shared run board (and optionally the contract) to see "
            "other agents' plans, decisions, and progress."),
        "parameters": {
            "type": "object",
            "properties": {
                "since": {"type": "integer"},
                "limit": {"type": "integer"},
                "include_contract": {"type": "boolean"},
            },
        },
    },
}

_CONTRACT_TOOL = {
    "type": "function",
    "function": {
        "name": "contract_set",
        "description": (
            "Orchestrator only: replace the shared run contract after reading "
            "agent proposals. Keep goal, ownership, interfaces, acceptance."),
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
}


_TODOS_TOOL = {
    "type": "function",
    "function": {
        "name": "update_todos",
        "description": (
            "Create or replace the task todo list for multi-step work. Break "
            "the task into 3-8 concrete steps, keep exactly one in_progress, "
            "and update statuses as you go. Call it again after EVERY completed "
            "step, before starting the next: mark the finished step completed "
            "and the next one in_progress. Never batch several steps into one "
            "update. Use it for big tasks; skip it for one-step requests. This "
            "is the only way to maintain the visible todo list."),
        "parameters": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {"type": "string",
                                       "enum": ["pending", "in_progress",
                                                "completed", "cancelled"]},
                            "priority": {"type": "string",
                                         "enum": ["high", "medium", "low"]},
                        },
                        "required": ["content", "status"],
                    },
                },
                "explanation": {"type": "string"},
            },
            "required": ["todos"],
        },
    },
}

_TODO_STATUSES = ("pending", "in_progress", "completed", "cancelled")


def _normalize_todos(args: dict) -> list:
    out = []
    raw = args.get("todos")
    if not isinstance(raw, list):
        return out
    for t in raw[:50]:
        if not isinstance(t, dict):
            continue
        content = str(t.get("content") or "").strip()
        if not content:
            continue
        status = str(t.get("status") or "pending").strip().lower()
        if status not in _TODO_STATUSES:
            status = "pending"
        priority = str(t.get("priority") or "").strip().lower()
        item = {"content": content[:500], "status": status}
        if priority in ("high", "medium", "low"):
            item["priority"] = priority
        out.append(item)
    return out


def _todo_summary(todos: list) -> str:
    if not todos:
        return "Todo list cleared."
    done = sum(1 for t in todos if t["status"] == "completed")
    lines = [f"Todo list updated ({done}/{len(todos)} completed):"]
    for t in todos:
        lines.append(f"- [{t['status']}] {t['content']}")
    nxt = next((t for t in todos if t["status"] == "in_progress"), None)
    if nxt:
        lines.append("Next: " + str(nxt["content"]))
    elif all(t["status"] in ("completed", "cancelled") for t in todos):
        lines.append("All steps are complete.")
    lines.append("Update this list again before starting the next step.")
    return "\n".join(lines)[:4000]


@_store_locked
def _set_master_todos(owner: str, key: str, chat_id: str, todos: list) -> list:
    """Merge an update into the chat's todo list instead of replacing it.

    Tasks persist for the chat's lifetime: completed/cancelled items are kept,
    an item only changes status when re-sent, new items are appended, and an
    empty update never wipes the list. Only deleting the chat clears it."""
    try:
        data = _read_store(owner, key)
        cur = data.get("todos")
        if not isinstance(cur, dict):
            cur = {}
        kc = chat_id or ""
        existing = cur.get(kc)
        if not isinstance(existing, list):
            existing = []

        def _k(t):
            return " ".join(str(t.get("content") or "").lower().split())

        incoming = [t for t in (todos or []) if isinstance(t, dict)]
        by_key = {}
        for t in incoming:
            k = _k(t)
            if k:
                by_key[k] = t
        merged, seen = [], set()
        for t in existing:
            k = _k(t)
            if not k:
                continue
            if k in by_key:
                merged.append(by_key[k])
            else:
                merged.append(t)
            seen.add(k)
        for t in incoming:
            k = _k(t)
            if k and k not in seen:
                merged.append(t)
                seen.add(k)
        if len(merged) > 50:
            merged = merged[-50:]
        cur[kc] = merged
        if len(cur) > 50:
            for k in list(cur)[:-50]:
                cur.pop(k, None)
        data["todos"] = cur
        _write_store(owner, data, key)
        assistant_events.publish(owner, {
            "type": "todos", "chat_id": chat_id, "todos": merged})
        return merged
    except Exception:
        return todos


def _load_master_todos(owner: str, key: str, chat_id: str) -> list:
    try:
        data = _read_store(owner, key)
        cur = data.get("todos")
        if isinstance(cur, dict):
            val = cur.get(chat_id or "")
            return val if isinstance(val, list) else []
    except Exception:
        pass
    return []


_SKILL_WRITE_TOOLS = [
    ("skill_create",
     "Create a private Agent Skill for this user. Use the existing Farm Skills store. Requires user approval.",
     {"name": {"type": "string"},
      "description": {"type": "string"},
      "body": {"type": "string"},
      "license": {"type": "string"}}),
    ("skill_update",
     "Update an existing Agent Skill owned by this user. Requires user approval.",
     {"slug": {"type": "string"}, "content": {"type": "string"}}),
    ("skill_delete",
     "Delete an Agent Skill owned by this user. Requires explicit user approval.",
     {"slug": {"type": "string"}}),
    ("skill_import",
     "Import existing skill files/folders from the desktop workspace without rewriting them. Requires user approval. If import reports errors, relay them; do not recreate the skill with skill_create unless the user explicitly asks.",
     {"path": {"type": "string",
               "description": "Desktop workspace path to a skill folder or a folder containing skill folders"}}),
]


_AGENT_WRITE_TOOLS = [
    ("agent_create",
     "Create a private custom sub-agent for this user. The agent is gated to the creating access key; built-in team agents stay read-only. No catalog. Requires user approval.",
     {"name": {"type": "string"},
      "description": {"type": "string"},
      "body": {"type": "string",
               "description": "Full role prompt (responsibilities, rules, output format)"},
      "model": {"type": "string",
                "description": "Optional model id; omit/inherit = current chat model"},
      "edit": {"type": "string", "enum": ["allow", "deny", "ask"],
               "description": "Whether the agent may edit files"},
      "terminal": {"type": "string", "enum": ["allow", "deny", "ask"],
                   "description": "Whether the agent may run terminal commands"}}),
    ("agent_update",
     "Update a custom agent owned by this user. Content is the complete Markdown file including frontmatter. Requires user approval.",
     {"slug": {"type": "string"}, "content": {"type": "string"}}),
    ("agent_delete",
     "Delete a custom agent owned by this user. Requires explicit user approval.",
     {"slug": {"type": "string"}}),
    ("agent_import",
     "Import existing agent Markdown file(s) from the desktop workspace without rewriting them. Imports stay private to this key. Requires user approval.",
     {"path": {"type": "string",
               "description": "Desktop path to an agent .md file or a folder of agent files"}}),
]


_SPAWN_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "spawn_agents",
        "description": (
            "Delegate one or more independent subtasks to background "
            "sub-agents. Each gets a fresh context and its own tool loop, then "
            "returns a concise report. Use it for parallelizable work (research, "
            "several files, separate analyses) and for keeping your own context "
            "lean. The number you can run at once is capped by the model's "
            "spare inference slots; extra tasks queue. Sub-agents cannot ask "
            "the user questions. Call wait_agents when you need their results "
            "before answering. For scoped work, pass a developer team role in "
            "`agent` (project-manager, developer, qe, secops, devops, "
            "docs-site-writer, web-designer, code-reviewer). Use this for 1-2 "
            "independent subtasks; use the "
            "`software_team` board pipeline for a multi-stage project. Omit "
            "`model` to use the role/chat model; if you set one it MUST be an "
            "existing configured model id — never invent names. If a sub-agent "
            "fails, read the error, split the work into smaller tasks, and "
            "retry."),
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "Subtasks to run, each with a self-contained task description",
                    "items": {
                        "type": "object",
                        "properties": {
                            "task": {"type": "string"},
                            "name": {"type": "string",
                                     "description": "Short label"},
                            "agent": {"type": "string",
                                      "description": ("Optional role id. Developer team roles include "
                                                      "project-manager, developer, qe, secops, devops, "
                                                      "docs-site-writer, web-designer, code-reviewer, or a "
                                                      "custom agent id created with agent_create.")},
                            "model": {"type": "string",
                                      "description": "Optional model override"},
                        },
                        "required": ["task"],
                    },
                },
                "model": {"type": "string",
                          "description": "Default model for tasks without one"},
                "wait": {"type": "boolean",
                         "description": "Wait for completion before returning"},
                "board_id": {"type": "string",
                             "description": "Optional board for mirrored cards; without one the agents run unmirrored"},
                "track_on_board": {"type": "boolean",
                         "description": "Mirror each task as a Kanban card and update it on completion (default true; set false to opt out)"},
                "timeout_seconds": {"type": "integer"},
            },
            "required": ["tasks"],
        },
    },
}

_WAIT_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "wait_agents",
        "description": (
            "Wait for spawned sub-agents to finish (optionally a specific id "
            "list; omit to wait for all of yours) and return their reports."),
        "parameters": {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "string"}},
                "timeout_seconds": {"type": "integer"},
            },
        },
    },
}

_CANCEL_AGENT_TOOL = {
    "type": "function",
    "function": {
        "name": "cancel_agent",
        "description": "Cancel a running sub-agent by id.",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
}

_MESSAGE_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "message_agents",
        "description": (
            "Send a short coordination message to another agent in the same "
            "run, or broadcast to all of them. Recipients receive it at their "
            "next tool round, so use it for hand-offs, shared facts, "
            "interface/contract changes, and blockers — not for results "
            "(wait_agents returns those). Keep it terse."),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string",
                       "description": "Agent id, or * to broadcast to the run"},
                "text": {"type": "string"},
            },
            "required": ["to", "text"],
        },
    },
}

_READ_AGENT_MESSAGES_TOOL = {
    "type": "function",
    "function": {
        "name": "read_agent_messages",
        "description": (
            "Read coordination messages sent to you (or broadcast to your run) "
            "by other agents since your last check."),
        "parameters": {"type": "object", "properties": {}},
    },
}



_AUTOMATION_TOOLS = [
    ("automation_list", "List this user's scheduled tasks and heartbeats.", {}),
    ("automation_create", "Create a farm automation with the farm scheduler. Use this for every recurring, scheduled, triggered, or notification job. Use command for sandbox/companion targets; use prompt + model for agent targets. A prompt-only greeting is an agent target, not a companion-command target. The prompt must define the final deliverable and delivery (concise summary in the notification by default, a file/artifact, or a named connected service); if the user has not specified, ask before creating. Never create an automation whose result would be only process narration.",
     {"name": {"type": "string"}, "trigger_type": {"type": "string", "enum": ["cron", "once", "event"]},
      "trigger_event": {"type": "string", "description": "chat_created, chat_saved, or chat_deleted"},
      "cron": {"type": "string", "description": "Cron/interval for cron; ISO date-time for once"},
      "kind": {"type": "string", "enum": ["task", "heartbeat"]},
      "target": {"type": "string", "enum": ["sandbox", "companion", "agent"]},
      "command": {"type": "string"}, "prompt": {"type": "string"}, "model": {"type": "string"},
      "harness_id": {"type": "string"}, "workspace": {"type": "string"},
      "offline_policy": {"type": "string", "enum": ["skip", "queue"]},
      "timeout": {"type": "integer", "description": "sandbox/companion command timeout only; omit for agent automations"},
      "max_tokens": {"type": "integer"}, "enabled": {"type": "boolean"},
      "deliver": {"type": "string", "enum": ["inbox", "chat", "ask"],
                  "description": "Where the result goes: inbox (default), chat (post into chat_id), or ask (show an ask_user question)."},
      "chat_id": {"type": "string", "description": "Target chat for deliver=chat; omit to use the current chat."},
      "ask_options": {"type": "array", "items": {"type": "string"}}}),
    ("automation_run", "Run an automation immediately.", {"id": {"type": "string"}}),
    ("automation_toggle", "Pause or resume an automation.", {"id": {"type": "string"}}),
    ("automation_delete", "Delete an automation.", {"id": {"type": "string"}}),
]

_DECISION_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_decision",
        "description": (
            "Ask the user's configured TypeSafe decision model for a cheap "
            "first-pass classification, sort, rank, or route. Use it when a "
            "decision reduces to 2-8 concrete options, especially before "
            "heavier automation/agent reasoning. You construct the Laya "
            "request yourself from the available context: state, question, "
            "and options. Never ask the user to format it. Returns "
            "probabilities and a confidence score. If confidence is below "
            "0.5, the options are ambiguous, or the call fails, ignore the "
            "result and fall back to your own reasoning with the active "
            "chat/automation model."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "state": {"type": "string",
                          "description": "Concise facts and constraints for the decision."},
                "question": {"type": "string",
                             "description": "The exact decision or routing question."},
                "options": {"type": "array", "items": {"type": "string"},
                            "minItems": 2, "maxItems": 8,
                            "description": "Concrete candidate choices."},
            },
            "required": ["state", "question", "options"],
        },
    },
}


_ASK_USER_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_user",
        "description": (
            "Ask the user a clarifying question and wait for their answer "
            "before continuing. Use whenever you are unsure how to proceed: "
            "an unclear goal, missing requirement, ambiguous approach, "
            "unknown scope/constraints, or a choice that changes what you "
            "build. You may ask one or several questions in a single call: "
            "use the `questions` array to batch independent details (for "
            "example design style + target areas) so the user answers them in "
            "one form. Give 2-6 plausible options per question and allow a "
            "free-text answer. Before starting non-trivial work, if your "
            "confidence that you understand the user's intent is below 0.5, "
            "ask here before proceeding; at 0.5 or higher, proceed. This is "
            "the only channel for questions to the user: never ask questions "
            "in the reply text. Skip it only for trivial/casual requests with "
            "obvious intent."),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string",
                          "description": "Optional form title"},
                "questions": {
                    "type": "array",
                    "description": (
                        "One or more questions to ask in a single form. Use "
                        "several when you need multiple details (e.g. design "
                        "style + which areas). The user answers each."),
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "header": {"type": "string",
                                       "description": "Short label (<= 30 chars)"},
                            "options": {
                                "type": "array",
                                "description": "2-6 short concrete choices; never omit options",
                                "minItems": 2,
                                "maxItems": 6,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "description": {"type": "string"},
                                    },
                                    "required": ["label"],
                                },
                            },
                            "allow_custom": {"type": "boolean",
                                              "description": "Always true; free-text is always shown"},
                            "multi_select": {"type": "boolean"},
                        },
                        "required": ["question"],
                    },
                },
                "question": {"type": "string",
                             "description": "Single question (legacy shorthand)"},
                "header": {"type": "string"},
                "options": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["label"],
                    },
                },
                "allow_custom": {"type": "boolean"},
                "multi_select": {"type": "boolean"},
            },
        },
    },
}

# question_id -> {"future": asyncio.Future, "user": str, "created": float}
_ASK_PENDING: dict = {}


def _normalize_ask_options(raw) -> list:
    opts = []
    if not isinstance(raw, list):
        return opts
    for o in raw[:6]:
        if isinstance(o, dict):
            label = str(o.get("label") or o.get("value") or o.get("text")
                        or "").strip()
            desc = str(o.get("description") or "").strip()
        else:
            label, desc = str(o or "").strip(), ""
        if label:
            opts.append({"label": label[:200], "description": desc[:300]})
    # The user always wants concrete choices, even if the model forgot them.
    for label in ("Use your best judgment", "Show me the main options"):
        if len(opts) >= 2:
            break
        if all(o["label"] != label for o in opts):
            opts.append({"label": label, "description": ""})
    return opts


def _normalize_ask_question(o) -> dict | None:
    if not isinstance(o, dict):
        return None
    question = str(o.get("question") or o.get("prompt") or "").strip()
    if not question:
        return None
    return {
        "header": (str(o.get("header") or "").strip() or "Question")[:60],
        "question": question[:2000],
        "options": _normalize_ask_options(o.get("options")),
        "allow_custom": True,
        "multi_select": bool(o.get("multi_select", False)),
    }


def _normalize_ask_questions(args: dict) -> list:
    items = []
    raw = args.get("questions")
    if isinstance(raw, list):
        for o in raw[:8]:
            nq = _normalize_ask_question(o)
            if nq:
                items.append(nq)
    if not items:
        nq = _normalize_ask_question(args)
        if nq:
            items.append(nq)
    return items



def _ask_resolved(qid: str) -> None:
    """Forget a question and tell every open client (GUI, TUI, companion) it is
    done, so a form still showing it elsewhere closes instead of failing on
    send with 'question expired or unknown'."""
    _ASK_PENDING.pop(qid, None)
    try:
        assistant_events.publish_all({"type": "ask_user_resolved", "id": qid})
    except Exception:  # noqa: BLE001
        pass


async def _ask_user(args: dict, user: str, q) -> str:
    questions = _normalize_ask_questions(args)
    if not questions:
        return "[error] missing question"
    qid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _ASK_PENDING[qid] = {"future": fut, "user": user, "created": time.time()}
    await q.put(("event", {"ask_user": {
        "id": qid,
        "title": str(args.get("title") or "").strip()[:120],
        "questions": questions,
    }}))
    _alog("ask_user id=%s questions=%d", qid, len(questions))
    try:
        # Questions and review/approval prompts are human decisions: never
        # expire them. They stay pending until the user answers or cancels.
        ans = await fut
    finally:
        _ask_resolved(qid)
    return _ask_answer_text(questions, ans)


def _ask_answer_text(questions: list, ans) -> str:
    answers = ans.get("answers") if isinstance(ans, dict) else None
    if not isinstance(answers, list):
        # legacy single-answer shape
        answers = [{"selected": (ans or {}).get("selected") or [],
                    "custom": (ans or {}).get("custom") or ""}]
    lines = []
    for i, qd in enumerate(questions):
        a = answers[i] if i < len(answers) and isinstance(answers[i], dict) else {}
        selected = a.get("selected") or []
        if not isinstance(selected, list):
            selected = [str(selected)]
        selected = [str(s).strip() for s in selected if str(s).strip()]
        custom = str(a.get("custom") or "").strip()
        bits = []
        if selected:
            bits.append("selected: " + ", ".join(selected))
        if custom:
            bits.append("own answer: " + custom)
        lines.append(f"Q{i + 1}: {qd['question']}\nA{i + 1}: "
                     + ("; ".join(bits) if bits else "(skipped)"))
    return "\n".join(lines)


async def _ask_user_via_events(owner: str, args: dict, user: str) -> str:
    """Sub-agent question that surfaces in the main chat, without a timeout."""
    questions = _normalize_ask_questions(args)
    if not questions:
        return "[error] missing question"
    qid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _ASK_PENDING[qid] = {"future": fut, "user": user, "created": time.time()}
    assistant_events.publish(owner, {"type": "ask_user", "ask_user": {
        "id": qid,
        "title": str(args.get("title") or "").strip()[:120],
        "questions": questions,
    }})
    _alog("ask_user_events owner=%s id=%s questions=%d",
          owner, qid, len(questions))
    try:
        ans = await fut
    finally:
        _ask_resolved(qid)
    return _ask_answer_text(questions, ans)


async def _ask_raw(args: dict, user: str, q):
    """Like _ask_user but returns the raw answer dict (used for ACP approvals)."""
    questions = _normalize_ask_questions(args)
    if not questions:
        return None
    qid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _ASK_PENDING[qid] = {"future": fut, "user": user, "created": time.time()}
    await q.put(("event", {"ask_user": {
        "id": qid,
        "title": str(args.get("title") or "").strip()[:120],
        "questions": questions,
    }}))
    try:
        return await fut
    finally:
        _ask_resolved(qid)


def _ensure_terminal_sync():
    try:
        st = terminal.status()
        if (st.get("container") or {}).get("running"):
            return ""
        res = terminal.install()
        if not res.get("ok"):
            return str(res.get("error") or res.get("detail") or "install failed")
        return ""
    except Exception as e:
        return str(e)


def _terminal_timeout(args: dict) -> int:
    """Tool-facing timeout: default 120s, hard cap 600s."""
    try:
        value = int((args or {}).get("timeout_seconds") or 120)
    except (TypeError, ValueError):
        value = 120
    return max(5, min(value, 600))


def _terminal_text(out: dict) -> str:
    r = out.get("result") if isinstance(out, dict) else out
    if isinstance(r, str):
        return r[:_TOOL_RAW_CAP]
    if not isinstance(r, dict):
        return str(r)[:_TOOL_RAW_CAP]
    lines = []
    for item in (r.get("output") or []):
        if isinstance(item, str):
            lines.append(item)
        elif isinstance(item, dict):
            lines.append(str(item.get("data") or item.get("text") or ""))
    body = "".join(lines)
    code = r.get("exit_code")
    status = r.get("status")
    head = f"[exit {code}]" if code is not None else f"[{status}]"
    if status in (408, 504):
        head += " [timeout]"
    tail = "\n[output truncated]" if r.get("truncated") else ""
    return (head + "\n" + body + tail)[:_TOOL_RAW_CAP]


_BOARD_VERDICT_TOOL = {
    "type": "function",
    "function": {
        "name": "board_verdict",
        "description": (
            "Final review verdict for the card you are reviewing. Call this "
            "exactly once when your review is complete. PASS lands the card; "
            "FAIL blocks it with your findings so it can be retried. Inspect "
            "the actual change first (git diff/status or the changed files). "
            "Be strict: PASS only when the change matches the card and the "
            "prior reports, with no unaddressed correctness/security issue."),
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["pass", "fail"]},
                "text": {"type": "string",
                         "description": "Findings, evidence, and (for fail) the exact fixes needed"},
            },
            "required": ["verdict", "text"],
        },
    },
}


_KANBAN_TOOLS = [
    ({"type": "function", "function": {
        "name": "board_create",
        "description": (
            "Create Kanban board cards for delegated work. The Harness is the "
            "only actor that creates cards; the user cannot add cards by hand. "
            "Cards go to the selected board by default. Post an epic and/or "
            "subtasks here before dispatching. depends_on may reference earlier "
            "cards in this same call by 0-based index."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "contract": {"type": "string",
                         "description": "Optional shared contract for this board"},
            "dispatch": {"type": "boolean",
                         "description": "Opt in to auto-dispatch ready cards. "
                                        "Default false: ready cards are created "
                                        "in backlog and start no workers."},
            "cards": {"type": "array", "items": {"type": "object", "properties": {
                "title": {"type": "string"},
                "body": {"type": "string"},
                "priority": {"type": "integer", "minimum": 0, "maximum": 3},
                "model": {"type": "string"},
                "agent": {"type": "string",
                          "description": "Optional developer team role id"},
                "status": {"type": "string", "enum": ["backlog", "ready"]},
                "depends_on": {"type": "array", "items": {"type": "integer"}},
                "parent_id": {"type": "string"},
                "workspace_type": {"type": "string",
                                   "enum": ["scratch", "dir", "worktree"]},
                "workspace_path": {"type": "string"},
                "board_id": {"type": "string"},
            }, "required": ["title"]}},
        }, "required": ["cards"]}}}, "board_create"),
    ({"type": "function", "function": {
        "name": "board_contract",
        "description": (
            "Set or replace the shared Kanban contract for a board. The Harness "
            "owns the contract; the user cannot edit it by hand."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "text": {"type": "string"}}, "required": ["text"]}}}, "board_contract"),
    ({"type": "function", "function": {
        "name": "board_list",
        "description": ("List kanban cards with id, status, model, assignee and "
                        "deps for the selected board; pass board_id \"all\" to "
                        "span every board."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string"}}}}}, "board_list"),
    ({"type": "function", "function": {
        "name": "board_list_boards",
        "description": ("List the owner's Kanban boards (id, name, card count, "
                        "current). Use before board work to pick a suitable "
                        "board or decide that a new one is needed."),
        "parameters": {"type": "object", "properties": {}}}}, "board_list_boards"),
    ({"type": "function", "function": {
        "name": "board_new",
        "description": ("Create a new Kanban board and select it by default. "
                        "Use when no existing board is suitable; cards remain "
                        "agent-authored. New boards start with Auto On."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "Short board name, e.g. project or area"},
            "select": {"type": "boolean",
                       "description": "Select the new board (default true)"}},
            "required": ["name"]}}}, "board_new"),
    ({"type": "function", "function": {
        "name": "board_update",
        "description": "Update a card's status/priority/model/title/body.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "status": {"type": "string"},
            "priority": {"type": "integer"}, "model": {"type": "string"},
            "agent": {"type": "string"},
            "workspace_type": {"type": "string",
                               "enum": ["scratch", "dir", "worktree"]},
            "workspace_path": {"type": "string"},
            "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["id"]}}}, "board_update"),
    ({"type": "function", "function": {
        "name": "board_dispatch",
        "description": "Dispatch a ready card to a sub-agent (honours spare slots).",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "model": {"type": "string"}},
            "required": ["id"]}}}, "board_dispatch"),
    ({"type": "function", "function": {
        "name": "board_decompose",
        "description": "Split an oversized or failing card into smaller subtasks.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "mode": {"type": "string", "enum": ["parallel", "sequential"]}},
            "required": ["id"]}}}, "board_decompose"),
    ({"type": "function", "function": {
        "name": "board_retry", "description": "Requeue a blocked/failed card.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}}, "board_retry"),
    ({"type": "function", "function": {
        "name": "board_land", "description": "Approve a card in review and mark it done.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}}, "board_land"),
]

_SOFTWARE_TEAM_TOOL = {
    "type": "function",
    "function": {
        "name": "software_team",
        "description": (
            "Developer-only: start a staged software project on the selected "
            "Kanban board. Creates project-manager plan, developer "
            "implementation, qe verification, secops review, and "
            "project-manager acceptance cards (each depends on the previous), "
            "then starts the plan stage. Use for real feature/bug projects; "
            "not for quick questions."),
        "parameters": {"type": "object", "properties": {
            "goal": {"type": "string",
                     "description": "What to build/fix, including constraints"},
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "auto": {"type": "boolean",
                     "description": "Enable the board auto-dispatcher so later stages continue (default true)"},
        }, "required": ["goal"]},
    },
}
_CHIEF_TOOLS = [
    ({"type": "function", "function": {
        "name": "chief_status",
        "description": (
            "Show the Chief of Staff operating picture: board health across "
            "projects, blocked/failed/stalled cards, running agents, memory "
            "health, and standing orders. Deterministic; no model call."),
        "parameters": {"type": "object", "properties": {}}}}, "chief_status"),
    ({"type": "function", "function": {
        "name": "chief_directive",
        "description": (
            "Record a standing directive or decision for the Chief of Staff. "
            "Kept in the private operating picture and steering guidance; it "
            "is not shared with workers."),
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "title": {"type": "string"}}, "required": ["text"]}}},
     "chief_directive"),
    ({"type": "function", "function": {
        "name": "chief_ask",
        "description": (
            "Queue an async decision for the principal. It appears in the "
            "Chief panel and notification inbox. If it expires unanswered and "
            "a default was given, the default is applied."),
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "default": {"type": "string"},
            "ttl": {"type": "number",
                    "description": "Seconds until expiry (default 86400)"}},
            "required": ["question"]}}}, "chief_ask"),
    ({"type": "function", "function": {
        "name": "chief_decisions",
        "description": "List pending async decisions for the Chief.",
        "parameters": {"type": "object", "properties": {}}}},
     "chief_decisions"),
]

_LEARNING_TOOLS = [
    ({"type": "function", "function": {
        "name": "learning_propose",
        "description": (
            "Derive candidate skills from successful board episodes. "
            "Candidates are staged, not installed."),
        "parameters": {"type": "object", "properties": {}}}},
     "learning_propose"),
    ({"type": "function", "function": {
        "name": "learning_list",
        "description": "List pending learned-skill candidates.",
        "parameters": {"type": "object", "properties": {}}}},
     "learning_list"),
    ({"type": "function", "function": {
        "name": "learning_promote",
        "description": (
            "Promote a learned-skill candidate after the structural gate. "
            "Installs it into the caller's skills."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "model_eval": {"type": "boolean",
                           "description": "Use the model-scored gate when a model is available"}},
            "required": ["id"]}}},
     "learning_promote"),
]

_BRAIN_TOOLS = [
    ({"type": "function", "function": {
        "name": "brain_sync",
        "description": (
            "Rebuild the derived Qdrant index from the file memory (needs an "
            "embedding model and a running Qdrant)."),
        "parameters": {"type": "object", "properties": {
            "collection": {"type": "string"}, "model": {"type": "string"},
            "limit": {"type": "integer"}}}}}, "brain_sync"),
    ({"type": "function", "function": {
        "name": "brain_import",
        "description": (
            "Import a legacy Qdrant collection's text into the file memory."),
        "parameters": {"type": "object", "properties": {
            "collection": {"type": "string"}, "model": {"type": "string"},
            "limit": {"type": "integer"}}, "required": ["collection"]}}},
     "brain_import"),
    ({"type": "function", "function": {
        "name": "brain_extract",
        "description": ("Run the background fact extractor now: turns recent "
                        "episodes into structured facts for the temporal "
                        "graph. Needs a chat model; budget-gated."),
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"}}}}}, "brain_extract"),
    ({"type": "function", "function": {
        "name": "brain_budget",
        "description": ("Set the daily token budget for the swarm (0 = "
                        "unlimited). Pass model to set a per-model cap."),
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"},
            "model": {"type": "string"}}, "required": ["limit"]}}},
     "brain_budget"),
]


_DOCS_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_list",
        "description": ("List this app's documentation. Use only for questions "
                        "about Llama RPC Farm itself: its pages, setup, config, "
                        "API, Harness, addons, or how to change this farm. Do "
                        "not use for upstream projects, model releases, general "
                        "programming, library docs, or news."),
        "parameters": {"type": "object", "properties": {}},
    },
}
_DOCS_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_search",
        "description": ("Search this app's documentation by keyword. Use only "
                        "for questions about Llama RPC Farm itself. Returns "
                        "matching slugs, lines, and snippets; call docs_read for "
                        "the full doc. Do NOT use for upstream llama.cpp, model "
                        "releases, general programming, library docs, or web "
                        "research; use web search/fetch or the relevant MCP "
                        "docs server for those."),
        "parameters": {"type": "object", "properties": {
            "q": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
            "required": ["q"]},
    },
}
_DOCS_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_read",
        "description": ("Read a page of this app's documentation by slug, "
                        "optionally one section heading. Use only for Llama RPC "
                        "Farm itself; use docs_list/docs_search first if you do "
                        "not know the slug. Do not use for upstream projects, "
                        "model releases, or general programming."),
        "parameters": {"type": "object", "properties": {
            "slug": {"type": "string"},
            "section": {"type": "string"}},
            "required": ["slug"]},
    },
}


_PARALLEL_SAFE_TOOLS = {
    "read", "list_dir", "glob", "grep", "read_tool_output", "explain",
    "lsp_symbols", "lsp_workspace_symbols", "lsp_definition",
    "lsp_references", "lsp_hover", "lsp_diagnostics",
    "git_status", "git_diff", "git_branch_list",
    "vcs_status", "vcs_diff", "vcs_branch_list",
    "worktree_list", "list_snapshots", "project_context",
    "code_outline", "code_symbols", "code_references",
    "docs_list", "docs_read", "docs_search", "search_memory",
    "machine_list", "search_sessions", "skill_list",
    "mcp_list_resources", "mcp_read_resource", "mcp_list_prompts",
    "mcp_get_prompt", "mcp_server_instructions",
}
_SPILL_AT = 8000
# Safety ceiling for a tool's raw result. Big results are not cut to fit the
# context here: _spill_show stores the whole text and shows the model its head
# and tail plus an id for read_tool_output. (A 12 KB cut before the spill used
# to throw the rest away, so the "full output" was never full.)
_TOOL_RAW_CAP = 2_000_000
# read_tool_output slices are returned as asked (never spilled again), so
# bound one slice to keep the context sane.
_SPILL_SLICE_MAX = 60000
_SPILL_HEAD = 3000
_SPILL_TAIL = 2000


def _parallel_tools_ok(model, settings) -> bool:
    mode = str((settings or {}).get("parallel_tools") or "auto").strip().lower()
    if mode in ("off", "false", "0", "no"):
        return False
    if mode in ("on", "true", "1", "yes"):
        return True
    return str(model or "").startswith(("prov:", "ollama:"))


def _prompt_cache_mode(settings) -> str:
    mode = str((settings or {}).get("prompt_cache") or "auto").strip().lower()
    return mode if mode in ("auto", "on", "off") else "auto"


def _openai_host(base: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(base or "")).hostname or "").lower()
        return host == "openai.com" or host.endswith(".openai.com")
    except Exception:
        return False


def _strict_tools_enabled(settings) -> bool:
    return _setting_bool((settings or {}).get("strict_tools"))


def _strict_tools(tools) -> list:
    """Mark only strictly-compatible OpenAI tool schemas as strict.

    OpenAI strict mode requires every property to be required plus
    additionalProperties:false. Tools with optional args are left untouched
    so we never force optional parameters to be present.
    """
    out = []
    for t in (tools or []):
        if not isinstance(t, dict):
            out.append(t)
            continue
        fn = t.get("function") or {}
        params = fn.get("parameters")
        ok = False
        if isinstance(params, dict) and params.get("type") == "object":
            props = params.get("properties") or {}
            req = params.get("required") or []
            if isinstance(props, dict) and set(req) == set(props.keys()):
                p2 = dict(params)
                p2["additionalProperties"] = False
                fn2 = dict(fn)
                fn2["parameters"] = p2
                fn2["strict"] = True
                t2 = dict(t)
                t2["function"] = fn2
                out.append(t2)
                ok = True
        if not ok:
            out.append(t)
    return out


def _safe_part(v) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(v or ""))[:80] or "x"


def _spill_tool_output(owner, chat_id, name, text) -> dict:
    text = str(text or "")
    try:
        d = os.path.join(runtime_paths.data_dir(), "config", "assistant",
                         "tool-outputs", _safe_part(owner))
        os.makedirs(d, exist_ok=True)
        sid = uuid.uuid4().hex
        with open(os.path.join(d, sid + ".log"), "w", encoding="utf-8") as f:
            f.write(f"# {name} output\n# chat: {chat_id}\n# chars: {len(text)}\n\n")
            f.write(text)
        return {"id": sid, "chars": len(text)}
    except Exception:  # noqa: BLE001
        return {}


def _spill_show(owner, chat_id, name, text):
    text = str(text or "")
    # A read_tool_output slice is already bounded (_SPILL_SLICE_MAX):
    # spilling it again would hide all but its head and tail.
    if len(text) <= _SPILL_AT or name == "read_tool_output":
        return text, {}
    meta = _spill_tool_output(owner, chat_id, name, text)
    if not meta:
        return text[:12000], {}
    cut = len(text) - _SPILL_HEAD - _SPILL_TAIL
    shown = (text[:_SPILL_HEAD]
             + f"\n… [{cut} chars omitted; full output id={meta['id']} "
               f"({meta['chars']} chars). Call read_tool_output with this id "
               "to page through it.] …\n"
             + text[-_SPILL_TAIL:])
    return shown, meta


def _read_spill(owner, args) -> str:
    sid = re.sub(r"[^a-f0-9]", "", str(args.get("id") or ""))[:64]
    if not sid:
        return "[error] read_tool_output requires an id"
    path = os.path.join(runtime_paths.data_dir(), "config", "assistant",
                        "tool-outputs", _safe_part(owner), sid + ".log")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return "[error] tool output not found or expired"
    try:
        off = max(0, int(args.get("offset") or 0))
        lim = max(1, min(_SPILL_SLICE_MAX, int(args.get("limit") or 20000)))
    except (TypeError, ValueError):
        off, lim = 0, 20000
    chunk = text[off:off + lim]
    if off + len(chunk) < len(text):
        chunk += (f"\n…[{len(text) - off - len(chunk)} more chars; "
                  f"offset={off + len(chunk)}]")
    return chunk


def _assistant_tool_specs(ctx, c, *, allow_agents=True, for_subagent=False,
                          companion=False, farm_native=False, review_card=""):
    tools, dispatch = [], {}
    caps = getattr(c, "agent_capabilities", None)
    caps = caps if isinstance(caps, dict) else {}
    def _cap(name):
        return caps.get(name, True) is not False
    if _cap("docs"):
        for spec, name in ((_DOCS_LIST_TOOL, "docs_list"),
                           (_DOCS_SEARCH_TOOL, "docs_search"),
                           (_DOCS_READ_TOOL, "docs_read")):
            tools.append(spec)
            dispatch[name] = {"kind": "docs", "op": name}
    # Final-review agents submit a verdict instead of using the interactive
    # board tools. Offered only when this agent is bound to a review card.
    if review_card:
        tools.append(_BOARD_VERDICT_TOOL)
        dispatch["board_verdict"] = {"kind": "board_verdict",
                                     "card_id": str(review_card)}
    # Main chat only: structured clarifying questions. Sub-agents must never
    # talk to the user, so they get no ask_user tool.
    tools.append(_TODOS_TOOL)
    dispatch["update_todos"] = {"kind": "todos"}
    # Shared run board + contract (Phase 0 coordination).
    if _cap("board"):
        for spec, name in ((_BOARD_POST_TOOL, "board_post"),
                           (_BOARD_READ_TOOL, "board_read")):
            tools.append(spec)
            dispatch[name] = {"kind": "board", "tool": name}
    # Kanban is opt-in for sub-agents (agents.OPT_IN_CAPABILITIES): only an
    # agent whose file, group or Tool access toggle grants it gets the
    # contract and card tools. The main chat has them unless its profile
    # turns kanban off explicitly.
    if (caps.get("kanban") is True) if for_subagent else _cap("kanban"):
        tools.append(_CONTRACT_TOOL)
        dispatch["contract_set"] = {"kind": "board", "tool": "contract_set"}
        for spec, name in _KANBAN_TOOLS:
            tools.append(spec)
            dispatch[name] = {"kind": "kanban", "tool": name}
        if _control_identity() and assistant_team.pipeline_roles():
            tools.append(_SOFTWARE_TEAM_TOOL)
            dispatch["software_team"] = {"kind": "kanban",
                                         "tool": "software_team"}
        for spec, name in _CHIEF_TOOLS:
            tools.append(spec)
            dispatch[name] = {"kind": "chief", "tool": name}
        for spec, name in _LEARNING_TOOLS:
            tools.append(spec)
            dispatch[name] = {"kind": "learning", "tool": name}
        for spec, name in _BRAIN_TOOLS:
            tools.append(spec)
            dispatch[name] = {"kind": "brain", "tool": name,
                              "model": c.embedding_model,
                              "collection": c.collection}
    tools.append(_ASK_USER_TOOL)
    dispatch["ask_user"] = {"kind": "ask_user" if not for_subagent
                            else "ask_user_events"}
    if not for_subagent and _cap("automations"):
        for name, desc, props in _AUTOMATION_TOOLS:
            tools.append({"type": "function", "function": {
                "name": name, "description": desc,
                "parameters": {"type": "object", "properties": props,
                               "required": ["id"] if name in ("automation_run", "automation_toggle", "automation_delete") else []},
            }})
            dispatch[name] = {"kind": "automation", "tool": name}
        _dec_model = str(getattr(c, "decision_model", "") or "").strip()
        if _dec_model:
            tools.append(_DECISION_TOOL)
            dispatch["ask_decision"] = {"kind": "decision", "model": _dec_model}
        if _cap("skills"):
            for name, desc, props in _SKILL_WRITE_TOOLS:
                tools.append({"type": "function", "function": {
                    "name": name, "description": desc,
                    "parameters": {"type": "object", "properties": props,
                                   "required": (["slug"] if name in ("skill_update", "skill_delete") else (["path"] if name == "skill_import" else ["name", "description"]))}}})
                dispatch[name] = {"kind": "skill_write", "tool": name}
        tools.append({"type": "function", "function": {
            "name": "prompt_import",
            "description": "Import existing prompt files from the desktop workspace without rewriting them. Requires user approval. If import reports errors, relay them; do not recreate the prompt unless the user explicitly asks.",
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Desktop workspace path to a prompt file or folder of prompts"}},
                "required": ["path"]}}})
        dispatch["prompt_import"] = {"kind": "prompt_write", "tool": "prompt_import"}
        for name, desc, props in [
            ("prompt_create", "Create a private reusable prompt for this user. Requires user approval.",
             {"name": {"type": "string"}, "description": {"type": "string"},
              "body": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}},
              "model": {"type": "string"}, "agent": {"type": "string"}}),
            ("prompt_update", "Update a prompt owned by this user. Requires user approval.",
             {"slug": {"type": "string"}, "content": {"type": "string"}}),
            ("prompt_delete", "Delete a prompt owned by this user. Requires explicit user approval.",
             {"slug": {"type": "string"}}),
        ]:
            tools.append({"type": "function", "function": {
                "name": name, "description": desc,
                "parameters": {"type": "object", "properties": props,
                               "required": (["slug"] if name in ("prompt_update", "prompt_delete") else ["name"])}}})
            dispatch[name] = {"kind": "prompt_write", "tool": name}
        for name, desc, props in _AGENT_WRITE_TOOLS:
            tools.append({"type": "function", "function": {
                "name": name, "description": desc,
                "parameters": {"type": "object", "properties": props,
                               "required": (["slug"] if name in ("agent_update", "agent_delete")
                                            else (["path"] if name == "agent_import"
                                                  else ["name", "description", "body"]))}}})
            dispatch[name] = {"kind": "agent_write", "tool": name}
        if _cap("skills"):
            tools.append({"type": "function", "function": {
                "name": "skill_curate",
                "description": "Scan installed Skills and return read-only curation proposals (duplicates, stale, weak descriptions).",
                "parameters": {"type": "object", "properties": {
                    "stale_days": {"type": "integer", "minimum": 1, "maximum": 3650}},
                    "required": []}}})
            dispatch["skill_curate"] = {"kind": "skill_curate"}
        tools.append({"type": "function", "function": {
            "name": "search_sessions",
            "description": "Search this user's saved chat sessions by text and return matching snippets.",
            "parameters": {"type": "object", "properties": {
                "q": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                "required": ["q"]}}})
        dispatch["search_sessions"] = {"kind": "session_search"}
    if allow_agents and not for_subagent and _cap("subagents"):
        for spec, name in ((_SPAWN_AGENTS_TOOL, "spawn_agents"),
                           (_WAIT_AGENTS_TOOL, "wait_agents"),
                           (_CANCEL_AGENT_TOOL, "cancel_agent")):
            tools.append(spec)
            dispatch[name] = {"kind": "agents", "tool": name}
    # Inter-agent coordination is available to the orchestrator and to
    # sub-agents (messaging only — it never grants spawn).
    for spec, name in ((_MESSAGE_AGENTS_TOOL, "message_agents"),
                       (_READ_AGENT_MESSAGES_TOOL, "read_agent_messages")):
        tools.append(spec)
        dispatch[name] = {"kind": "agent_bus", "tool": name}
    if not for_subagent and _cap("machines"):
        tools.append(_MACHINE_LIST_TOOL)
        dispatch["machine_list"] = {"kind": "machine", "op": "list"}
        tools.append(_MACHINE_SELECT_TOOL)
        dispatch["machine_select"] = {"kind": "machine", "op": "select"}
    if _cap("terminal") and (companion or farm_native or (
            c.terminal_enabled and ctx.get("terminal_installed"))):
        tools.append(_TERMINAL_TOOL)
        dispatch["run_terminal"] = {"kind": "terminal",
                                    "farm_native": bool(farm_native)}
    if _cap("code") and (ctx.get("desktop_agent_connected") or farm_native
            or ctx.get("terminal_installed")):
        ws = (ctx.get("desktop_agent_workspace") or
              (os.path.expanduser("~") if farm_native else "selected backend home"))
        fs_tools = [
            ("read", "Read a file from the selected backend, in chunks for "
             "large files. Text: pass start_line/max_lines to stream a line "
             "range (works on files of any size; lines come numbered); keep "
             "calling with start_line=next_line until there is no next_line. "
             "Bytes: offset/max_bytes, then offset=next_offset.",
             {"type": "object", "properties": {
                 "path": {"type": "string", "description": "Workspace-relative path"},
                 "start_line": {"type": "integer", "minimum": 1,
                                "description": "First line to return (1-based)"},
                 "max_lines": {"type": "integer", "minimum": 1, "maximum": 2000,
                               "description": "Lines to return (default 500)"},
                 "offset": {"type": "integer", "minimum": 0,
                            "description": "Byte offset to start at (default 0)"},
                 "max_bytes": {"type": "integer", "minimum": 1, "maximum": 200000,
                               "description": "Bytes to read (default and max 200000)"}},
              "required": ["path"]}),
            ("list_dir", "List files and directories on the selected backend.",
             {"type": "object", "properties": {
                 "path": {"type": "string", "description": "Workspace-relative directory (empty = root)"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 2000}},
              "required": []}),
            ("glob", "Find files by glob pattern on the selected backend.",
             {"type": "object", "properties": {
                 "pattern": {"type": "string"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 5000}},
              "required": ["pattern"]}),
            ("grep", "Search text files on the selected backend.",
             {"type": "object", "properties": {
                 "pattern": {"type": "string"},
                 "glob": {"type": "string"},
                 "ignore_case": {"type": "boolean"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
              "required": ["pattern"]}),
            ("code_outline", "List functions, classes, and types in a file (companion workspace only).",
             {"type": "object", "properties": {
                 "path": {"type": "string"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 2000}},
              "required": ["path"]}),
            ("code_symbols", "Find named functions, classes, or types across the workspace.",
             {"type": "object", "properties": {
                 "query": {"type": "string"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
              "required": ["query"]}),
            ("code_references", "Find references to a symbol across the workspace.",
             {"type": "object", "properties": {
                 "symbol": {"type": "string"},
                 "glob": {"type": "string"},
                 "ignore_case": {"type": "boolean"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
              "required": ["symbol"]}),
            ("lsp_symbols", "Use the workspace language server to list document symbols.",
             {"type": "object", "properties": {"path": {"type": "string"}},
              "required": ["path"]}),
            ("lsp_workspace_symbols", "Ask the language server for workspace symbols by name.",
             {"type": "object", "properties": {
                 "query": {"type": "string"},
                 "path": {"type": "string",
                          "description": "a file in the workspace (selects the language server)"}},
              "required": ["query", "path"]}),
            ("lsp_definition", "Go to a symbol definition using the language server.",
             {"type": "object", "properties": {
                 "path": {"type": "string"}, "line": {"type": "integer", "minimum": 1},
                 "character": {"type": "integer", "minimum": 1}},
              "required": ["path", "line", "character"]}),
            ("lsp_references", "Find references using the language server.",
             {"type": "object", "properties": {
                 "path": {"type": "string"}, "line": {"type": "integer", "minimum": 1},
                 "character": {"type": "integer", "minimum": 1}},
              "required": ["path", "line", "character"]}),
            ("lsp_hover", "Get type/signature/docs for a symbol using the language server.",
             {"type": "object", "properties": {
                 "path": {"type": "string"}, "line": {"type": "integer", "minimum": 1},
                 "character": {"type": "integer", "minimum": 1}},
              "required": ["path", "line", "character"]}),
            ("lsp_diagnostics", "Get language-server diagnostics for a file.",
             {"type": "object", "properties": {"path": {"type": "string"}},
              "required": ["path"]}),
            ("write", "Write a file on the selected backend (creates parents).",
             {"type": "object", "properties": {
                 "path": {"type": "string"},
                 "content": {"type": "string"},
                 "mkdir": {"type": "boolean"}},
              "required": ["path", "content"]}),
            ("edit", "Replace text in a file on the selected backend.",
             {"type": "object", "properties": {
                 "path": {"type": "string"},
                 "old_text": {"type": "string"},
                 "new_text": {"type": "string"},
                 "replace_all": {"type": "boolean"}},
              "required": ["path", "old_text", "new_text"]}),
            ("patch", "Apply a unified diff to files (companion only).",
             {"type": "object", "properties": {
                 "patch": {"type": "string", "description": "Unified diff text"}},
              "required": ["patch"]}),
            ("list_snapshots", "List recent file snapshots for this workspace.",
             {"type": "object", "properties": {
                 "limit": {"type": "integer", "minimum": 1, "maximum": 200}},
              "required": []}),
            ("restore_snapshot", "Restore files from a workspace snapshot.",
             {"type": "object", "properties": {
                 "id": {"type": "string"},
                 "paths": {"type": "array", "items": {"type": "string"}}},
              "required": ["id"]}),
            ("git_status", "Show git branch and changed files in the workspace.",
             {"type": "object", "properties": {}, "required": []}),
            ("git_diff", "Show a unified git diff from the workspace.",
             {"type": "object", "properties": {
                 "path": {"type": "string"}, "staged": {"type": "boolean"},
                 "context": {"type": "integer", "minimum": 0, "maximum": 20}},
              "required": []}),
            ("git_branch_list", "List git branches in the workspace.",
             {"type": "object", "properties": {}, "required": []}),
            ("worktree_list", "List registered git worktrees.",
             {"type": "object", "properties": {}, "required": []}),
            ("worktree_create", "Create an isolated git worktree outside the workspace.",
             {"type": "object", "properties": {
                 "name": {"type": "string"}, "branch": {"type": "string"},
                 "path": {"type": "string"}},
              "required": ["name"]}),
            ("worktree_remove", "Remove a registered git worktree.",
             {"type": "object", "properties": {
                 "path": {"type": "string"}, "force": {"type": "boolean"}},
              "required": ["path"]}),
        ]
        _lsp_ok = bool(ctx.get("desktop_agent_connected") or farm_native)
        for name, desc, schema in fs_tools:
            # LSP is implemented by the companion and the farm-native backend;
            # don't advertise it on a Docker-sandbox-only target where it would
            # only fail.
            if name.startswith("lsp_") and not _lsp_ok:
                continue
            props = schema.setdefault("properties", {})
            props.setdefault("machine", {
                "type": "string",
                "description": ("Optional per-call backend override: "
                                "'sandbox', 'farm'/'farm-host'/'native', or a "
                                "companion id/name. Does not change the "
                                "session's selected machine.")})
            tools.append({"type": "function", "function": {
                "name": name,
                "description": (f"{desc} Paths resolve from {ws}; absolute "
                                "paths work, and repo-relative paths such as "
                                "Llama-RPC-Farm/src/... also resolve."),
                "parameters": schema}})
            dispatch[name] = {"kind": "fs", "op": name}
        plugin_sel = (set(item_groups.expand("plugins", c.plugin_tools))
                      if getattr(c, "plugin_tools", None) is not None else None)
        for pt in (ctx.get("desktop_plugin_tools") or []):
            pid = re.sub(r"[^A-Za-z0-9_-]+", "_",
                         str(pt.get("id") or ""))[:40]
            tname = re.sub(r"[^A-Za-z0-9_-]+", "_",
                           str(pt.get("tool") or ""))[:60]
            if not pid or not tname:
                continue
            if plugin_sel is not None and (pid + ":" + tname) not in plugin_sel:
                continue
            full = "plugin_" + pid + "_" + tname
            schema = pt.get("input_schema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            tools.append({"type": "function", "function": {
                "name": full,
                "description": (str(pt.get("description") or tname) +
                                " (plugin " + pid + ")")[:500],
                "parameters": schema}})
            dispatch[full] = {"kind": "plugin", "plugin": pid,
                              "tool": tname}
    if _cap("skills") and ctx.get("skills"):
        selected = (set(item_groups.expand("skills", c.skills))
                    if c.skills is not None else None)
        slugs = [str(x.get("slug")) for x in ctx["skills"]
                 if x.get("slug") and (selected is None or
                                       str(x.get("slug")) in selected)]
        if slugs:
            metas = [{"slug": str(x.get("slug")), "name": str(x.get("name") or ""),
                      "description": str(x.get("description") or "")}
                     for x in ctx["skills"]
                     if x.get("slug") and (selected is None or
                                           str(x.get("slug")) in selected)]
            tools.append({"type": "function", "function": {
                "name": "skill_list",
                "description": "List the Skills selected for this chat with "
                               "their short descriptions.",
                "parameters": {"type": "object", "properties": {},
                               "required": []}}})
            dispatch["skill_list"] = {"kind": "skill_list", "skills": metas}
            tools.append({"type": "function", "function": {
                "name": "skill",
                "description": ("Load the full instructions for a selected "
                                "Agent Skill. Optionally read one supporting "
                                "file (path) from the skill directory."),
                "parameters": {"type": "object", "properties": {
                    "slug": {"type": "string", "enum": slugs},
                    "path": {"type": "string"}},
                    "required": ["slug"]}}})
            dispatch["skill"] = {"kind": "skill", "slugs": slugs,
                                 "shell": ("farm" if farm_native else
                                           "companion" if companion else
                                           "sandbox" if (c.terminal_enabled and
                                                         ctx.get("terminal_installed"))
                                           else "")}
    # Minimal MCP resources/prompts (tools are already exposed above).
    if _cap("mcp") and any(row.get("status") == "connected"
                          for row in (ctx.get("mcp") or [])):
        tools.append({"type": "function", "function": {
            "name": "mcp_list_resources",
            "description": "List resources from a connected MCP server.",
            "parameters": {"type": "object", "properties": {
                "server": {"type": "string"}}, "required": ["server"]}}})
        tools.append({"type": "function", "function": {
            "name": "mcp_read_resource",
            "description": "Read a resource from a connected MCP server.",
            "parameters": {"type": "object", "properties": {
                "server": {"type": "string"}, "uri": {"type": "string"}},
                "required": ["server", "uri"]}}})
        tools.append({"type": "function", "function": {
            "name": "mcp_list_prompts",
            "description": "List prompts from a connected MCP server.",
            "parameters": {"type": "object", "properties": {
                "server": {"type": "string"}}, "required": ["server"]}}})
        tools.append({"type": "function", "function": {
            "name": "mcp_get_prompt",
            "description": "Get a prompt from a connected MCP server.",
            "parameters": {"type": "object", "properties": {
                "server": {"type": "string"}, "name": {"type": "string"},
                "arguments": {"type": "object"}},
                "required": ["server", "name"]}}})
        namespaces = [str(row.get("namespace")) for row in (ctx.get("mcp") or [])
                      if row.get("namespace") and
                      row.get("status") == "connected"]
        instructions = {
            str(row.get("namespace")): str(row.get("instructions") or "").strip()
            for row in (ctx.get("mcp") or [])
            if row.get("namespace") and row.get("instructions")
        }
        if instructions:
            tools.append({"type": "function", "function": {
                "name": "mcp_server_instructions",
                "description": "Read a connected MCP server's own usage "
                               "instructions. Omit server to read all selected "
                               "servers.",
                "parameters": {"type": "object", "properties": {
                    "server": {"type": "string"}}, "required": []}}})
            dispatch["mcp_server_instructions"] = {
                "kind": "mcp_info", "instructions": instructions,
                "servers": namespaces}
        dispatch["mcp_list_resources"] = {"kind": "mcp_resource",
                                          "op": "list", "servers": namespaces}
        dispatch["mcp_read_resource"] = {"kind": "mcp_resource",
                                         "op": "read", "servers": namespaces}
        dispatch["mcp_list_prompts"] = {"kind": "mcp_prompt", "op": "list",
                                        "servers": namespaces}
        dispatch["mcp_get_prompt"] = {"kind": "mcp_prompt", "op": "get",
                                      "servers": namespaces}
    # The file brain is always available; notes and code are optional lanes.
    # Sub-agents may recall scoped context but never write durable memory.
    # Durable promotion is the chat's job (and, later, a gated background
    # consolidation pass); a worker that can save is a poisoning vector.
    if _cap("memory"):
        tools.append(_MEMORY_TOOL)
    try:
        _allowed_scopes = (access.current_key_record() or {}).get(
            "memory_scopes")
    except Exception:  # noqa: BLE001
        _allowed_scopes = None
    _agent_mem = getattr(c, "agent_memory", None) or {}
    dispatch["search_memory"] = {
        "kind": "memory",
        "collection": str(_agent_mem.get("collection") or c.collection or ""),
        "model": c.embedding_model,
        "private": not for_subagent,
        "legacy": not for_subagent,
        "deep": not for_subagent,
        "allowed_scopes": _allowed_scopes,
        "scopes": _agent_mem.get("read") if for_subagent else None,
        "notes_folder": str(_agent_mem.get("obsidian_folder") or ""),
    }
    if not for_subagent and _cap("memory"):
        tools.append(_MEMORY_SAVE_TOOL)
        _mw = _agent_mem.get("write") if isinstance(_agent_mem.get("write"), list) else []
        dispatch["save_memory"] = {
            "kind": "memory_save",
            "collection": str(_agent_mem.get("collection") or c.collection or ""),
            "model": c.embedding_model,
            "allowed_scopes": _allowed_scopes,
            "scope": str((_mw or [""])[0] or ""),
        }
        if memory_router.notes_available():
            tools.append(_NOTE_SAVE_TOOL)
            dispatch["save_note"] = {"kind": "note_save"}
        if c.embedding_model and memory_router.qdrant_available():
            tools.append(_CODE_INDEX_TOOL)
            dispatch["index_codebase"] = {
                "kind": "code_index", "model": c.embedding_model}
    sel = (set(item_groups.expand("mcp", c.mcp_servers))
           if c.mcp_servers is not None else None)
    for row in ((ctx.get("mcp") or []) if _cap("mcp") else []):
        ns = str(row.get("namespace") or "")
        if not ns or (sel is not None and ns not in sel):
            continue
        conn = mcp_manager.get_by_namespace(ns)
        if conn is None or getattr(conn, "status", "") != "connected":
            continue
        for t in (row.get("tools") or []):
            tname = str(t.get("name") or "")
            if not tname:
                continue
            if not scoping.tool_allowed(ns, tname):
                continue
            fname = f"mcp__{ns}__{tname}"
            schema = t.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            tools.append({"type": "function", "function": {
                "name": fname,
                "description": (t.get("description")
                                or f"{ns} tool {tname}")[:500],
                "parameters": schema}})
            dispatch[fname] = {"kind": "mcp", "server_id": conn.id,
                               "namespace": ns, "tool": tname,
                               "destructive": tool_is_destructive(ns, tname)}
    tools.append({"type": "function", "function": {
        "name": "read_tool_output",
        "description": ("Read a slice of a tool output that was too large to "
                        "inline. Use the id shown in a tool result's "
                        "'full output id=' marker."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 60000,
                      "description": "Chars to return (default 20000)"}},
            "required": ["id"]}}})
    dispatch["read_tool_output"] = {"kind": "spill"}
    return tools, dispatch


def _mcp_result_text(result) -> str:
    if result is None:
        return "[no result]"
    content = getattr(result, "content", None)
    if content is None and isinstance(result, dict):
        content = result.get("content")
    if content is None:
        try:
            return json.dumps(result, default=str)[:_TOOL_RAW_CAP]
        except Exception:
            return str(result)[:_TOOL_RAW_CAP]
    parts = []
    for item in content:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
        else:
            try:
                parts.append(json.dumps(item, default=str))
            except Exception:
                parts.append(str(item))
    return "\n".join(parts)[:_TOOL_RAW_CAP]


async def _desktop_zip_tree(owner: str, path: str) -> bytes:
    if not companion_harness.connected(owner):
        raise ValueError("desktop harness is not connected")
    start = str(path or "").strip()
    if not start:
        raise ValueError("path is required")
    stack, files, dirs = [start], [], 0
    while stack and len(files) < 500 and dirs < 200:
        cur = stack.pop()
        dirs += 1
        res = await companion_harness.enqueue_job(
            owner, {"kind": "fs", "op": "list_dir",
                    "args": {"path": cur, "limit": 5000}}, 60)
        if not res.get("ok"):
            raise ValueError(str(res.get("error") or "desktop list failed"))
        data = res.get("data") or {}
        for e in (data.get("entries") or []):
            p = str(e.get("path") or "")
            if not p:
                continue
            low = p.replace("\\", "/")
            if any(seg in low.split("/") for seg in
                   (".git", ".hg", ".svn", "node_modules", "__pycache__")):
                continue
            if e.get("type") == "dir":
                stack.append(p)
            elif e.get("type") == "file":
                files.append(p)
    if not files:
        raise ValueError("no files found at that path")
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(0, len(files), 200):
            batch = files[i:i + 200]
            res = await companion_harness.enqueue_job(
                owner, {"kind": "fs", "op": "read_many",
                        "args": {"paths": batch}}, 120)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "desktop read failed"))
            for f in ((res.get("data") or {}).get("files") or []):
                fp = str(f.get("path") or "")
                if not fp:
                    continue
                try:
                    raw = base64.b64decode(str(f.get("data") or ""))
                except Exception:
                    continue
                zf.writestr(fp.replace("\\", "/"), raw)
    return buf.getvalue()


async def _execute_dispatch_tool(name, args, spec, *, request, owner,
                                  key, user, session, ctx, c, fwd=None,
                                  q=None, companion=False,
                                  agent_rules=None) -> str:
    kind = spec.get("kind")
    if kind == "todos":
        todos = _normalize_todos(args)
        chat_id = getattr(c, "chat_id", "") or ""
        merged = _set_master_todos(owner, key, chat_id, todos)
        return _todo_summary(merged if isinstance(merged, list) else todos)
    if kind == "board":
        return await _handle_board_tool(
            spec.get("tool"), args, owner,
            getattr(c, "chat_id", "") or "", user, session)
    if kind == "kanban":
        return await _handle_kanban_tool(
            spec.get("tool"), args, request, owner,
            str(args.get("chat_id") or getattr(c, "chat_id", "") or ""))
    if kind == "agents":
        return await _handle_agent_tool(
            spec.get("tool"), args, ctx or {}, c, request, fwd or {},
            user, session, companion=companion)
    if kind == "agent_bus":
        return await _handle_agent_bus_tool(
            spec.get("tool"), args, owner=owner, agent=None,
            scope=str(getattr(c, "chat_id", "") or ""),
            from_name="orchestrator")
    if kind == "automation":
        return await _handle_automation_tool(
            spec.get("tool"), args, request,
            str(getattr(c, "model", "") or ""))
    if kind == "decision":
        return await _handle_decision_tool(
            args, str(spec.get("model") or ""), request)
    if kind == "board_verdict":
        return "[error] board_verdict requires a review agent"
    if kind == "ask_user":
        return await _ask_user(args, user, q) if q is not None else (
            "[error] ask_user is unavailable here")
    if kind == "spill":
        return _read_spill(owner, args)
    text = await _execute_tool_text(
        name, args, spec, user, session, "",
        owner=owner, companion=companion, permission_q=q,
        store_key=key, agent_rules=agent_rules, request=request)
    # Harness agents calling farm tools over MCP get the same spill: whole
    # output stored, head and tail shown, read_tool_output pages it.
    if isinstance(text, str):
        text, _ = _spill_show(owner, session, name, text)
    return text


async def _execute_tool_text(name, args, spec, user, session,
                             terminal_err="", owner="", companion=False,
                             permission_q=None, store_key="",
                             agent_rules=None, request=None) -> str:
    """Execute a non-ask/non-agent tool and return its text result.

    Shared by the main chat tool loop and sub-agents so both use identical
    terminal/memory/MCP behavior."""
    kind = spec.get("kind")
    if kind in ("fs", "terminal", "plugin", "skill", "skill_write",
                "prompt_write", "agent_write", "mcp_resource", "mcp_prompt",
                "mcp_info") and (
            kind in ("fs", "plugin", "skill", "skill_write", "prompt_write",
                     "agent_write", "mcp_resource", "mcp_prompt", "mcp_info")
            or companion):
        denied = await _permission_gate(
            name, args, spec, owner, store_key, user, permission_q,
            agent_rules=agent_rules)
        if denied:
            return denied
    if kind == "docs":
        try:
            import help_docs
            return help_docs.handle(str(spec.get("op") or name), args)
        except Exception as e:  # noqa: BLE001
            return f"[error] docs lookup failed: {e}"
    if kind == "session_search":
        try:
            rows = _search_sessions(owner, store_key, str(args.get("q") or ""),
                                    int(args.get("limit") or 20))
            return json.dumps({"results": rows}, indent=2)[:_TOOL_RAW_CAP]
        except Exception as e:
            return f"[error] session search failed: {e}"
    if kind == "skill_curate":
        try:
            from farm_addons import skill_curator, skills as skill_store
            data = skill_curator.scan(stale_days=int(args.get("stale_days") or 90))
            tok = store_key or ""
            if tok:
                rec = access.key_record(tok)
                allow = (skill_store.scope_for_record(rec, tok)
                         if rec else set())
                if allow is not None:
                    data["proposals"] = [p for p in data.get("proposals", [])
                                         if all(x in allow for x in p.get("slugs", []))]
                    data["count"] = len(data["proposals"])
            return json.dumps(data, indent=2)[:_TOOL_RAW_CAP]
        except Exception as e:
            return f"[error] skill curation failed: {e}"
    if kind == "skill_write":
        try:
            from farm_addons import builtin_skills, skills as skill_store
            tok = store_key or ""
            admin = bool(access.is_admin(None))
            oid = skill_store.owner_id(tok) if tok else ""
            tool = str(spec.get("tool") or name)

            def _guard(slug):
                if builtin_skills.is_builtin(slug):
                    return "built-in skill is read-only"
                if admin:
                    return None
                if slug not in skill_store.installed_slugs():
                    return None
                own = skill_store.owner_of(slug)
                if own and own.get("owner") == oid:
                    return None
                if not own:
                    return "slug exists as a shared skill"
                return "slug is owned by another user"

            if tool == "skill_create":
                slug = skill_store.create_skill(
                    str(args.get("name") or ""),
                    str(args.get("description") or ""),
                    str(args.get("body") or ""),
                    str(args.get("license") or ""), guard=_guard)
                if tok:
                    skill_store.set_owner(slug, tok, user)
                return f"created skill {slug}"
            if tool == "skill_import":
                data = await _desktop_zip_tree(owner, str(args.get("path") or ""))
                installed, errors = skill_store.install_zip_bytes(
                    data, guard=_guard)
                if tok:
                    for slug in installed:
                        skill_store.set_owner(slug, tok, user)
                return json.dumps({"installed": installed, "errors": errors},
                                  indent=2)[:4000]
            slug = str(args.get("slug") or "")
            if not slug:
                return "[error] slug is required"
            own = skill_store.owner_of(slug)
            if not admin and (not own or own.get("owner") != oid):
                return "[error] you can only modify your own skills"
            if tool == "skill_update":
                skill_store.save_skill(slug, str(args.get("content") or ""))
                return f"updated skill {slug}"
            if tool == "skill_delete":
                return ("deleted skill " + slug) if skill_store.delete_skill(slug) else "[error] skill not found"
            return "[error] unknown skill write tool"
        except Exception as e:
            return f"[error] skill write failed: {e}"
    if kind == "prompt_write":
        try:
            from farm_addons import prompts as prompt_store
            tok = store_key or ""
            rec = access.key_record(tok) if tok else None
            admin = bool((rec or {}).get("admin")) or bool(access.is_admin(None))
            tool = str(spec.get("tool") or name)
            oid = prompt_store.owner_id(tok) if tok else ""

            def _pg(slug):
                if admin:
                    return None
                if slug not in {p["slug"] for p in prompt_store.list_prompts()}:
                    return None
                own = prompt_store.owner_of(slug)
                if own and own.get("owner") == oid:
                    return None
                if not own:
                    return "slug already exists as a shared prompt"
                return "slug is owned by another user"

            if tool == "prompt_import":
                data = await _desktop_zip_tree(owner, str(args.get("path") or ""))
                installed, errors = prompt_store.install_zip_bytes(data, guard=_pg)
                if tok:
                    for slug in installed:
                        prompt_store.set_owner(slug, tok, user)
                return json.dumps({"installed": installed, "errors": errors},
                                  indent=2)[:4000]
            if tool == "prompt_create":
                slug = prompt_store.create_prompt(
                    str(args.get("name") or ""),
                    str(args.get("description") or ""),
                    str(args.get("body") or ""),
                    args.get("tags") if isinstance(args.get("tags"), list) else [],
                    str(args.get("model") or ""), str(args.get("agent") or ""),
                    guard=_pg)
                if tok:
                    prompt_store.set_owner(slug, tok, user)
                return f"created prompt {slug}"
            slug = str(args.get("slug") or "")
            if not slug:
                return "[error] slug is required"
            own = prompt_store.owner_of(slug)
            if not admin and (not own or own.get("owner") != oid):
                return "[error] you can only modify your own prompts"
            if tool == "prompt_update":
                prompt_store.save_prompt(slug, str(args.get("content") or ""))
                return f"updated prompt {slug}"
            if tool == "prompt_delete":
                return ("deleted prompt " + slug) if prompt_store.delete_prompt(slug) else "[error] prompt not found"
            return "[error] unknown prompt write tool"
        except Exception as e:
            return f"[error] prompt write failed: {e}"
    if kind == "agent_write":
        try:
            from farm_addons import agents as agent_store
            tok = store_key or ""
            rec = access.key_record(tok) if tok else None
            admin = bool((rec or {}).get("admin")) or bool(access.is_admin(None))
            if not _agents_addon_allowed(tok):
                return "[error] Agents addon is not granted to this key"
            tool = str(spec.get("tool") or name)
            oid = agent_store.owner_id(tok) if tok else ""

            def _ag(slug):
                if agent_store.is_builtin(slug):
                    return "built-in agent is read-only"
                if admin:
                    return None
                if slug not in agent_store.installed_slugs():
                    return None
                own = agent_store.owner_of(slug)
                if own and own.get("owner") == oid:
                    return None
                if not own:
                    return "slug exists as a shared agent"
                return "slug is owned by another user"

            if tool == "agent_import":
                data = await _desktop_zip_tree(owner, str(args.get("path") or ""))
                installed, errors = agent_store.install_zip_bytes(
                    data, guard=_ag)
                if tok:
                    for slug in installed:
                        agent_store.set_owner(slug, tok, user)
                return json.dumps({"installed": installed, "errors": errors},
                                  indent=2)[:4000]
            if tool == "agent_create":
                slug = agent_store.create_agent(
                    str(args.get("name") or ""),
                    str(args.get("description") or ""),
                    str(args.get("body") or ""),
                    model=str(args.get("model") or ""),
                    edit=str(args.get("edit") or "ask"),
                    terminal=str(args.get("terminal") or "ask"),
                    guard=_ag)
                if tok:
                    agent_store.set_owner(slug, tok, user)
                return (f"created private agent {slug} "
                        "(only this access key can use it)")
            slug = str(args.get("slug") or "")
            if not slug:
                return "[error] slug is required"
            own = agent_store.owner_of(slug)
            if not admin and (not own or own.get("owner") != oid):
                return "[error] you can only modify your own custom agents"
            if tool == "agent_update":
                agent_store.save_agent(slug, str(args.get("content") or ""))
                return f"updated agent {slug}"
            if tool == "agent_delete":
                return ("deleted agent " + slug) if agent_store.delete_agent(slug) else "[error] agent not found"
            return "[error] unknown agent write tool"
        except Exception as e:
            return f"[error] agent write failed: {e}"
    if kind == "skill_list":
        rows = spec.get("skills") or []
        if not rows:
            return "No Skills are selected for this chat."
        return "\n".join(
            f"- {r.get('slug')}: {r.get('name') or r.get('slug')} — "
            f"{r.get('description') or 'no description'}"
            for r in rows)
    if kind == "skill":
        slug = str(args.get("slug") or "")
        if slug not in (spec.get("slugs") or []):
            return "[error] skill is not selected for this chat"
        info = skills.get_skill(slug)
        if not info:
            return f"[error] skill '{slug}' not found"
        path = str(args.get("path") or "").strip()
        if path:
            base = os.path.realpath(os.path.join(skills.store_dir(), slug))
            target = os.path.realpath(os.path.join(base, path))
            if target != base and not target.startswith(base + os.sep):
                return "[error] skill path escapes the skill directory"
            if not os.path.isfile(target):
                return f"[error] skill file not found: {path}"
            try:
                text = open(target, encoding="utf-8").read()[:120000]
            except Exception as e:
                return f"[error] could not read skill file: {e}"
            return f"Skill {slug} file {path}:\n{text}"
        meta, body = skills._frontmatter(info["content"])
        files = info.get("files") or []
        return (f"Skill {slug} ({meta.get('name') or slug}):\n"
                + (body or info["content"])[:120000]
                + ("\n\nSupporting files: " + ", ".join(files[:40])
                   if files else "")
                + _skill_run_note(slug, files, str(spec.get("shell") or "")))
    if kind == "mcp_info":
        data = spec.get("instructions") or {}
        ns = str(args.get("server") or "").strip()
        if ns:
            if ns not in (spec.get("servers") or []):
                return f"[error] MCP server '{ns}' is not selected for this chat"
            text = str(data.get(ns) or "").strip()
            if not text:
                return f"MCP server {ns} has no additional instructions."
            return f"MCP server {ns} instructions:\n{text}"
        return json.dumps(data, indent=2)[:_TOOL_RAW_CAP]
    if kind == "mcp_resource":
        ns = str(args.get("server") or "")
        if ns not in (spec.get("servers") or []):
            return f"[error] MCP server '{ns}' is not selected for this chat"
        conn = mcp_manager.get_by_namespace(ns)
        if conn is None or getattr(conn, "status", "") != "connected":
            return f"[error] MCP server '{ns}' is not connected"
        if spec.get("op") == "list":
            return json.dumps([getattr(x, "__dict__", str(x))
                               for x in (conn.resources or [])],
                              default=str)[:_TOOL_RAW_CAP]
        uri = str(args.get("uri") or "")
        if not uri:
            return "[error] uri is required"
        res = await mcp_manager.read_resource(conn.id, uri)
        return json.dumps(res, default=str)[:_TOOL_RAW_CAP]
    if kind == "mcp_prompt":
        ns = str(args.get("server") or "")
        if ns not in (spec.get("servers") or []):
            return f"[error] MCP server '{ns}' is not selected for this chat"
        conn = mcp_manager.get_by_namespace(ns)
        if conn is None or getattr(conn, "status", "") != "connected":
            return f"[error] MCP server '{ns}' is not connected"
        if spec.get("op") == "list":
            return json.dumps([getattr(x, "__dict__", str(x))
                               for x in (conn.prompts or [])],
                              default=str)[:_TOOL_RAW_CAP]
        name = str(args.get("name") or "")
        if not name:
            return "[error] prompt name is required"
        res = await mcp_manager.get_prompt(conn.id, name,
                                           args.get("arguments") or {})
        return json.dumps(res, default=str)[:_TOOL_RAW_CAP]
    if kind == "plugin":
        if not owner or not companion_harness.workspace(owner):
            return "[error] desktop plugin host is not available"
        res = await companion_harness.enqueue_job(
            owner, {"kind": "fs", "op": "plugin_tool", "args": {
                "plugin": spec.get("plugin"), "tool": spec.get("tool"),
                "args": args}}, 120)
        if not res.get("ok"):
            return "[error] " + str(res.get("error") or "plugin failed")
        data = res.get("data")
        if isinstance(data, dict) and data.get("error"):
            return "[error] " + str(data.get("error"))
        if isinstance(data, dict) and "content" in data:
            return str(data.get("content"))[:_TOOL_RAW_CAP]
        try:
            return json.dumps(data, ensure_ascii=False)[:_TOOL_RAW_CAP]
        except Exception:
            return str(data)[:_TOOL_RAW_CAP]
    if kind == "machine":
        import json as _json
        try:
            if spec.get("op") == "list":
                rows = [
                    {"id": "sandbox", "name": "Open Terminal",
                     "platform": "linux", "connected": True,
                     "selected": _terminal_target(owner, store_key) == "sandbox"},
                    {"id": "farm", "name": "Farm native",
                     "platform": "linux", "connected": bool(_control_identity()),
                     "selected": _terminal_target(owner, store_key) == "farm"},
                ]
                for h in companion_harness.harnesses(owner, include_offline=True):
                    rows.append({
                        "id": h.get("id") or "",
                        "name": h.get("name") or h.get("id") or "",
                        "platform": h.get("platform") or "",
                        "workspace": h.get("workspace") or "",
                        "connected": bool(h.get("connected")),
                        "selected": h.get("id") == (companion_harness.selected(owner) or ""),
                    })
                return _json.dumps({"terminal_target": _terminal_target(owner, store_key),
                                    "selected": companion_harness.selected(owner) or "none",
                                    "machines": rows}, indent=2)[:_TOOL_RAW_CAP]
            want = str(args.get("machine") or "").strip()
            if not want:
                return "[error] machine is required"
            workspace = str(args.get("workspace") or "").strip()
            target = "sandbox"
            hid = ""
            label = "Open Terminal"
            low = want.lower()
            if low in ("sandbox", "open-terminal", "open_terminal", "open terminal"):
                target = "sandbox"
            elif low in ("farm", "farm-host", "farm_host", "farm-native",
                         "farm_native", "farm host", "native"):
                if not _control_identity():
                    return "[error] farm-native shell is admin-only"
                target = "farm"
                label = "Farm native"
            else:
                hs = companion_harness.harnesses(owner, include_offline=True)
                h = next((x for x in hs if x.get("id") == want
                          or str(x.get("name") or "").lower() == low), None)
                if h is None:
                    return f"[error] unknown machine: {want}"
                if not h.get("connected"):
                    return f"[error] machine is offline: {h.get('name') or want}"
                hid = str(h.get("id") or "")
                if not companion_harness.select(owner, hid):
                    return f"[error] could not select machine: {want}"
                target = "companion"
                label = str(h.get("name") or hid)
                if workspace:
                    res = await companion_harness.enqueue_job(
                        owner, {"kind": "fs", "op": "set_workspace",
                                "args": {"path": workspace}}, 15,
                        harness_id=hid)
                    if not res.get("ok"):
                        return "[error] workspace switch failed: " + str(
                            res.get("error") or "companion unavailable")
                    data = res.get("data") or {}
                    workspace = str(data.get("workspace") or workspace)
                    companion_harness.set_workspace(owner, workspace, hid, lock=True)
            settings = _load_settings(owner, store_key)
            settings["terminal_target"] = target
            if target == "companion":
                settings["desktop_harness"] = hid
            _save_settings(owner, settings, store_key)
            _invalidate_config_cache(owner)
            try:
                assistant_events.publish(owner, {"type": "desktop_harnesses"})
            except Exception:
                pass
            result = {"ok": True, "machine": label, "terminal_target": target}
            if target == "companion":
                result["harness_id"] = hid
                result["workspace"] = workspace or companion_harness.workspace(owner, hid)
            return _json.dumps(result, indent=2)[:4000]
        except Exception as e:  # noqa: BLE001
            return f"[error] machine switch failed: {e}"
    if kind == "fs":
        if not owner:
            return "[error] file tools need an owner identity"
        target = _terminal_target(owner, store_key)
        hid = ""
        explicit = str(args.get("machine") or args.get("backend") or "").strip()
        ov_target, ov_hid, _ov_label, ov_err = _resolve_machine_override(
            owner, explicit)
        if ov_err:
            return ov_err
        if ov_target:
            target, hid = ov_target, ov_hid
        else:
            try:
                hid = str(_load_settings(owner, store_key).get("desktop_harness") or "")
            except Exception:
                hid = ""
        if target == "companion":
            if not companion_harness.connected(owner, hid or None):
                await companion_harness.wait_connected(owner, hid or None, 8.0)
            if not companion_harness.connected(owner, hid or None):
                sel = companion_harness.selected(owner)
                who = (" " + str(sel)) if sel and sel != "none" else ""
                return ("[error] desktop companion" + who + " is offline. "
                        "Reconnect it, or use machine_select to switch to "
                        "farm-native/sandbox and run_terminal instead.")
            if not companion_harness.workspace(owner, hid or None):
                return ("[error] desktop workspace is not set. "
                        "Choose a workspace in the desktop companion setup.")
        elif target == "farm" and not _control_identity():
            return "[error] farm-native file access is admin-only"
        elif target == "sandbox" and terminal_err:
            return f"[error] sandbox terminal unavailable: {terminal_err}"
        try:
            from fs_backend import fs_call
            fs_args = {k: v for k, v in (args or {}).items()
                       if k not in ("machine", "backend")}
            data = await fs_call(
                spec.get("op") or name, fs_args, target=target, owner=owner,
                hid=hid, user=user, session=session)
            return json.dumps(data, ensure_ascii=False)[:_TOOL_RAW_CAP]
        except Exception as e:  # noqa: BLE001
            return f"[error] {target} file {spec.get('op') or name} failed: {e}"
    if kind == "terminal":
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return "[error] missing command"
        timeout = _terminal_timeout(args)
        explicit = str(args.get("machine") or args.get("backend") or "").strip()
        target = _terminal_target(owner, store_key)
        hid = ""
        label = ""
        ov_target, ov_hid, ov_label, ov_err = _resolve_machine_override(
            owner, explicit)
        if ov_err:
            return ov_err
        if ov_target:
            target, hid, label = ov_target, ov_hid, ov_label
        if target == "companion" and not hid:
            try:
                hid = str(_load_settings(owner, store_key).get("desktop_harness") or "")
            except Exception:
                hid = ""
        if target == "companion":
            if not companion_harness.connected(owner, hid or None):
                await companion_harness.wait_connected(owner, hid or None, 8.0)
            if not companion_harness.connected(owner, hid or None):
                # Never silently run on a different backend: the user selected
                # this machine, and a surprise Open Terminal/farm execution is
                # confusing. Report exactly which backend is unresolved.
                who = label or _terminal_backend_label(owner, store_key)
                return (f"[error] selected machine backend {who} is offline or "
                        "not resolving. No command was run. Reconnect the "
                        "companion, or use machine_select to choose another "
                        "backend explicitly.")
        if target == "farm":
            if not _control_identity():
                return "[error] selected backend is farm-native, but this key is not admin"
            # Worker thread: run inline, a long command froze the whole
            # server (every stream, other tools, health checks) until it ended.
            res = await asyncio.to_thread(
                farm_native.run_command, cmd, str(args.get("cwd") or ""),
                timeout)
            out = str(res.get("output") or "")
            code = res.get("exit_code")
            head = f"[backend {label or 'farm-native'}]\n"
            if code is not None:
                head += f"[exit {code}]\n"
            return (head + out)[:_TOOL_RAW_CAP]
        if target == "companion":
            if not companion_harness.connected(owner, hid or None):
                return "[error] selected companion is offline; use machine_select to switch"
            cwd = str(args.get("cwd")
                      or companion_harness.workspace(owner, hid or None) or "")
            res = await companion_harness.enqueue(owner, cmd, cwd, timeout,
                                                   harness_id=hid or None)
            who = label or _terminal_backend_label(owner, store_key)
            if not res.get("executed"):
                return (f"[error] {who}: "
                        f"{res.get('error') or 'companion did not run the command'}")
            # Non-zero exit is a command result, not a harness failure:
            # always surface the exit code and output.
            out = str(res.get("output") or "")
            code = res.get("exit_code")
            head = f"[backend {who}]\n"
            if code is not None:
                head += f"[exit {code}]\n"
            if owner:
                assistant_events.publish(owner, {"type": "artifacts",
                                                 "action": "changed"})
            return (head + out)[:_TOOL_RAW_CAP]
        if terminal_err:
            return f"[error] terminal unavailable: {terminal_err}"
        out = await run_in_threadpool(
            terminal.exec_command, user, cmd,
            str(args.get("cwd") or ""), session, min(timeout, 300))
        if owner:
            assistant_events.publish(owner, {"type": "artifacts",
                                             "action": "changed"})
        return ("[backend " + (label or "sandbox") + "]\n"
                + _terminal_text(out))[:_TOOL_RAW_CAP]
    if kind == "code_index":
        if not owner:
            return "[error] code-index owner is unavailable"
        workspace = str(args.get("workspace") or "").strip()
        if not workspace:
            return "[error] workspace is required"
        coll_arg = str(args.get("collection") or "").strip()
        if not _may_index_into(request, coll_arg):
            return f"[error] collection '{coll_arg}' is not yours"
        try:
            from farm_addons import memory_code
            res = await memory_code.index_codebase(
                owner, workspace, coll_arg,
                str(spec.get("model") or ""), api_key=_req_key(request))
            return json.dumps(res, ensure_ascii=False)[:_TOOL_RAW_CAP]
        except Exception as e:  # noqa: BLE001
            return f"[error] code index failed: {e}"
    if kind == "note_save":
        if not owner:
            return "[error] note owner is unavailable"
        try:
            res = memory_router.save_note(
                owner, str(args.get("title") or ""),
                str(args.get("body") or ""),
                kind=str(args.get("kind") or "note"))
            if res.get("stored") == "brain":
                return "Saved note in the main brain (" + str(res.get("path") or "") + ")"
            return "Saved note " + str(res.get("path") or "")
        except Exception as e:  # noqa: BLE001
            return f"[error] note save failed: {e}"
    if kind == "memory_save":
        content = str(args.get("content") or "").strip()
        title = str(args.get("title") or "").strip()
        if not content:
            return "[error] missing memory content"
        _scope = str(spec.get("scope") or "").strip() or ("private:" + str(owner))
        if not _scope_allowed(_scope, spec.get("allowed_scopes")):
            memory_metrics.record_write(owner, ok=False, denied=True)
            return "[error] memory write is not granted for this key"
        started = time.monotonic()
        try:
            text = await _save_memory(
                spec.get("collection") or "", spec.get("model") or "",
                content, title,
                owner=owner, subject=str(args.get("subject") or ""),
                predicate=str(args.get("predicate") or ""),
                object=str(args.get("object") or ""),
                api_key=_req_key(request),
                valid_from=args.get("valid_from"),
                valid_to=args.get("valid_to"),
                scope=_scope)
            ok = str(text).startswith("Saved")
            memory_metrics.record_write(
                owner, ok=ok, error=not ok,
                ms=(time.monotonic() - started) * 1000.0)
            _alog("memory_saved collection=%s chars=%d ok=%s",
                  spec["collection"], len(content), ok)
            return text
        except Exception as e:  # noqa: BLE001
            memory_metrics.record_write(
                owner, ok=False, error=True,
                ms=(time.monotonic() - started) * 1000.0)
            return f"[error] memory save failed: {e}"
    if kind == "memory":
        query = str(args.get("query") or "").strip()
        try:
            n = int(args.get("limit") or 4)
        except Exception:
            n = 4
        n = max(1, min(n, 12))
        if not query:
            return "[error] missing memory query"
        base = (spec.get("scopes")
                or (["private:" + str(owner), "org:" + str(owner),
                     "board:*", "run:*"]
                    if spec.get("private") else
                    ["org:" + str(owner), "team:" + str(owner)]))
        allowed = spec.get("allowed_scopes")
        scopes = [s for s in base if _scope_allowed(s, allowed)]
        if not scopes:
            memory_metrics.record_recall(owner, ok=False, denied=True)
            return "[error] no memory scope is granted for this key"
        started = time.monotonic()
        try:
            try:
                mem_settings = _load_settings(owner, store_key) if store_key else {}
            except Exception:  # noqa: BLE001
                mem_settings = {}
            mh = await _recall(
                spec.get("collection") or "", spec.get("model") or "",
                query, n, owner=owner, scopes=scopes,
                legacy=bool(spec.get("legacy", True)),
                deep=bool(spec.get("deep")),
                graph=bool(mem_settings.get("memory_graph")),
                rerank=bool(mem_settings.get("memory_rerank")),
                as_of=_memory_ts(args.get("as_of")),
                request=request,
                decision_model=str(mem_settings.get("decision_model") or ""),
                route_model=str(mem_settings.get("memory_route_model") or ""),
                vectors=mem_settings.get("memory_vectors") is not False,
                notes_folder=str(spec.get("notes_folder") or ""))
            memory_metrics.record_recall(
                owner, hits=len(mh), ok=True,
                ms=(time.monotonic() - started) * 1000.0)
            _alog("memory_tool collection=%s hits=%d scopes=%s",
                  spec["collection"], len(mh), ",".join(scopes))
            return _format_memory_hits(mh)
        except Exception as e:  # noqa: BLE001
            memory_metrics.record_recall(
                owner, ok=False, error=True,
                ms=(time.monotonic() - started) * 1000.0)
            return f"[error] memory search failed: {e}"
    if kind == "chief":
        import assistant_chief
        tool = spec.get("tool")
        if tool == "chief_directive":
            return assistant_chief.directive(
                owner, str(args.get("text") or ""),
                title=str(args.get("title") or ""))
        if tool == "chief_ask":
            import assistant_decisions
            item = assistant_decisions.ask(
                owner, str(args.get("question") or ""),
                options=args.get("options") or [],
                default=args.get("default"),
                ttl=args.get("ttl") or 86400)
            return json.dumps(item or {"error": "invalid question"})
        if tool == "chief_decisions":
            import assistant_decisions
            return json.dumps(assistant_decisions.list_open(owner))
        return assistant_chief.render(owner)
    if kind == "learning":
        import assistant_learning
        tool = spec.get("tool")
        if tool == "learning_propose":
            return json.dumps(assistant_learning.propose(owner))
        if tool == "learning_list":
            return json.dumps(assistant_learning.list_candidates(owner))
        if tool == "learning_promote":
            return json.dumps(assistant_learning.promote(
                owner, str(args.get("id") or ""),
                model_eval=bool(args.get("model_eval", True))))
        return json.dumps({"error": "unknown learning tool"})
    if kind == "brain":
        from farm_addons import memory_backends  # noqa: F401
        tool = spec.get("tool")
        if tool == "brain_extract":
            from farm_addons import memory_extract
            return json.dumps(await run_in_threadpool(
                memory_extract.extract, owner, force=True,
                limit=int(args.get("limit") or 0) or None))
        if tool == "brain_budget":
            import assistant_budget
            return json.dumps({"limit": assistant_budget.set_limit(
                owner, args.get("limit") or 0,
                model=args.get("model") or None)})
        if tool in ("brain_sync", "brain_import"):
            return json.dumps({
                "error": "disabled",
                "reason": ("Qdrant is a derived index for code and uploaded "
                           "documents only. Brain sync/import is disabled so "
                           "personal memory and notes never enter Qdrant.")})
        return json.dumps({"error": "unknown brain tool"})
    if kind == "mcp":
        if spec.get("destructive") and not scoping.destructive_allowed():
            return "[error] destructive tool is not permitted for this key"
        try:
            # Farm-native MCP tools must run in-process on the main loop:
            # routing them through the plain MCP app's thread creates
            # cross-loop companion futures that hang the tool call.
            if (spec.get("namespace") == "farm"
                    and str(spec.get("tool") or "").startswith("farm_")):
                from farm_addons import aggregator
                out = await aggregator.call_farm_tool(
                    str(spec.get("tool") or ""), args)
                if isinstance(out, list):
                    return "".join(str(getattr(x, "text", "") or "")
                                   for x in out)[:_TOOL_RAW_CAP]
                return _mcp_result_text(out)
            out = await mcp_manager.call_tool(
                spec["server_id"], spec["tool"], args)
            return _mcp_result_text(out)
        except Exception as e:  # noqa: BLE001
            return f"[error] {e}"
    return f"[error] unknown tool: {name}"


def _is_model_retryable(msg: str) -> bool:
    return model_retry.is_retryable(msg)


def _invalid_tool_args_nudge(name: str, err: str) -> str:
    return ("[retry] `" + name + "` was not executed because its arguments were "
            "not valid JSON (" + str(err)[:300] + "). Call `" + name + "` again "
            "with one compact, valid JSON object and no code fences or trailing "
            "text. Keep every string short and single-line.")


def _tool_args_retryable(name: str, result: str) -> bool:
    msg = str(result or "").lower()
    if not msg.startswith("[error]"):
        return False
    if name == "automation_create":
        # Environment/permission failures will not be fixed by reformatting.
        return not any(x in msg for x in (
            "connect a companion", "offline", "permission", "not found",
            "unauthorized", "no chat model"))
    if name in ("run_terminal", "read", "list_dir", "glob", "grep",
                "write", "edit", "patch"):
        return any(x in msg for x in (
            "harness failed", "harness timed out", "timed out",
            "not connected", "offline", "connection reset", "broken pipe",
            "did not answer", "queue is full"))
    return False


def _tool_failed(result: str) -> bool:
    msg = str(result or "").strip()
    low = msg.lower()
    if msg.startswith("[error]"):
        return True
    if msg.startswith("[exit ") and not msg.startswith("[exit 0]"):
        return True
    return "traceback (most recent call last)" in low


def _tool_failure_nudge(name: str, result: str) -> str:
    return ("[retry] `" + name + "` failed: " + str(result or "")[:700] +
            "\nStop and re-check before retrying: re-read the user's request, "
            "confirm the selected machine/backend, and double-check the path, "
            "command, and arguments. Then make a corrected call. Do not repeat "
            "the identical call; if the same cause persists, switch backend/path "
            "or use ask_user instead of looping.")


def _tool_args_retry_nudge(name: str, result: str) -> str:
    if name == "automation_create":
        return ("[retry] `automation_create` was rejected: " +
                str(result or "")[:700] + "\nCall it again now with a valid "
                "single JSON object. Include name, trigger_type "
                "(cron|once|event), kind (task|heartbeat), and target "
                "(sandbox|companion|agent). For sandbox/companion include a "
                "command; for agent include prompt and model. Use short "
                "single-line strings. If required user details are missing, "
                "use ask_user instead of guessing.")
    if name in ("run_terminal", "read", "list_dir", "glob", "grep",
                "write", "edit", "patch"):
        return ("[retry] `" + name + "` failed transiently: " +
                str(result or "")[:500] + "\nThe companion may be reconnecting. "
                "Wait for the harness, then retry this step once. If it is still "
                "offline, switch backend with machine_select or report the step "
                "as blocked; do not mark it completed.")
    return ("[retry] `" + name + "` failed with an argument/format error: " +
            str(result or "")[:500] + " Fix only the arguments and retry once.")


def _model_retry_nudge(msg: str) -> str:
    m = str(msg).lower()
    if any(s in m for s in ("parse tool call", "parse_error", "invalid string",
                            "failed to parse")):
        return ("[retry] Your previous response was rejected: a tool call's "
                "arguments were not valid JSON. This is usually caused by "
                "large multi-line shell commands or heredocs with quotes. "
                "Retry now with small tool arguments: no big heredocs, write "
                "files in short chunks or with a compact script, and split "
                "the task if needed.")
    return ("[retry] The model call failed transiently. Retry the same step; "
            "if the task is large, split it into smaller steps and keep tool "
            "arguments short.")


def _resolve_agent_model(requested: str, default: str,
                         owner: str = "") -> tuple:
    """Return (model, warning). Unknown overrides fall back to the chat model
    instead of launching an agent against a hallucinated id."""
    req = str(requested or "").strip()

    def _known(mid):
        s = str(mid or "")
        if s.startswith("ollama:"):
            return _cloud_model_known(s, owner)
        if s.startswith("prov:"):
            # Provider models are validated when the agent starts; accept the
            # id here so any configured provider can back an agent role.
            return True
        if s.startswith("harness:"):
            # Cloud-harness models (e.g. harness:claude-code) run in their own
            # ACP session; they are validated when the agent starts.
            return True
        return bool(assistant_agents.model_config(mid))

    if req and _known(req):
        return req, ""
    if req:
        if _known(default):
            return default, f"model '{req}' not found; used '{default}'"
        return "", f"model '{req}' not found"
    return str(default or "").strip(), ""


def _agent_fallback_result(agent: dict, note: str = "") -> str:
    """Never finish an agent with an empty report: summarize what it did."""
    parts = []
    if note:
        parts.append(note)
    todos = [t for t in (agent.get("todos") or []) if isinstance(t, dict)]
    if todos:
        parts.append("Todo status:\n" + "\n".join(
            f"- [{t.get('status') or 'pending'}] {t.get('content') or ''}"
            for t in todos[-10:]))
    results = [s for s in (agent.get("steps") or [])
               if isinstance(s, dict) and s.get("kind") == "tool_result"]
    if results:
        last = results[-1]
        parts.append(f"Last tool output ({last.get('name') or 'tool'}):\n"
                     + str(last.get("text") or "")[:1800])
    if not parts:
        parts.append("Task completed, but the agent returned no final text.")
    return "\n\n".join(parts)


def _agent_report(a: dict) -> str:
    st = a.get("status")
    head = f"[{a.get('id')}] {a.get('name')} ({a.get('model')}) — {st}"
    if st == "error":
        return head + "\nERROR: " + (a.get("error") or "")[:4000]
    if st != "done":
        return head + "\n(still running)"
    parts = [head]
    for key, label in (("summary", "Summary"),
                       ("reasoning", "Reasoning"),
                       ("questions", "Questions"),
                       ("next_steps", "Next steps")):
        v = a.get(key)
        if v:
            parts.append(label + ":\n" + str(v)[:4000])
    usage = a.get("usage")
    if isinstance(usage, dict) and usage:
        parts.append("Usage: " + ", ".join(
            f"{k}={v}" for k, v in usage.items()))
    parts.append("Full report:\n" + ((a.get("result") or "(no result)")[:12000]))
    return "\n\n".join(parts)


def _parse_agent_report(text: str) -> dict:
    """Extract Summary/Findings/Questions/Next steps from a
    sub-agent final message so the parent can act on it."""
    import json as _json
    t = str(text or "")
    m = re.search(r"```json\s*(\{.*?\})\s*```", t, re.S)
    if m:
        try:
            d = _json.loads(m.group(1))
            if isinstance(d, dict):
                out = {k: d.get(k) for k in (
                    "summary", "reasoning", "questions", "next_steps"
                ) if d.get(k)}
                if out:
                    return out
        except Exception:
            pass
    def section(*names):
        for name in names:
            mm = re.search(
                r"(?im)^\s*#{1,6}\s*" + name +
                r"\s*:?\s*\n(.*?)(?=\n\s*#{1,6}\s|\Z)", t, re.S)
            if mm and mm.group(1).strip():
                return mm.group(1).strip()[:4000]
        return ""
    out = {}
    for key, names in (("summary", ("summary", "overview")),
                       ("reasoning", ("reasoning", "why", "analysis")),
                       ("questions", ("questions", "open questions")),
                       ("next_steps", ("next steps", "next",
                                       "follow-up", "follow ups"))):
        v = section(*names)
        if v:
            out[key] = v
    if not out.get("summary"):
        first = next((ln.strip() for ln in t.splitlines()
                      if ln.strip()), "")
        if first:
            out["summary"] = first[:1000]
    return out


def _append_chat_message(owner: str, key: str, chat_id: str, msg: dict) -> bool:
    try:
        data = _read_store(owner, key)
        chat = _find_chat(data, chat_id)
        if chat is None:
            return False
        msgs = list(chat.get("messages") or [])
        msgs.append(msg)
        chat["messages"] = _clean_messages(msgs)
        chat["updated"] = time.time()
        _write_store(owner, data, key)
        return True
    except Exception:
        return False


_CONTINUE_WINDOW = 3600.0
_CONTINUE_MAX = 3
_CONTINUE_HISTORY: dict = {}


def _auto_continue_allowed(chat_id: str) -> bool:
    now = time.time()
    hist = [x for x in (_CONTINUE_HISTORY.get(chat_id) or [])
            if now - x < _CONTINUE_WINDOW]
    _CONTINUE_HISTORY[chat_id] = hist
    if len(hist) >= _CONTINUE_MAX:
        return False
    hist.append(now)
    return True


def _continue_prompt(a: dict) -> str:
    name = str(a.get("name") or a.get("id") or "sub-agent")
    parts = [f"[continue] Sub-agent {name} finished."]
    for key, label in (("summary", "Summary"),
                       ("questions", "Questions"),
                       ("next_steps", "Next steps")):
        v = a.get(key)
        if v:
            parts.append(f"{label}: {str(v)[:1500]}")
    parts.append("Continue the task using these next steps; ask the "
                 "user only if a question truly blocks progress.")
    return "\n\n".join(parts)


def _post_agent_report_if_needed(agent: dict, ctx: dict | None) -> None:
    """Deliver a late sub-agent report into its parent chat."""
    ctx = ctx if isinstance(ctx, dict) else {}
    if not ctx.get("turn_done"):
        return
    aid = str(agent.get("id") or "")
    owner = str(agent.get("owner") or "")
    chat_id = str(agent.get("parent_chat") or "")
    if not aid or not owner or not chat_id or agent.get("_report_posted"):
        return
    if aid in ctx.get("reported_ids", set()):
        return
    a = assistant_agents.get(aid) or agent
    if str(a.get("status") or "") not in ("done", "error", "cancelled"):
        return
    report = _agent_report(a).strip()
    if not report:
        return
    name = str(a.get("name") or aid)
    label = "failed" if a.get("status") == "error" else "finished"
    content = f"**Sub-agent {name} {label}**\n\n{report}"
    key = str(a.get("store_key") or "")
    if not _append_chat_message(owner, key, chat_id,
                                {"role": "assistant", "content": content}):
        return
    a["_report_posted"] = True
    agent["_report_posted"] = True
    _persist_agent(owner, key, a)
    try:
        assistant_events.publish(owner, {
            "type": "chats", "action": "saved", "chat_id": chat_id})
    except Exception:
        pass
    _alog("agent_report_posted agent=%s chat=%s", aid, chat_id)
    if bool(a.get("auto_continue", True)) and (
            a.get("next_steps") or a.get("questions")):
        if _auto_continue_allowed(chat_id):
            try:
                assistant_events.publish(owner, {
                    "type": "chats", "action": "saved",
                    "chat_id": chat_id,
                    "auto_continue": _continue_prompt(a)})
            except Exception:
                pass


def _board_nudge(agent: dict) -> str:
    return (
        "[coordination] You have not posted a plan to the shared run board. "
        f"Board: {agent.get('board_dir')}. Before editing, call `board_post` "
        "with type=\"plan\" containing your scope, owned files, and interface "
        "assumptions. Also call `board_read` with include_contract=true to see "
        "the contract and other agents' plans.")


def _agent_system_prompt(agent: dict, ctx: dict, c) -> str:
    parts = [
        "You are a sub-agent of the Llama RPC Farm assistant. Work on ONE "
        "delegated task and return a concise report to the parent agent. You "
        "never talk to the user and never ask questions. Use only the tools "
        "provided. Keep the final answer information-dense: findings, code, "
        "file paths, decisions, and exactly what the parent needs. If you are "
        "blocked, say precisely what is missing.",
        "End your final message with these headings (omit any that are "
        "empty): `## Summary` (1-3 sentences), `## Findings` (evidence, "
        "paths, decisions), `## Questions` (what the parent must decide or "
        "ask the user), `## Next steps` (concrete follow-ups so the parent "
        "can continue).",
        "Delegated task:\n" + (agent.get("task") or ""),
        "For multi-step work, create and update your own todo list with "
        "`update_todos` (3-8 concrete steps for THIS delegated task, one "
        "in_progress at a time). Do not use a generic project template.",
        "Resource discipline: prefer targeted tests/checks over the full test "
        "suite or a full build unless the parent explicitly requires a release "
        "gate. Prefix heavy commands with `nice -n 10` and a hard `timeout`; do "
        "not launch background servers, large downloads, stress tests, or "
        "several heavy jobs at once. Leave CPU/RAM/disk headroom for the Farm "
        "UI and main chat. If a command runs >5 minutes or fails twice, stop "
        "and report the blocker instead of retrying forever.",
    ]
    if agent.get("board_dir"):
        parts.append(
            f"Shared run board: {agent['board_dir']}. Read it first with "
            "`board_read` include_contract=true, then post a `plan` with "
            "`board_post` (scope, owned files, interface assumptions) BEFORE "
            "editing. Post progress/blocked/done. Propose contract changes as "
            "`proposal`; only the orchestrator applies them. Do not edit files "
            "outside your agreed scope.")
    _agent_shell = ("farm" if ctx.get("farm_native") else
                    "companion" if _native_shell(ctx) == "companion" else "")
    if _agent_shell or (c.terminal_enabled and ctx.get("terminal_installed")):
        where = {"farm": "the farm host (native shell, the farm service user)",
                 "companion": "the user's companion machine (native shell)"}.get(
                     _agent_shell, "the user's Open Terminal sandbox")
        parts.append(
            "You have run_terminal on " + where + ". Use it for real "
            "execution and install missing tools if needed. Keep tool-call "
            "arguments small: avoid huge multi-line heredocs (their quotes "
            "can break JSON); write files in short chunks or with a compact "
            "script, and split large tasks. Files the parent may need should "
            "be written under artifacts/; report their paths.")
    if c.collection and c.embedding_model:
        parts.append("You may use search_memory for stored context.")
    return "\n\n".join(parts)


def _loop_limits(owner: str, store_key: str) -> tuple[int, int]:
    """Return (max_tool_rounds, max_identical_tool_calls) for a turn.

    Round caps are disabled for the GUI and TUI: ``max_tool_rounds`` is
    always 0 (unlimited) regardless of the stored setting. The identical-
    call guard is kept as a loop *detector* (it asks/pauses rather than
    imposing a call budget), since it protects against an exact infinite
    repeat rather than limiting normal work.
    """
    try:
        settings = _load_settings(owner, store_key)
    except Exception:
        settings = {}
    try:
        same = int(settings.get("max_identical_steps") or 6)
    except Exception:
        same = 6
    return 0, max(1, min(same, 50))


def _handle_board_verdict(agent: dict, args: dict) -> str:
    """Final review agent submits PASS/FAIL for its bound card."""
    owner = str(agent.get("owner") or "")
    card_id = str(agent.get("review_card_id") or "")
    verdict = str(args.get("verdict") or "").strip().lower()
    text = str(args.get("text") or "")
    if not card_id:
        return "[error] no card is bound to this review"
    if verdict not in ("pass", "fail", "passed", "failed"):
        return "[error] verdict must be pass or fail"
    try:
        card = assistant_board.apply_verdict(
            owner, card_id, verdict, text=text,
            actor=str(agent.get("id") or ""))
    except Exception as e:  # noqa: BLE001
        return f"[error] {e}"
    agent["_verdict"] = ("pass" if card.get("review_state") == "passed"
                         else "fail")
    try:
        assistant_events.publish(owner, {
            "type": "board", "chat_id": card.get("chat_id") or "",
            "card_id": card_id, "action": "review_verdict"})
    except Exception:
        pass
    return (f"Verdict recorded: {card.get('review_verdict')} — card status "
            f"{card.get('status')}.")



def _acp_images(images) -> list:
    """Convert data-URL / raw base64 images to ACP image content blocks."""
    out = []
    for im in images or []:
        s = str(im or "")
        m = re.match(r"^data:([^;]+);base64,(.+)$", s, re.S)
        if m:
            out.append({"mimeType": m.group(1), "data": m.group(2)})
        elif s and not s.startswith(("http://", "https://")):
            # Assume raw base64 PNG when a bare payload is supplied.
            out.append({"mimeType": "image/png", "data": s})
    return out


def _parse_harness_model(model_id: str) -> tuple:
    """Split ``harness:<backend>[:<model>]`` into (backend, model)."""
    parts = str(model_id or "").split(":", 2)
    if len(parts) >= 2 and parts[0] == "harness" and parts[1]:
        return parts[1], (parts[2] if len(parts) > 2 else "")
    return "", ""


async def _run_harness_agent(agent: dict, ctx: dict, c, fwd: dict,
                             user: str, session: str,
                             companion: bool = False) -> None:
    """Run a sub-agent inside a cloud harness (e.g. Claude Code via ACP).

    The harness gets the role prompt, the task, and the farm MCP server so it
    can use farm_* tools (board, agents, skills, automations, machines). Its
    final text becomes the agent report.
    """
    aid = str(agent.get("id") or "")
    model = str(agent.get("model") or "")
    backend, harness_model = _parse_harness_model(model)
    owner = str(agent.get("owner") or "")
    key = str(agent.get("store_key") or "")
    if not backend:
        raise RuntimeError(f"not a harness model: {model}")
    settings = _load_settings(owner, key)
    backs = harness_local.detect_backends()
    found = next((b for b in backs if b.get("definition") == backend), None)
    if not found:
        raise RuntimeError(f"{backend} is not installed on the farm host")
    argv = found.get("command") or ["claude-agent-acp"]
    cwd = str(agent.get("workspace") or "") or os.path.expanduser("~")
    if not os.path.isdir(cwd):
        cwd = os.path.expanduser("~")
    scope = {"type": "http", "headers": [
        (b"authorization", ("Bearer " + key).encode())],
        "method": "POST", "path": "/mcp", "query_string": b"",
        "scheme": "https", "server": ("127.0.0.1", 8199),
        "client": ("127.0.0.1", 1)}
    req = Request(scope)
    task = str(agent.get("task") or "")
    prompt = "\n\n".join(x for x in [
        str(agent.get("profile_system") or ""),
        "Your task:\n" + task,
        _farm_delegation_policy(),
        _farm_skills_context(req),
        _machine_context(req),
        "Use the farm MCP tools (farm_*) for the board, sub-agents, skills, "
        "automations, and machines. Work autonomously and finish with a "
        "concise report of what you did.",
    ] if x)
    text_parts, thought_parts = [], []

    def on_event(ev):
        if not isinstance(ev, dict):
            return
        typ = ev.get("type")
        if typ == "text":
            txt = str(ev.get("text") or "")
            if txt:
                text_parts.append(txt)
                assistant_agents.append_live(aid, txt)
        elif typ == "thought":
            txt = str(ev.get("text") or "")
            if txt:
                thought_parts.append(txt)
                assistant_agents.append_live(aid, txt, reasoning=True)
        elif typ == "tool_call":
            assistant_agents.add_step(
                aid, "tool", str(ev.get("name") or ev.get("kind") or "tool"),
                json.dumps(ev.get("arguments") or {})[:1000])
        elif typ == "tool_update":
            name = str(ev.get("title") or ev.get("name") or "")
            status = str(ev.get("status") or "")
            if name and status:
                assistant_agents.add_step(aid, "tool", name,
                                          ("status: " + status)[:1000])

    transport = harness_local.LocalAcpTransport(argv, cwd)
    acp = assistant_acp.AcpSession(transport.send)
    sid = ""
    try:
        await transport.start(acp.handle_frame)
        await acp.initialize()
        mcp = harness_local.farm_mcp_server(key, chat_id=str(agent.get("parent_chat") or ""))
        _new = await acp.new_session_full(cwd, mcp_servers=mcp)
        sid = str(_new.get("sessionId") or "")
        if not sid:
            raise assistant_acp.AcpError("session/new returned no sessionId")
        _copts = _new.get("configOptions") or []
        if harness_model:
            try:
                _r = await acp.set_config_option(sid, "model", harness_model)
                if isinstance(_r, dict) and _r.get("configOptions"):
                    _copts = _r["configOptions"]
            except Exception:
                try:
                    await acp.set_model(sid, harness_model)
                except Exception:
                    pass
        _tl = thinking.level_for(settings, model)
        _alog("agent_thinking agent=%s model=%s level=%s %s",
              agent.get("id"), model, _tl,
              await thinking.acp_apply(acp, sid, _tl, _copts))
        try:
            await acp.set_mode(
                sid, "bypassPermissions" if settings.get("bypass_permissions")
                else "default")
        except Exception:
            pass

        def _allow(params):
            for o in (params or {}).get("options") or []:
                if str(o.get("kind") or "").startswith("allow"):
                    return o.get("optionId")
            return ""

        acp.set_permission_handler(_allow)
        acp._on_event = on_event
        assistant_agents.add_step(aid, "harness", backend,
                                  "session " + str(sid)[:40])
        await acp.prompt(sid, prompt)
        full = "".join(text_parts).strip()
        if not full:
            full = "(The harness finished without text output.)"
        assistant_agents.set_result(aid, full[:200000],
                                            **_parse_agent_report(full))
        card_id = str(agent.get("board_card_id") or "")
        if card_id:
            try:
                assistant_board.complete_card(
                    owner, card_id, agent_id=aid, summary=full[:4000])
            except Exception:
                pass
    except asyncio.CancelledError:
        if sid:
            try:
                await acp.cancel(sid)
            except Exception:
                pass
        raise
    finally:
        try:
            await acp.close()
        except Exception:
            pass
        try:
            await transport.close()
        except Exception:
            pass


async def _run_subagent(agent: dict, ctx: dict, c, fwd: dict,
                        user: str, session: str, companion: bool = False) -> None:
    """Background sub-agent: own context, own tool loop, concise report."""
    aid = agent["id"]
    model = agent.get("model") or c.model
    provider = _provider_for_model(
        agent.get("owner") or "", agent.get("store_key") or "", model)
    cloud = (not provider) and str(model).startswith("ollama:")
    payload_model = (provider["model"] if provider else
                     (model.split("ollama:", 1)[1] if cloud else model))
    if provider:
        base = provider["base_url"]
        pkey = str(provider.get("api_key") or "").strip()
        headers = {"authorization": "Bearer " + pkey} if pkey else {}
    elif cloud:
        ck = secrets_vault.get_ollama_api_key(agent.get("owner") or "")
        base = OLLAMA_CLOUD_BASE
        headers = {"authorization": f"Bearer {ck}"} if ck else {}
    else:
        base = _gateway_url("")
        headers = fwd
    try:
        _sub_settings = _load_settings(agent.get("owner") or "",
                                       agent.get("store_key") or "")
    except Exception:  # noqa: BLE001
        _sub_settings = {}
    # The turn's /think override applies only when the sub-agent runs the
    # same model as the chat; other models use their saved level.
    _tp_sub = thinking.Plan(
        str(payload_model),
        thinking.level_for(_sub_settings, str(model),
                           getattr(c, "thinking", "")
                           if str(model) == str(getattr(c, "model", ""))
                           else ""),
        _thinking_kind(base, str((provider or {}).get("kind") or "")),
        str(base))
    c.agent_memory = agent.get("memory") or {}
    c.agent_capabilities = agent.get("capabilities") or []
    if _caps_disable_tools(c.agent_capabilities):
        tools, dispatch = [], {}
    else:
        tools, dispatch = _assistant_tool_specs(
            ctx, c, allow_agents=False, for_subagent=True, companion=companion,
            farm_native=bool(ctx.get("farm_native")),
            review_card=str(agent.get("review_card_id") or ""))
    system = _agent_system_prompt(agent, ctx, c)
    if str(agent.get("profile_system") or "").strip():
        system += ("\n\nAgent profile (" +
                   str(agent.get("agent_profile") or "") + "):\n" +
                   str(agent["profile_system"]).strip())
    convo = [{"role": "system", "content": system},
             {"role": "user", "content": agent.get("task") or ""}]
    terminal_err = ""
    if ((not companion) and not ctx.get("farm_native")
            and c.terminal_enabled and ctx.get("terminal_installed")):
        terminal_err = await run_in_threadpool(_ensure_terminal_sync)
    timeout = httpx.Timeout(connect=10.0, read=7200.0, write=60.0, pool=60.0)
    _cfg_rounds, _cfg_same = _loop_limits(agent.get("owner") or "",
                                         agent.get("store_key") or "")
    _max_rounds = (int(agent.get("max_rounds") or 0)
                   or int(getattr(c, "max_rounds", 0) or 0) or _cfg_rounds)
    _max_same = int(agent.get("max_identical") or _cfg_same)
    _agent_task = str(agent.get("task") or "")
    # Soft, escalating "keep going" nudges instead of a hard round cap.
    _soft_at = (_dynamic_round_budget(model, _agent_task)
                if (_max_rounds <= 0 and tools) else 0)
    _soft_step = max(15, _soft_at // 2) if _soft_at else 0
    _nudge_level = 0
    _auto_continues = 0
    try:
        _pct = int(_load_settings(agent.get("owner") or "",
                                  agent.get("store_key") or "")
                   .get("context_compact_percent") or 90)
    except Exception:  # noqa: BLE001
        _pct = 90
    _ctx_limit = _agent_context_limit(model)
    async with httpx.AsyncClient(timeout=timeout) as client:
        rounds = 0
        fmt_retries = 0
        sig_counts = {}
        while True:
            if agent["cancel"].is_set():
                raise asyncio.CancelledError()
            if _max_rounds > 0 and rounds >= _max_rounds:
                raise RuntimeError("tool_round_limit: agent exceeded its round budget")
            if _soft_at and rounds >= _soft_at:
                convo.append({"role": "user",
                              "content": _round_nudge(_nudge_level)})
                _alog("agent_round_nudge agent=%s level=%d round=%d",
                      aid, _nudge_level, rounds)
                _nudge_level += 1
                _soft_at = rounds + _soft_step
            _bus_msgs = assistant_agents.drain_messages(agent)
            if _bus_msgs:
                convo.append({"role": "user",
                              "content": "[agent coordination]\n"
                              + assistant_agents.format_messages(_bus_msgs)})
            # Sub-agents compact too, but only on whole turns so a tool result
            # is never separated from its assistant tool_calls turn. Flush the
            # dropped context to episodic memory first.
            if (_ctx_limit > 0
                    and _estimate_tokens(convo) >= int(_ctx_limit * _pct / 100)):
                _compacted, _dropped, _ = _compact_agent_messages(
                    convo, _ctx_limit, _pct)
                if _dropped:
                    _flush_agent_context(agent, _dropped)
                    convo = _compacted
            payload = {"model": payload_model, "messages": convo,
                       "stream": True}
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
            text, reasoning, calls = "", "", {}
            last_err = None
            for attempt in range(model_retry.MAX_ATTEMPTS):
                if agent["cancel"].is_set():
                    raise asyncio.CancelledError()
                content_parts, reasoning_parts, calls = [], [], {}

                async def absorb(src):
                    rc = (src.get("reasoning_content") or src.get("reasoning")
                          or src.get("thinking"))
                    if rc:
                        reasoning_parts.append(str(rc))
                        assistant_agents.append_live(aid, str(rc), True)
                    cc = src.get("content")
                    if isinstance(cc, list):
                        cc = "".join(str((x or {}).get("text") or "")
                                     if isinstance(x, dict) else str(x) for x in cc)
                    if cc:
                        content_parts.append(str(cc))
                        assistant_agents.append_live(aid, str(cc), False)
                    for tc in (src.get("tool_calls") or []):
                        idx = tc.get("index", 0)
                        slot = calls.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])

                try:
                    # Thinking fallback: a rejected thinking spelling is resent
                    # with the next rung here, without using a model retry.
                    while True:
                        async with client.stream(
                                "POST", _openai_chat_url(base),
                                json=_tp_sub.apply(payload),
                                headers=headers) as r:
                            if r.status_code != 200:
                                body = (await r.aread()).decode("utf-8", "replace")
                                if _tp_sub.step_down(r.status_code, body):
                                    _alog("thinking_fallback agent=%s model=%s "
                                          "level=%s now=%s", aid, payload_model,
                                          _tp_sub.level, _tp_sub.describe(),
                                          level=logging.WARNING)
                                    assistant_agents.add_step(
                                        aid, "retry", "thinking",
                                        _tp_sub.describe()[:400])
                                    assistant_agents.reset_live(aid)
                                    continue
                                raise RuntimeError(_model_failure_text(
                                    f"HTTP {r.status_code}: {body[:500]}", model))
                            ctype = (r.headers.get("content-type") or "").lower()
                            if "text/event-stream" not in ctype:
                                ev = json.loads(await r.aread())
                                choice = (ev.get("choices") or [{}])[0]
                                await absorb(choice.get("message") or {})
                            else:
                                async for line in r.aiter_lines():
                                    t = (line or "").strip()
                                    if not t.startswith("data:"):
                                        continue
                                    data = t[5:].strip()
                                    if data == "[DONE]":
                                        break
                                    try:
                                        ev = json.loads(data)
                                    except Exception:
                                        continue
                                    ch = ev.get("choices") or []
                                    if ch:
                                        await absorb(ch[0].get("delta") or {})
                        break
                    text = "".join(content_parts)
                    reasoning = "".join(reasoning_parts)
                    last_err = None
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    msg = str(e)
                    assistant_agents.reset_live(aid)
                    if (attempt < model_retry.MAX_ATTEMPTS - 1
                            and _is_model_retryable(msg)):
                        assistant_agents.add_step(
                            aid, "retry", "model",
                            f"attempt {attempt + 1} failed: {msg[:400]}")
                        convo.append({"role": "user",
                                      "content": _model_retry_nudge(msg)})
                        delay = model_retry.backoff_delay(
                            attempt, model_retry.parse_retry_after(msg))
                        await asyncio.sleep(delay)
                        continue
                    raise
            if last_err is not None:
                raise last_err
            if not calls:
                if (agent.get("board_dir") and not agent.get("_plan_posted")
                        and rounds == 0):
                    convo.append({"role": "user",
                                  "content": _board_nudge(agent)})
                    rounds += 1
                    continue
                text = (text or "").strip()
                if tools and _looks_like_premature_stop(text) and _auto_continues < 6:
                    # Narrated the next step without calling a tool — keep the
                    # sub-agent going instead of ending it mid-task.
                    _auto_continues += 1
                    convo.append({"role": "assistant", "content": text})
                    convo.append({"role": "user", "content":
                        "[continue] You said you were about to act but did not "
                        "call a tool. Do it now — call the appropriate tool(s), "
                        "finish the task, then report."})
                    _alog("agent_premature_stop_nudge agent=%s round=%d "
                          "continues=%d", aid, rounds, _auto_continues)
                    continue
                if not text:
                    text = _agent_fallback_result(agent)
                assistant_agents.add_message(aid, "assistant", text, reasoning)
                assistant_agents.set_result(aid, text,
                                            **_parse_agent_report(text))
                return
            _auto_continues = 0  # tool calls made; reset stall counter
            ordered = [{
                "id": s.get("id") or f"call_{i}",
                "type": "function",
                "function": {"name": s.get("name") or "",
                             "arguments": s.get("arguments") or "{}"},
            } for i, s in sorted(calls.items())]
            convo.append({"role": "assistant", "content": text,
                          "tool_calls": ordered})
            assistant_agents.add_message(aid, "assistant", text, reasoning,
                                         ordered)
            for tc in ordered:
                if agent["cancel"].is_set():
                    raise asyncio.CancelledError()
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                raw = fn.get("arguments") or "{}"
                args, parse_err = None, ""
                try:
                    args = json.loads(raw) if isinstance(raw, str) else raw
                except Exception as e:  # noqa: BLE001
                    parse_err = str(e)
                if args is not None and not isinstance(args, dict):
                    parse_err = "arguments must be a JSON object"
                if parse_err:
                    args = {}
                    err = (f"[error] {name} arguments were not valid JSON: "
                           f"{parse_err}. The tool was not executed.")
                    assistant_agents.add_step(aid, "tool_result", name, err)
                    convo.append({"role": "tool",
                                  "tool_call_id": tc.get("id") or "call",
                                  "content": err})
                    if fmt_retries < 2:
                        fmt_retries += 1
                        convo.append({"role": "user",
                                      "content": _invalid_tool_args_nudge(
                                          name, parse_err)})
                    continue
                sig = name + "|" + str(raw)
                sig_counts[sig] = int(sig_counts.get(sig, 0)) + 1
                # Repeated identical tool calls are not a failure condition;
                # the soft round nudges handle stalls without ending the run.
                assistant_agents.add_step(aid, "tool_call", name,
                                          json.dumps(args)[:1000])
                spec = dispatch.get(name) or {}
                if spec.get("kind") == "board":
                    agent_board = ""
                    if agent.get("board_card_id"):
                        _ac = assistant_board.get_card(
                            agent.get("owner") or "",
                            str(agent.get("board_card_id") or ""))
                        agent_board = str(_ac.get("chat_id") or "")
                    text_out = await _handle_board_tool(
                        spec.get("tool"), args, agent.get("owner") or "",
                        agent_board, user, session,
                        board_dir=agent.get("board_dir") or "",
                        agent_name=agent.get("name") or agent["id"])
                    if (name == "board_post"
                            and str(args.get("type") or "") == "plan"):
                        agent["_plan_posted"] = True
                elif spec.get("kind") == "todos":
                    todos = _normalize_todos(args)
                    assistant_agents.set_todos(aid, todos)
                    text_out = _todo_summary(todos)
                elif spec.get("kind") == "agent_bus":
                    text_out = await _handle_agent_bus_tool(
                        spec.get("tool"), args,
                        owner=agent.get("owner") or "", agent=agent)
                elif spec.get("kind") == "ask_user_events":
                    text_out = await _ask_user_via_events(
                        agent.get("owner") or "", args, user)
                elif spec.get("kind") == "board_verdict":
                    text_out = _handle_board_verdict(agent, args)
                elif spec.get("kind") == "spill":
                    text_out = _read_spill(agent.get("owner") or "", args)
                else:
                    text_out = await _execute_tool_text(
                        name, args, spec, user, session, terminal_err,
                        owner=agent.get("owner") or "", companion=companion,
                        store_key=agent.get("store_key") or "",
                        agent_rules=agent.get("agent_rules") or [])
                # Big results are stored whole; the sub-agent sees head and
                # tail plus an id for read_tool_output (as the main chat does).
                text_out, _ = _spill_show(
                    agent.get("owner") or "",
                    str(agent.get("parent_chat") or ""), name, text_out)
                assistant_agents.add_step(aid, "tool_result", name, text_out)
                convo.append({"role": "tool",
                              "tool_call_id": tc.get("id") or "call",
                              "content": text_out})
                if _tool_args_retryable(name, text_out) and fmt_retries < 2:
                    fmt_retries += 1
                    convo.append({"role": "user",
                                  "content": _tool_args_retry_nudge(
                                      name, text_out)})
                elif _tool_failed(text_out):
                    convo.append({"role": "user",
                                  "content": _tool_failure_nudge(
                                      name, text_out)})
            if (agent.get("board_dir") and not agent.get("_plan_posted")
                    and rounds == 0):
                convo.append({"role": "user", "content": _board_nudge(agent)})
            rounds += 1


async def _handle_agent_bus_tool(tool, args, *, owner: str,
                                 agent: dict | None = None,
                                 scope: str = "", from_name: str = "") -> str:
    """Shared agent-to-agent coordination bus (message_agents / read)."""
    owner = str(owner or "")
    if agent is not None:
        scope = assistant_agents.scope_of(agent)
        from_id = str(agent.get("id") or "")
        from_name = str(agent.get("name") or from_id)
    else:
        from_id = "orchestrator"
        from_name = from_name or "orchestrator"
    if tool == "read_agent_messages":
        try:
            msgs = (assistant_agents.drain_messages(agent) if agent is not None
                    else assistant_agents.drain_orchestrator(owner, scope))
        except Exception as e:  # noqa: BLE001
            return f"[error] {e}"
        if not msgs:
            return "No new messages."
        return assistant_agents.format_messages(msgs)
    if tool == "message_agents":
        to = str(args.get("to") or "*").strip() or "*"
        text = str(args.get("text") or "")
        try:
            m = assistant_agents.send_message(
                owner, scope, from_id, to, text, from_name=from_name)
        except ValueError as e:
            return f"[error] {e}"
        except Exception as e:  # noqa: BLE001
            return f"[error] {e}"
        return f"Message sent to {to} (seq {m.get('seq')})."
    return f"[error] unknown agent bus tool: {tool}"


async def _handle_agent_tool(tool, args, ctx, c, request, fwd,
                             user, session, companion: bool = False) -> str:
    owner = _owner(request)
    key = _store_key(request)
    if tool == "spawn_agents":
        tasks = args.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            return "[error] spawn_agents needs a non-empty tasks array"
        tasks = tasks[:assistant_agents.MAX_TASKS_PER_SPAWN]
        default_model = str(args.get("model") or c.model or "").strip()
        settings = _load_settings(owner, key)
        agent_models = settings.get("agent_models") or {}
        existing = assistant_agents.active_ids(owner)
        if len(existing) >= assistant_agents.MAX_AGENTS_PER_OWNER:
            return (f"[error] agent limit reached "
                    f"({assistant_agents.MAX_AGENTS_PER_OWNER} active)")
        # Phase 0 coordination: a multi-agent spawn gets one shared run board
        # + contract in the master space. Single agents join an existing run.
        run = _board_get(owner, getattr(c, "chat_id", "") or "")
        if not run and len(tasks) > 1:
            goal = next((m.content for m in reversed(c.messages)
                          if getattr(m, "role", "") == "user"), "")
            desc = []
            for t in tasks:
                if isinstance(t, str):
                    t = {"task": t}
                if isinstance(t, dict) and str(t.get("task") or "").strip():
                    desc.append({"name": str(t.get("name") or t.get("task"))[:80],
                                 "task": str(t.get("task"))[:1000]})
            run = await _ensure_board_run(
                owner, getattr(c, "chat_id", "") or "", user, session,
                goal, desc)
        created, errors = [], []
        for t in tasks:
            if isinstance(t, str):
                t = {"task": t}
            if not isinstance(t, dict):
                continue
            task = str(t.get("task") or "").strip()
            if not task:
                continue
            role = str(t.get("agent") or "")
            override = str(t.get("model")
                           or (agent_models.get(role) or "")).strip()
            model, warn = _resolve_agent_model(
                override or default_model, default_model, owner)
            if not model:
                errors.append(warn or "no valid model")
                continue
            if warn:
                # keep the task running on the chat model, but surface the
                # bad override so the orchestrator can correct itself.
                errors.append(warn)
            prof = _agent_profile(
                owner, key, role,
                include_team=(_control_identity()
                              or _agents_addon_allowed(key)))
            if prof and prof.get("model") and not override:
                model = str(prof["model"])
            if model.startswith("prov:") and not _provider_for_model(
                    owner, key, model):
                errors.append(f"{model}: provider is not configured")
                continue
            if not model.startswith(("prov:", "harness:")):
                try:
                    _check_cloud_model(model, owner)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{model}: {e}")
                    continue
            if model.startswith("harness:"):
                if (assistant_agents.active_count_for_model(owner, model)
                        >= assistant_agents.HARNESS_SUBAGENT_CONCURRENCY):
                    errors.append(f"{model}: harness ACP sub-agent limit reached")
                    continue
            elif assistant_agents.subagent_capacity(model) <= 0:
                errors.append(f"{model}: no spare inference slots for sub-agents")
                continue
            a = assistant_agents.create(
                owner, key, str(t.get("name") or task)[:80], model, task,
                parent_chat=getattr(c, "chat_id", "") or "")
            a["max_rounds"] = 0  # unlimited; sub-agent applies soft nudges
            a["auto_continue"] = bool(t.get("auto_continue", True))
            if prof:
                a["agent_profile"] = prof.get("id") or ""
                a["profile_system"] = str(prof.get("system") or "")
                a["agent_rules"] = prof.get("permissions") or []
                a["memory"] = prof.get("memory") or {}
                a["capabilities"] = prof.get("capabilities") or []
            if run:
                a["run_id"] = run.get("run_id") or ""
                a["board_dir"] = run.get("dir") or ""
            if args.get("track_on_board", True) is not False:
                # Board tracking is optional. No board means run the agent
                # unmirrored; never block delegation or create an ad-hoc board.
                chat_board = getattr(c, "chat_id", "") or ""
                board = str(args.get("board_id") or "")
                if not board and chat_board:
                    try:
                        board = assistant_board.ensure_board(
                            owner, chat_board, "Chat board")["id"]
                    except Exception:
                        board = chat_board
                if not board:
                    board = assistant_board.current_board(owner)
                if board:
                    try:
                        card = assistant_board.create_card(
                            owner, board,
                            str(t.get("name") or task)[:120], task,
                            priority=1, model=model,
                            agent_profile=str((prof or {}).get("id") or ""),
                            status="ready", created_by_type="agent",
                            created_by="spawn_agents")
                        assistant_board.claim_card(owner, card["id"],
                                                   agent_id=a["id"])
                        a["board_card_id"] = card["id"]
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"board: {e}")
            async def _runner(ag, ctx=ctx, _card=bool(a.get("board_card_id"))):
                try:
                    if str(ag.get("model") or "").startswith("harness:"):
                        await _run_harness_agent(
                            ag, ctx, c, fwd, user, session, companion)
                    elif _card:
                        await _run_board_card_agent(
                            ag, ctx, c, fwd, user, session, companion)
                    else:
                        await _run_subagent(
                            ag, ctx, c, fwd, user, session, companion)
                finally:
                    _post_agent_report_if_needed(ag, ctx)
            assistant_agents.spawn(a, _runner)
            created.append(a)
        if not created:
            extra = ("\n" + "\n".join(errors)) if errors else ""
            return "[error] no agents started" + extra
        ids = [a["id"] for a in created]
        ctx.setdefault("spawned_ids", []).extend(ids)
        if args.get("wait"):
            timeout = float(args.get("timeout_seconds") or 300)
            res = await assistant_agents.wait(ids, timeout)
            ctx.setdefault("reported_ids", set()).update(ids)
            extra = ("\n\n" + "\n".join(errors)) if errors else ""
            return "\n\n".join(_agent_report(a) for a in res) + extra
        lines = ["started %d sub-agent(s): %s" % (
            len(created),
            ", ".join(f"{a['id']} ({a['name']}, {a['model']})"
                      for a in created))]
        models = sorted({a["model"] for a in created})
        lines.append("sub-agent capacity: " + ", ".join(
            f"{m}={assistant_agents.subagent_capacity(m)}"
            + (f" (~{assistant_agents.context_per_slot(m)} tokens each)"
               if assistant_agents.context_per_slot(m) else "")
            for m in models))
        lines.append("Call wait_agents with these ids (or none to wait for "
                     "all) when you need their results.")
        if errors:
            lines.append("skipped: " + "; ".join(errors))
        return "\n".join(lines)
    if tool == "wait_agents":
        ids = args.get("ids")
        if not isinstance(ids, list) or not ids:
            ids = assistant_agents.active_ids(owner)
        ids = [str(x) for x in ids][:64]
        timeout = float(args.get("timeout_seconds") or 300)
        res = await assistant_agents.wait(ids, timeout)
        ctx.setdefault("reported_ids", set()).update(ids)
        if not res:
            return "No matching sub-agents."
        return "\n\n".join(_agent_report(a) for a in res)
    if tool == "cancel_agent":
        aid = str(args.get("id") or "")
        a = assistant_agents.get(aid)
        if not a or a.get("owner") != owner:
            return "[error] agent not found"
        assistant_agents.cancel(aid)
        return f"cancelled {aid}"
    return "[error] unknown agent tool"


# Soft "keep going" nudges. The turn is never hard-stopped by a round count;
# instead, once the soft threshold is reached the loop injects one of these as
# a user message — light first, then more firmly — and keeps working. A plain
# user "keep going" was enough to resume stalled work, so automate that.
_ROUND_NUDGES = (
    "You've done a lot of work already. If the task isn't finished, continue "
    "with the next concrete step — don't stop early or just summarise.",
    "You are not done yet. Keep using tools and finish the actual work, then "
    "verify it. Don't wrap up while the task is incomplete.",
    "Do NOT stop. Continue until the task is fully done and verified. If you "
    "are genuinely blocked, state the blocker instead of ending the turn.",
)


def _round_nudge(level: int) -> str:
    return _ROUND_NUDGES[min(max(0, int(level)), len(_ROUND_NUDGES) - 1)]


_PREMATURE_STOP_RE = re.compile(
    r"\b(let me|let'?s|i'?ll|i will|i'?m going to|i am going to|"
    r"now (?:i|i'?ll|we|the|let)|"
    r"next[,:]?\s*(?:i|i'?ll|the|we)|"
    r"going to (?:check|verify|look|read|run|inspect|fix|update|add|write|"
    r"create|apply|search|grep|edit)|"
    r"about to (?:check|verify|read|run|inspect|look)|"
    r"remaining[: ]|next steps?[: ]|still need|to finish[: ]|after that,? )",
    re.I)

_GERUND_STOP_RE = re.compile(
    r"(?:^|[.!?:]\s+)(?:checking|verifying|reading|looking|inspecting|"
    r"searching|running|examining|reviewing|updating|adding|writing|fixing|"
    r"applying|confirming|testing|scanning|validating|wiring|editing|"
    r"opening|listing|grepping)\b",
    re.I)


def _looks_like_premature_stop(text: str) -> bool:
    """True when a no-tool-call reply is really an 'I'm about to act' note.

    A model that narrates the next step ("Let me verify…", "Now the badge
    style…", "Next I'll…") without actually calling a tool otherwise ends the
    turn mid-task. Such a reply is a continuation cue, not a final answer.
    """
    t = str(text or "").strip()
    if not t or len(t) > 600:
        return False
    low = t.lower()
    # Genuine hand-backs / questions to the user are real endings.
    if ("let me know" in low or "would you like" in low
            or "shall i" in low or t.rstrip().endswith("?")):
        return False
    # A structured multi-paragraph answer is a real final, not a cue.
    if t.count("\n") >= 3 and len(t) > 300:
        return False
    # A short reply that opens with "Now ..." is almost always mid-plan.
    if low.startswith("now ") and len(t) < 400:
        return True
    return bool(_PREMATURE_STOP_RE.search(t) or _GERUND_STOP_RE.search(t))


_COMPLETION_RE = re.compile(
    r"\b(done|complete|completed|finished|implemented|verified|passing|"
    r"tests? pass|all set|summary|ready to|that'?s it|wrapped up|solved)\b",
    re.I)


def _short_unfinished(text: str) -> bool:
    """A short no-tool reply after tool work with NO completion signal.

    Catches bare status/plan lines like "Router is mounted. Final check on
    the helpers…" that don't contain "let me"/"now" and so would otherwise
    end a turn mid-task. A reply that says done/verified/finished is a real
    ending and is never treated as unfinished.
    """
    t = str(text or "").strip()
    if not t or len(t) > 350:
        return False
    low = t.lower()
    if ("let me know" in low or "would you like" in low
            or t.rstrip().endswith("?")):
        return False
    if t.count("\n") >= 3 and len(t) > 200:
        return False
    return not _COMPLETION_RE.search(t)


def _dynamic_round_budget(model: str, task: str) -> int:
    """Round count at which the Harness *nudges* the model to keep going.

    This is a soft trigger, not a hard cap: reaching it injects an escalating
    "keep going" message and the turn continues. Sized by the model's per-slot
    context and task size.
    """
    try:
        ctx = int(assistant_agents.context_per_slot(model) or 8192)
    except Exception:
        ctx = 8192
    base = 12 + min(80, max(0, ctx) // 1024)
    base += min(60, len(str(task or "")) // 300)
    return max(12, min(160, base))


async def _board_spawn_for_request(card: dict, request: Request,
                                   model: str = "") -> str:
    """Spawn a sub-agent to work one Kanban card (request-scoped)."""
    owner = _owner(request)
    key = _store_key(request)
    user = _login_name(request)
    ctx = await run_in_threadpool(_context, request)
    _terminal = _terminal_target(owner, key)
    companion = (_terminal == "companion") and companion_harness.connected(owner)
    ctx["farm_native"] = bool(_control_identity() and _terminal == "farm")
    fwd = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        fwd["cookie"] = "farm_session=" + sid
    tok = access.request_key(request) if request else ""
    if tok:
        fwd["authorization"] = "Bearer " + tok
    session = "assistant-" + owner[:16]
    return await _board_spawn_card(card, owner, key, user, session, ctx,
                                   fwd, companion, model=model)


def _board_agent_model(owner: str, key: str, card: dict, prof,
                       explicit: str = "") -> str:
    """Resolve a board card model with the unified/per-agent switch.

    unified (default): every board role uses the Chat model.
    off: role-specific override -> card model -> role file model -> Chat model.
    """
    settings = _load_settings(owner, key)
    chat = _effective_chat_model(owner, key, settings)
    if str(explicit or "").strip():
        return str(explicit).strip()
    unified = settings.get("board_unified_model", True) is not False
    if unified:
        return chat or str(card.get("assignee_model") or "").strip() or \
            str((prof or {}).get("model") or "").strip()
    per = settings.get("agent_models") or {}
    role = str(card.get("agent_profile") or "")
    return (str(per.get(role) or "").strip()
            or str(card.get("assignee_model") or "").strip()
            or str((prof or {}).get("model") or "").strip()
            or chat)


async def _board_spawn_card(card: dict, owner: str, key: str, user: str,
                            session: str, ctx: dict, fwd: dict,
                            companion: bool, model: str = "") -> str:
    settings = _load_settings(owner, key)
    chat_id = str(card.get("chat_id") or "")
    board_settings = assistant_board.get_settings(owner, chat_id)
    prof = _agent_profile(owner, key,
                          str(card.get("agent_profile") or ""),
                          include_team=True)
    m = _board_agent_model(owner, key, card, prof, explicit=model)
    if not m:
        raise RuntimeError("no model selected for this card")
    try:
        cap = assistant_agents.subagent_capacity(m)
        active = assistant_agents.active_count_for_model(owner, m)
    except Exception:
        cap, active = 0, 0
    if cap <= 0 or active >= cap:
        raise RuntimeError(f"no spare sub-agent slots for {m}")
    task = ("Complete this Kanban card. Do the actual work, then return a "
            "concise report with what you changed/verified and any blockers.\n\n"
            f"Card: {card.get('title') or ''}\n\n{card.get('body') or ''}")
    ws_type = str(card.get("workspace_type") or "scratch")
    ws_path = str(card.get("workspace_path") or "")
    if ws_type == "dir" and ws_path:
        task += ("\n\nWorkspace: work only in the existing directory "
                 f"{ws_path}. Do not modify files outside it.")
    elif ws_type == "worktree" and ws_path:
        task += ("\n\nWorkspace: use the git worktree at "
                 f"{ws_path} (create it if missing). Report the branch/files.")
    else:
        task += ("\n\nWorkspace: use a temporary scratch directory for this "
                 "card; do not leave unrelated files in the repository.")
    try:
        _comments = assistant_board.list_comments(owner, str(card.get("id") or ""))
        if _comments:
            task += "\n\nRecent card comments:\n" + "\n".join(
                f"- {c.get('author_name') or c.get('author_type') or 'user'}: "
                f"{str(c.get('body') or '')[:1000]}" for c in _comments[-8:])
    except Exception:
        pass
    if board_settings.get("worktree_isolation"):
        task += ("\n\nUse an isolated git worktree (worktree_create) if the "
                 "tools are available, and report its path/branch and files "
                 "changed so the card can be reviewed and landed.")
    budget = 0  # unlimited; the sub-agent loop applies its own soft nudges
    c = ChatIn(model=m, capability="chat",
               messages=[Msg(role="user", content=task)],
               system_prompt=str(settings.get("system_prompt") or ""),
               skills=settings.get("skills") or [],
               mcp_servers=settings.get("mcp_servers"),
               plugin_tools=settings.get("plugin_tools"),
               prompts=settings.get("prompts"),
               terminal_enabled=bool(settings.get("terminal")),
               collection=str(settings.get("collection") or ""),
               embedding_model=str(settings.get("embedding_model") or ""),
               max_rounds=budget, chat_id=chat_id, images=[])
    a = assistant_agents.create(owner, key, "card: " + str(card.get("title") or ""),
                                m, task, parent_chat=chat_id)
    a["backend"] = _terminal_target(owner, key)
    a["board_card_id"] = str(card.get("id") or "")
    a["max_rounds"] = budget
    if prof:
        a["agent_profile"] = prof.get("id") or ""
        a["profile_system"] = str(prof.get("system") or "")
        a["agent_rules"] = prof.get("permissions") or []
        a["memory"] = prof.get("memory") or {}
        a["capabilities"] = prof.get("capabilities") or []
    try:
        a["max_identical"] = int(
            board_settings.get("max_identical_steps") or 6)
    except Exception:
        a["max_identical"] = 6
    try:
        if str(card.get("assignee_model") or "") != m:
            assistant_board.update_card(
                owner, str(card.get("id") or ""), model=m,
                updated_by="harness")
    except Exception:
        pass
    try:
        assistant_board.claim_card(owner, str(card.get("id") or ""), agent_id=a["id"])
    except Exception:
        assistant_agents.remove(owner, a["id"])
        raise
    assistant_agents.spawn(
        a, lambda ag, ctx=ctx: _run_board_card_agent(
            ag, ctx, c, fwd, user, session, companion))
    return a["id"]


async def _planner_chat(owner: str, key: str, model: str, fwd: dict,
                        system: str, user: str) -> str:
    """One-shot, tool-free completion used by the self-healing planner."""
    if not model:
        return ""
    try:
        provider = _provider_for_model(owner, key, model)
        cloud = (not provider) and str(model).startswith("ollama:")
        payload_model = (provider["model"] if provider else
                         (model.split("ollama:", 1)[1] if cloud else model))
        if provider:
            base = provider["base_url"]
            pkey = str(provider.get("api_key") or "").strip()
            headers = {"authorization": "Bearer " + pkey} if pkey else {}
        elif cloud:
            ck = secrets_vault.get_ollama_api_key(owner)
            base = OLLAMA_CLOUD_BASE
            headers = {"authorization": f"Bearer {ck}"} if ck else {}
        else:
            base = _gateway_url("")
            headers = dict(fwd or {})
        payload = {
            "model": payload_model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.2, "max_tokens": 1800, "stream": False,
        }
        timeout = httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(_openai_chat_url(base), json=payload,
                                  headers=headers)
            if r.status_code >= 400:
                return ""
            ev = r.json()
            ch = (ev.get("choices") or [{}])[0]
            msg = ch.get("message") or {}
            return str(msg.get("content") or "")
    except Exception:
        return ""


async def _planner_subtasks(owner: str, key: str, card: dict, reason: str,
                            fwd: dict):
    """Ask the chat model to split a card; fall back to a deterministic split."""
    import assistant_board_decompose as dec
    settings = _load_settings(owner, key)
    board_settings = assistant_board.get_settings(
        owner, str(card.get("chat_id") or ""))
    unified = settings.get("board_unified_model", True) is not False
    _eff = _effective_chat_model(owner, key, settings)
    model = str((_eff if unified else (settings.get("planner_model") or _eff))
                or card.get("assignee_model") or "")
    available = []
    try:
        for m in cfg.list_models()[:40]:
            mid = str((m or {}).get("model_id") or "").strip()
            if not mid:
                continue
            try:
                spare = max(0, assistant_agents.subagent_capacity(mid) -
                            assistant_agents.active_count_for_model(owner, mid))
            except Exception:
                spare = 0
            if spare > 0:
                available.append(f"{mid} (spare {spare})")
    except Exception:
        pass
    text = ""
    if model:
        system = ("You plan work. Return ONLY JSON: "
                  '{"subtasks":[{"title":"...","body":"...","model":"..."}]}. '
                  "Use 2-6 self-contained, parallel subtasks. Choose a model "
                  "from the available list or leave it empty.")
        user = (f"Card title: {card.get('title') or ''}\n"
                f"Reason for splitting: {reason}\n\n"
                f"{card.get('body') or ''}\n\n"
                f"Available models: {', '.join(available[:20]) or '(default)'}\n"
                f"Max subtasks: {int(board_settings.get('max_children') or 12)}")
        text = await _planner_chat(owner, key, model, fwd, system, user)
    subs = None
    if text:
        a, b = text.find("{"), text.rfind("}")
        if a >= 0 and b > a:
            try:
                subs = json.loads(text[a:b + 1]).get("subtasks")
            except Exception:
                subs = None
    if not subs:
        subs = dec.fallback_subtasks(card)
    cfgobj = dec.DecomposeConfig(
        max_attempts=int(board_settings.get("max_attempts") or 3),
        max_depth=int(board_settings.get("max_depth") or 3),
        max_children=int(board_settings.get("max_children") or 12),
        max_tool_rounds=int(board_settings.get("max_tool_rounds") or 40),
        max_identical_steps=int(board_settings.get("max_identical_steps") or 6),
        size_threshold=int(board_settings.get("size_threshold") or 6000))
    subs = dec.validate_subtasks(subs, cfgobj)
    fallback_model = str(card.get("assignee_model") or
                         _effective_chat_model(owner, key, settings) or "")
    for item in subs:
        m = str(item.get("model") or "")
        ok = False
        try:
            if m:
                ok = (assistant_agents.subagent_capacity(m) >
                      assistant_agents.active_count_for_model(owner, m))
        except Exception:
            ok = False
        if not ok:
            item["model"] = fallback_model
    return subs, fallback_model


async def _self_heal_card(agent: dict, ctx: dict, c, fwd: dict, user: str,
                          session: str, companion: bool,
                          reason: str) -> bool:
    """Split a card that hit its loop/round budget and dispatch its children."""
    owner = agent.get("owner") or ""
    key = agent.get("store_key") or ""
    card_id = str(agent.get("board_card_id") or "")
    card = assistant_board.get_card(owner, card_id)
    if not card:
        return False
    board_settings = assistant_board.get_settings(
        owner, str(card.get("chat_id") or ""))
    try:
        depth = int(card.get("decomposition_depth") or 0)
        max_depth = int(board_settings.get("max_depth") or 3)
    except Exception:
        depth, max_depth = 0, 3
    if depth >= max_depth:
        assistant_board.fail_card(owner, card_id, agent["id"],
                                  "decomposition_limit: " + reason)
        await _board_alert(owner, card_id, card.get("title") or "",
                           "blocked", "decomposition limit: " + reason)
        return False
    subs, fallback_model = await _planner_subtasks(owner, key, card, reason, fwd)
    try:
        out = assistant_board.decompose_card(
            owner, card_id, subtasks=subs, mode="parallel",
            actor_id="self-heal")
    except Exception as e:  # noqa: BLE001
        assistant_board.fail_card(owner, card_id, agent["id"],
                                  "self-heal failed: " + str(e))
        return False
    children = out.get("children") or assistant_board.children(owner, card_id)
    for child in children:
        if child.get("status") != "ready":
            continue
        model = str(child.get("assignee_model") or fallback_model)
        try:
            await _board_spawn_card(child, owner, key, user, session, ctx,
                                    fwd, companion, model=model)
        except Exception:
            pass
    await _board_alert(owner, card_id, card.get("title") or "",
                       "self_healed",
                       f"split into {len(children)} subtask(s): {reason[:300]}")
    return True


async def _board_alert(owner: str, card_id: str, title: str, status: str,
                       summary: str) -> None:
    """Send a card event to the built-in farm/companion notification inbox."""
    try:
        import assistant_events
        import assistant_notifications
        import companion_harness
        note = {
            "type": "notification",
            "notification": {
                "card_id": card_id, "name": title or "Board card",
                "target": "board",
                "outcome": status,
                "status": "failed" if str(status) in ("failed", "error", "blocked")
                          else "succeeded",
                "summary": str(summary or "")[:2000],
            },
        }
        stored = assistant_notifications.add(owner, note["notification"])
        note["notification"] = stored
        assistant_events.publish(owner, note)
        await companion_harness.broadcast_event(owner, note)
    except Exception:
        pass


_FILE_WRITE_TOOL_NAMES = {
    "write", "edit", "patch", "apply_patch", "write_bin",
    "worktree_create", "vcs_commit", "git_commit",
}


def _agent_changed_files(agent: dict, card: dict) -> list:
    """Heuristic: did this card change any files? Used to decide whether the
    final review agent must run. Explicit tool writes (or card-declared files)
    count; read-only research/planning cards do not."""
    files = [str(x).strip() for x in (card.get("files") or [])
             if str(x).strip()]
    if files:
        return files[:200]
    for s in (agent.get("steps") or []):
        if not isinstance(s, dict) or s.get("kind") != "tool_call":
            continue
        if str(s.get("name") or "") in _FILE_WRITE_TOOL_NAMES:
            return ["(workspace diff — see review findings)"]
    return []


def _spawn_review_agent(agent: dict, ctx: dict, c, fwd: dict, user: str,
                        session: str, companion: bool, card: dict,
                        changed: list) -> dict:
    """Spawn the final review agent bound to `card` (verdict is final)."""
    owner = agent.get("owner") or ""
    key = agent.get("store_key") or ""
    card_id = str(card.get("id") or "")
    model = str(agent.get("model") or getattr(c, "model", "") or "")
    prof = _agent_profile(owner, key, "code-reviewer",
                          include_team=True) or {}
    rmodel = str(prof.get("model") or model)
    ev = card.get("evidence") or {}
    task = (
        "You are the FINAL REVIEW agent for a Kanban card. The implementation "
        "is finished; do not redo it. Decide whether it can land.\n\n"
        f"Card: {card.get('title') or ''}\n\n{card.get('body') or ''}\n\n"
        "Worker report:\n" + str(ev.get("summary") or "")[:8000] + "\n\n"
        "Files changed:\n"
        + ("\n".join("- " + str(f) for f in changed[:50]) or "- (see workspace)")
        + "\n\nInspect the actual change in the workspace (git_status / git_diff, "
        "or read the changed files). Check correctness, scope, tests, secrets, "
        "path confinement, and that it satisfies the card and prior stage "
        "reports. Then call `board_verdict` exactly once with pass or fail and "
        "concrete findings. PASS only when it is safe to land; FAIL must say "
        "exactly what needs fixing.")
    rev = assistant_agents.create(
        owner, key, "review: " + str(card.get("title") or "")[:60],
        rmodel, task, parent_chat=str(card.get("chat_id") or ""))
    rev["run_id"] = str(agent.get("run_id") or "")
    rev["board_dir"] = str(agent.get("board_dir") or "")
    rev["review_card_id"] = card_id
    rev["agent_profile"] = "code-reviewer"
    rev["profile_system"] = str(prof.get("system") or "")
    rev["agent_rules"] = prof.get("permissions") or []
    rev["memory"] = prof.get("memory") or {}
    rev["capabilities"] = prof.get("capabilities") or []
    rev["max_rounds"] = 0  # unlimited; review agent applies soft nudges
    assistant_agents.spawn(
        rev, lambda ag, ctx=ctx: _run_review_agent(
            ag, ctx, c, fwd, user, session, companion))
    return rev


async def _run_review_agent(agent: dict, ctx: dict, c, fwd: dict,
                            user: str, session: str,
                            companion: bool = False) -> None:
    card_id = str(agent.get("review_card_id") or "")
    try:
        await _run_subagent(agent, ctx, c, fwd, user, session, companion)
    finally:
        if card_id and not agent.get("_verdict"):
            try:
                assistant_board.apply_verdict(
                    agent.get("owner") or "", card_id, "fail",
                    text=("Reviewer finished without calling board_verdict; "
                          "treated as FAIL. Inspect the change manually."),
                    actor=str(agent.get("id") or ""))
                assistant_events.publish(agent.get("owner") or "", {
                    "type": "board", "card_id": card_id,
                    "action": "review_verdict"})
            except Exception:
                pass


async def _run_board_card_agent(agent: dict, ctx: dict, c, fwd: dict,
                                user: str, session: str,
                                companion: bool = False) -> None:
    aid = agent["id"]
    owner = agent.get("owner") or ""
    card_id = str(agent.get("board_card_id") or "")
    stop = asyncio.Event()

    async def _heartbeat():
        while not stop.is_set():
            try:
                assistant_board.heartbeat(owner, card_id, aid)
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    hb = asyncio.create_task(_heartbeat())
    try:
        await _run_subagent(agent, ctx, c, fwd, user, session, companion)
        a = assistant_agents.get(aid) or {}
        status = str(a.get("status") or "")
        summary = str(a.get("result") or "")
        if status in ("error", "failed"):
            assistant_board.fail_card(owner, card_id, aid,
                                      str(a.get("error") or "agent failed"))
            await _board_alert(owner, card_id, agent.get("name") or "",
                               "failed", str(a.get("error") or "agent failed"))
        else:
            card = assistant_board.get_card(owner, card_id) or {}
            changed = _agent_changed_files(a, card)
            review_requested = False
            if changed:
                try:
                    rev = _spawn_review_agent(agent, ctx, c, fwd, user, session,
                                              companion, card, changed)
                    assistant_board.request_review(
                        owner, card_id, reviewer_agent=rev["id"],
                        files=changed, actor=aid)
                    review_requested = True
                    await _board_alert(
                        owner, card_id, agent.get("name") or "", "review",
                        "final review agent started: " + rev["name"])
                except Exception as e:  # noqa: BLE001
                    _alog("review_spawn_failed card=%s error=%s", card_id,
                          str(e)[:300], level=logging.WARNING)
            if not review_requested:
                assistant_board.complete_card(owner, card_id, aid,
                                              summary=summary)
                await _board_alert(owner, card_id, agent.get("name") or "",
                                   "done", summary)
    except asyncio.CancelledError:
        try:
            assistant_board.release_card(owner, card_id, aid, "cancelled")
        except Exception:
            pass
        raise
    except Exception as e:  # noqa: BLE001
        reason = str(e)
        if any(k in reason for k in ("tool_round_limit", "loop_detected",
                                     "exceeded its round")):
            try:
                if await _self_heal_card(agent, ctx, c, fwd, user, session,
                                         companion, reason):
                    return
            except Exception:
                pass
        try:
            assistant_board.fail_card(owner, card_id, aid, reason)
            await _board_alert(owner, card_id, agent.get("name") or "",
                               "failed", reason)
        except Exception:
            pass
    finally:
        stop.set()
        hb.cancel()
        try:
            await hb
        except (asyncio.CancelledError, Exception):
            pass


def _convo_with_tools(msgs):
    """Rebuild prior assistant turns in proper order for the model.

    Stored assistant turns keep their final text in `content`; the ordered
    `segments` hold the real sequence (text, tool calls, tool results, ...).
    Sent as plain `content`, the model saw no evidence it had searched and
    confabulated ("I didn't actually search"). Reconstruct each such turn as
    the canonical sequence — assistant(content=tool_calls) -> tool(results) ->
    assistant(text) — preserving order. Reasoning segments are skipped on
    purpose: prior thinking is display-only (replaying it loops/confuses the
    model and wastes context); the model needs the tool RESULTS.
    """
    out = []
    idx = 0
    for m in (msgs or []):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            out.append(m)
            continue
        segs = [s for s in (m.get("segments") or []) if isinstance(s, dict)]
        has_tool_seg = any(s.get("type") == "tool" for s in segs)
        legacy = m.get("tools")
        if not has_tool_seg and not legacy:
            out.append(m)
            continue
        if not segs:
            # legacy tools-only message: no order info, append a summary.
            lines = []
            for t in (legacy or [])[:12]:
                if not isinstance(t, dict):
                    continue
                outp = str(t.get("output") or "")
                if len(outp) > 1000:
                    outp = outp[:1000] + " …"
                lines.append(f"- {t.get('name') or 'tool'}"
                             f"({t.get('args') or ''}) => {outp}")
            if lines:
                m = dict(m)
                m["content"] = (str(m.get("content") or "")
                                + "\n\n[tool results from this turn]\n"
                                + "\n".join(lines))
            out.append(m)
            continue

        idx += 1
        call_no = [0]
        pending = []      # tool entries awaiting their tool message
        buf = []          # text pending for the next assistant message
        text_seen = [False]

        def flush():
            if not pending:
                return
            tc = []
            for t in pending:
                call_no[0] += 1
                cid = f"call_{idx}_{call_no[0]}"
                t["_cid"] = cid
                tc.append({"id": cid, "type": "function",
                           "function": {"name": t["_name"],
                                        "arguments": t["_args"]}})
            content = "".join(buf).strip()
            buf.clear()
            out.append({"role": "assistant", "content": content,
                        "tool_calls": tc})
            for t in pending:
                out.append({"role": "tool", "tool_call_id": t["_cid"],
                            "name": t["_name"], "content": t["_out"]})
            pending.clear()

        for s in segs:
            typ = s.get("type")
            if typ == "reasoning":
                continue
            if typ == "text":
                text_seen[0] = True
                if pending:
                    flush()           # the tool block precedes this text
                buf.append(str(s.get("text") or ""))
            elif typ == "tool":
                outp = str(s.get("output") or "")
                if len(outp) > 1000:
                    outp = outp[:1000] + " …"
                pending.append({"_name": str(s.get("name") or "tool"),
                                "_args": str(s.get("args") or "{}") or "{}",
                                "_out": outp})
        flush()
        tail = "".join(buf).strip()
        if tail:
            out.append({"role": "assistant", "content": tail})
        elif not text_seen[0]:
            c = str(m.get("content") or "").strip()
            if c:
                out.append({"role": "assistant", "content": c})
    return out


def _turn_path(owner: str, chat_id: str) -> str:
    base = os.path.normpath(os.path.join(runtime_paths.data_dir(), "config", "assistant", "turns"))
    path = os.path.normpath(os.path.join(base, _safe_part(owner), _safe_part(chat_id) + ".json"))
    if not path.startswith(base + os.sep):
        raise ValueError("turn path outside the turns folder")
    return path


def _journal_turn(owner: str, chat_id: str, model: str, convo,
                  status: str, final: str = "") -> None:
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return
    try:
        rows = []
        for m in (convo or []):
            if not isinstance(m, dict):
                continue
            row = {k: m.get(k) for k in
                   ("role", "content", "tool_calls", "tool_call_id")
                   if m.get(k) is not None}
            rows.append(row)
        rows = rows[-600:]
        path = _turn_path(owner, chat_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"owner": owner, "chat_id": chat_id,
                       "model": str(model or ""), "status": status,
                       "updated": time.time(),
                       "final": str(final or "")[:200000],
                       "convo": rows}, f)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _load_turn(owner: str, chat_id: str) -> dict:
    try:
        with open(_turn_path(owner, chat_id), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _assistant_tool_chat(msgs, c, request, fwd, hits, tools,
                               dispatch, terminal_enabled, ctx=None,
                               companion=False, base_url="", model_id="",
                               agent_rules=None, max_rounds=0,
                               plugin_owner="", fallbacks=None,
                               provider_kind=""):
    user = _login_name(request)
    session = "assistant-" + _owner(request)[:16]
    base = base_url or _gateway_url("")
    model = model_id or c.model
    convo = _convo_with_tools(msgs)
    _cfg_rounds, _cfg_same = _loop_limits(_owner(request), _store_key(request))
    _task_hint = " ".join(str(m.get("content") or "")
                          for m in (msgs or [])[-3:])
    # The harness imposes no hard round cap by itself — only an explicit
    # caller max_rounds bounds the turn. Otherwise the loop injects
    # escalating "keep going" nudges once the soft threshold is reached.
    max_rounds = int(max_rounds or 0)
    _soft_at = (_dynamic_round_budget(model, _task_hint)
                if max_rounds <= 0 else 0)
    _soft_step = max(15, _soft_at // 2) if _soft_at else 0
    _nudge_level = 0

    async def _run(q):
        nonlocal convo, tools, _soft_at, _soft_step, _nudge_level
        nonlocal model, base
        _targets = ([{"id": str(model), "model": model, "base": base,
                      "headers": dict(fwd)}] + list(fallbacks or []))
        _ti = 0
        req_headers = dict(fwd)
        # Thinking control: one ladder per (model, base) for this turn, so a
        # rejected spelling is not retried on later tool rounds.
        _tplans: dict = {}

        def _tplan(settings_):
            tid = (str(getattr(c, "model", "") or model) if _ti == 0
                   else str(_targets[_ti].get("id") or model))
            k = (tid, str(base))
            if k not in _tplans:
                _tplans[k] = thinking.Plan(
                    str(model),
                    thinking.level_for(settings_, tid,
                                       getattr(c, "thinking", "")),
                    _thinking_kind(base, provider_kind if _ti == 0 else ""),
                    str(base))
            return _tplans[k]
        ev_owner = _owner(request)
        ev_session = getattr(c, "chat_id", "") or session
        try:
            await companion_harness.broadcast_event(ev_owner, {
                "type": "session.created",
                "properties": {"id": ev_session, "model": model},
            })
            last_user = next((m for m in reversed(c.messages or [])
                              if getattr(m, "role", "") == "user"), None)
            if last_user is not None:
                await companion_harness.broadcast_event(ev_owner, {
                    "type": "message.updated",
                    "properties": {"sessionID": ev_session, "role": "user",
                                   "content": str(getattr(last_user, "content", ""))[:8000]},
                })
        except Exception:
            pass
        final = ""
        content_streamed = False
        terminal_err = ""
        ask_used = False
        if (terminal_enabled and not companion
                and not (ctx or {}).get("farm_native")):
            terminal_err = await run_in_threadpool(_ensure_terminal_sync)
        timeout = httpx.Timeout(connect=10.0, read=7200.0, write=60.0,
                                pool=60.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            rounds = 0
            empty_retries = 0
            fmt_retries = 0
            recent_sigs = []
            sig_counts = {}
            final_status_msg = False
            _auto_continues = 0
            _did_tools = False
            model_retries = 0
            while True:
                if max_rounds and rounds >= int(max_rounds):
                    final = f"Stopped after {max_rounds} tool rounds."
                    final_status_msg = True
                    break
                rounds += 1
                if _soft_at and rounds >= _soft_at:
                    # Soft, escalating "keep going" nudge — never a stop.
                    convo.append({"role": "user",
                                  "content": _round_nudge(_nudge_level)})
                    _alog("round_nudge level=%d round=%d",
                          _nudge_level, rounds)
                    _nudge_level += 1
                    _soft_at = rounds + _soft_step
                _bus_scope = ""
                try:
                    _run = _board_get(_owner(request),
                                      getattr(c, "chat_id", "") or "") or {}
                    _bus_scope = str(_run.get("run_id")
                                     or getattr(c, "chat_id", "") or "")
                except Exception:
                    _bus_scope = str(getattr(c, "chat_id", "") or "")
                _bus_msgs = assistant_agents.drain_orchestrator(
                    _owner(request), _bus_scope)
                if _bus_msgs:
                    convo.append({"role": "user",
                                  "content": "[agent coordination]\n"
                                  + assistant_agents.format_messages(_bus_msgs)})
                if _steer_key[1]:
                    for _st in _steer_drain(_steer_key):
                        convo.append({"role": "user", "content": _st["text"]})
                        _alog("steer_injected chat=%s round=%d",
                              _steer_key[1], rounds)
                        await q.put(("event", {"user_injected": {
                            "id": _st["id"], "text": _st["text"]}}))
                latest_user = _latest_user_text(convo)
                if plugin_owner and companion_harness.connected(plugin_owner):
                    tr = await _desktop_plugin_transform(
                        plugin_owner, "modelRequest",
                        {"messages": convo, "tools": tools,
                         "session_id": getattr(c, "chat_id", "") or session})
                    if tr.get("allow") is False:
                        final = ("[denied] " + str(tr.get("reason") or
                                 "blocked by a desktop plugin"))
                        final_status_msg = True
                        break
                    if isinstance(tr.get("messages"), list):
                        convo = _ensure_latest_user(tr["messages"], latest_user)
                    if isinstance(tr.get("tools"), list):
                        tools = tr["tools"]
                round_tools = tools
                if empty_retries:
                    round_tools = [t for t in tools
                                   if (t.get("function") or {}).get("name")
                                   != "ask_user"]
                convo = _normalize_system_first(convo)
                _journal_turn(_owner(request),
                              getattr(c, "chat_id", "") or "", model,
                              convo, "running")
                _tsettings = _load_settings(_owner(request),
                                            _store_key(request))
                payload = {"model": model, "messages": convo,
                           "stream": True}
                if round_tools:
                    payload["tools"] = round_tools
                    payload["tool_choice"] = "auto"
                _pcmode = _prompt_cache_mode(_tsettings)
                if _pcmode != "off" and (provider_kind in ("", "local")
                                         or base == _gateway_url("")):
                    payload["cache_prompt"] = True
                elif (_pcmode != "off" and provider_kind == "openai"
                      and _openai_host(base)):
                    payload["prompt_cache_key"] = "farm-" + hashlib.sha256(
                        (str(_owner(request)) + "|" + str(model)).encode()
                    ).hexdigest()[:24]
                if _strict_tools_enabled(_tsettings) and provider_kind == "openai":
                    payload["tools"] = _strict_tools(round_tools)
                if int(getattr(c, "max_tokens", 0) or 0) > 0:
                    payload["max_tokens"] = int(c.max_tokens)
                _tp = _tplan(_tsettings)
                payload = _tp.apply(payload)
                # Leave temperature/max_tokens to the model's own
                # llama-server launch flags. Assistant never overrides them.
                content_parts = []
                _last_usage = {}
                emitted = False
                calls: dict = {}
                last_finish = ""
                reasoning_id = f"r{rounds}"
                await q.put(("event", {"reasoning_start": {
                    "id": reasoning_id}}))
                async def absorb(src):
                    nonlocal emitted
                    rc = (src.get("reasoning_content") or src.get("reasoning")
                          or src.get("thinking"))
                    if rc:
                        await q.put(("delta", {"reasoning_content": str(rc)}))
                        emitted = True
                    cc = src.get("content")
                    if isinstance(cc, list):
                        cc = "".join(
                            str(x.get("text") or "")
                            if isinstance(x, dict) else str(x)
                            for x in cc)
                    if cc:
                        content_parts.append(str(cc))
                        nonlocal content_streamed
                        content_streamed = True
                        await q.put(("delta", {"content": str(cc)}))
                        emitted = True
                    for tc in (src.get("tool_calls") or []):
                        idx = tc.get("index", 0)
                        slot = calls.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])
                        await q.put(("event", {"tool_call_delta": {
                            "index": idx,
                            "id": slot.get("id") or "",
                            "name": slot.get("name") or "",
                            "arguments": slot.get("arguments") or "",
                        }}))
                        emitted = True

                try:
                    async with client.stream(
                            "POST", _openai_chat_url(base),
                            json=payload, headers=req_headers) as r:
                        if r.status_code != 200:
                            body = (await r.aread()).decode("utf-8", "replace")
                            try:
                                detail = (json.loads(body).get("error") or {}).get(
                                    "message") or body[:500]
                            except Exception:
                                detail = body[:500] or str(r.status_code)
                            if (not emitted
                                    and _tp.step_down(r.status_code, detail)):
                                _alog("thinking_fallback model=%s level=%s "
                                      "status=%s now=%s error=%s", model,
                                      _tp.level, r.status_code,
                                      _tp.describe(), str(detail)[:200],
                                      level=logging.WARNING)
                                await q.put(("event", {"thinking_info": {
                                    "level": _tp.level, "model": str(model),
                                    "status": _tp.describe()}}))
                                continue
                            if (_is_quota_error(r.status_code, detail)
                                    and _ti + 1 < len(_targets) and not emitted):
                                _prev = _targets[_ti]["id"]
                                _ti += 1
                                _t = _targets[_ti]
                                if _t.get("kind") == "harness":
                                    try:
                                        await q.put(("event", {"continue": {
                                            "from": _prev, "to": _t["id"],
                                            "reason": str(detail)[:200]}}))
                                    except Exception:
                                        pass
                                    _alog("continue_handoff from=%s to=%s",
                                          _prev, _t["id"], level=logging.WARNING)

                                    async def _emit_h(_c=None, _r=None):
                                        nonlocal content_streamed
                                        if _r:
                                            await q.put(("delta", {
                                                "reasoning_content": _r}))
                                        if _c:
                                            content_parts.append(_c)
                                            content_streamed = True
                                            await q.put(("delta", {"content": _c}))
                                    try:
                                        final = await _harness_handoff(
                                            c, request, _t, convo, _emit_h)
                                        if not final:
                                            final = ("(The harness finished "
                                                     "without text output.)")
                                    except Exception as _he:  # noqa: BLE001
                                        final = _model_failure_text(
                                            str(_he), _t["id"])
                                        final_status_msg = True
                                    break
                                model = _t["model"]
                                base = _t["base"]
                                req_headers = _t["headers"]
                                model_retries = 0
                                try:
                                    await q.put(("event", {"continue": {
                                        "from": _prev, "to": _t["id"],
                                        "reason": str(detail)[:200]}}))
                                except Exception:
                                    pass
                                _alog("continue_switch from=%s to=%s "
                                      "status=%s", _prev, _t["id"],
                                      r.status_code, level=logging.WARNING)
                                continue
                            if (model_retries < model_retry.MAX_ATTEMPTS
                                    and _is_model_retryable(detail)):
                                model_retries += 1
                                _alog("model_retry round=%d attempt=%d error=%s",
                                      rounds, model_retries, str(detail)[:300],
                                      level=logging.WARNING)
                                convo.append({"role": "user",
                                              "content": _model_retry_nudge(detail)})
                                await asyncio.sleep(model_retry.backoff_delay(
                                    model_retries - 1,
                                    model_retry.parse_retry_after(detail)))
                                continue
                            final = _model_failure_text(detail, model)
                            final_status_msg = True
                            break
                        ctype = (r.headers.get("content-type") or "").lower()
                        if "text/event-stream" not in ctype:
                            # Correct fallback only for a server that ignored
                            # stream:true and returned one JSON completion.
                            body = await r.aread()
                            try:
                                ev = json.loads(body)
                                choice = (ev.get("choices") or [{}])[0]
                                await absorb(choice.get("message") or {})
                            except Exception as e:  # noqa: BLE001
                                final = f"Bad non-stream response: {e}"
                                final_status_msg = True
                                break
                        else:
                            # OpenAI/llama.cpp SSE contract: final text is
                            # accumulated from choices[0].delta; the terminal
                            # finish chunk has an empty delta, then [DONE].
                            async for line in r.aiter_lines():
                                t = (line or "").strip()
                                if not t.startswith("data:"):
                                    continue
                                data = t[5:].strip()
                                if data == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data)
                                except Exception:
                                    continue
                                if isinstance(ev.get("usage"), dict):
                                    _last_usage.update(ev["usage"])
                                choices = ev.get("choices") or []
                                if choices:
                                    last_finish = (choices[0].get("finish_reason")
                                                   or last_finish)
                                    await absorb(choices[0].get("delta") or {})
                    if _last_usage:
                        _cached = ((_last_usage.get("prompt_tokens_details")
                                    or {}).get("cached_tokens")
                                   or _last_usage.get("prompt_cache_hit_tokens")
                                   or 0)
                        _alog("usage model=%s prompt=%s completion=%s cached=%s",
                              model, _last_usage.get("prompt_tokens"),
                              _last_usage.get("completion_tokens"), _cached)
                    model_retries = 0
                except asyncio.CancelledError:
                    raise
                except Exception as _e:  # noqa: BLE001
                    _msg = f"{type(_e).__name__}: {_e}"
                    _transient = isinstance(
                        _e, (httpx.TransportError, httpx.TimeoutException))
                    if (model_retries < model_retry.MAX_ATTEMPTS
                            and not emitted
                            and (_transient or _is_model_retryable(_msg))):
                        model_retries += 1
                        _alog("model_transport_retry round=%d attempt=%d "
                              "error=%s", rounds, model_retries,
                              _msg[:300], level=logging.WARNING)
                        convo.append({"role": "user",
                                      "content": _model_retry_nudge(_msg)})
                        await asyncio.sleep(model_retry.backoff_delay(
                            model_retries - 1,
                            model_retry.parse_retry_after(_msg)))
                        continue
                    final = _model_failure_text(_msg, model)
                    final_status_msg = True
                    break
                await q.put(("event", {"reasoning_done": {
                    "id": reasoning_id}}))
                if not calls:
                    # Delegated work is not done just because the orchestrator
                    # stopped talking. Wait for agents it spawned, append their
                    # reports, and let the model fold them into the final answer.
                    reported = ctx.get("reported_ids", set())
                    pending = [i for i in ctx.get("spawned_ids", [])
                               if i not in reported]
                    chat_key = getattr(c, "chat_id", "") or ""
                    if chat_key:
                        try:
                            for a in assistant_agents.list_for(
                                    _owner(request)):
                                aid = str(a.get("id") or "")
                                if (aid and aid not in reported
                                        and (a.get("parent_chat") or "")
                                        == chat_key
                                        and a.get("status") not in
                                        ("done", "error", "cancelled")):
                                    pending.append(aid)
                        except Exception:
                            pass
                    pending = list(dict.fromkeys(pending))
                    if pending:
                        await q.put(("event", {"agents_wait": {
                            "ids": pending}}))
                        res = await assistant_agents.wait(pending, None)
                        ctx.setdefault("reported_ids", set()).update(pending)
                        reports = "\n\n".join(_agent_report(a) for a in res)
                        convo.append({
                            "role": "user",
                            "content": "[sub-agent reports]\n" + reports +
                                       "\n\nFold these results into your final "
                                       "answer. Do not spawn duplicate agents and "
                                       "do not ask the user to repeat the request.",
                        })
                        continue
                    final = "".join(content_parts)
                    _alog("round_no_calls round=%d finish=%s chars=%d",
                          rounds, last_finish or "-", len(final))
                    if not final.strip() and empty_retries < 2:
                        empty_retries += 1
                        convo.append({
                            "role": "user",
                            "content": "[retry] Your previous response was empty. "
                                       "Use the conversation above and return a "
                                       "concise final answer now. Do not call "
                                       "ask_user and do not ask the user to repeat "
                                       "their request. Do not return an empty message.",
                        })
                        continue
                    if not final.strip():
                        final = ("The model returned an empty response twice. "
                                 "Retry the message, switch models, or check the "
                                 "provider log.")
                        final_status_msg = True
                    else:
                        # opencode method: never end a turn while the todo
                        # list still has open items.
                        _pending_todos = []
                        try:
                            _pending_todos = [
                                t for t in _load_master_todos(
                                    _owner(request), _store_key(request),
                                    getattr(c, "chat_id", "") or "")
                                if str(t.get("status") or "") in
                                ("pending", "in_progress")]
                        except Exception:
                            _pending_todos = []
                        if _pending_todos and _auto_continues < 8:
                            _auto_continues += 1
                            _labels = "; ".join(
                                str(t.get("content") or "")[:80]
                                for t in _pending_todos[:8])
                            convo.append({"role": "assistant",
                                          "content": final})
                            convo.append({"role": "user", "content":
                                "[continue] You still have incomplete todos: "
                                + _labels + ". Keep working and check them "
                                "off; do not end the turn until they are done."})
                            _alog("todo_continue_nudge round=%d pending=%d",
                                  rounds, len(_pending_todos))
                            final = ""
                            continue
                        if tools and ((_looks_like_premature_stop(final)
                             or (_did_tools and _short_unfinished(final)))
                                and _auto_continues < 8):
                            # The model narrated the next step instead of doing
                            # it. Keep the turn going and make it call a tool.
                            _auto_continues += 1
                            convo.append({"role": "assistant",
                                          "content": final})
                            convo.append({"role": "user", "content":
                                "[continue] You said you were about to act but "
                                "did not call a tool. Do it now — call the "
                                "appropriate tool(s) and finish the work. Do "
                                "not just narrate or end the turn."})
                            _alog("premature_stop_nudge round=%d continues=%d",
                                  rounds, _auto_continues)
                            final = ""
                            continue
                    break
                empty_retries = 0
                _auto_continues = 0  # progress made; reset stall counter
                _did_tools = True
                ordered = []
                ordered_idx = []
                for oidx in sorted(calls):
                    slot = calls[oidx]
                    ordered.append({
                        "id": slot.get("id") or f"call_{oidx}",
                        "type": "function",
                        "function": {"name": slot.get("name") or "",
                                     "arguments": slot.get("arguments") or "{}"},
                    })
                    ordered_idx.append(oidx)
                convo.append({"role": "assistant",
                              "content": "".join(content_parts),
                              "tool_calls": ordered})
                _tsettings = _load_settings(_owner(request), _store_key(request))
                _parallel = _parallel_tools_ok(model, _tsettings)
                prepared = []
                for tc, oidx in zip(ordered, ordered_idx):
                    fn = tc.get("function") or {}
                    name = str(fn.get("name") or "")
                    raw = fn.get("arguments") or "{}"
                    args, parse_err = None, ""
                    try:
                        args = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception as e:  # noqa: BLE001
                        parse_err = str(e)
                    if args is not None and not isinstance(args, dict):
                        parse_err = "arguments must be a JSON object"
                    if parse_err:
                        args = {}
                    else:
                        try:
                            sig = name + ":" + json.dumps(args, sort_keys=True, default=str)
                        except Exception:
                            sig = name + ":" + raw
                        recent_sigs.append(sig)
                        recent_sigs = recent_sigs[-8:]
                        sig_counts[sig] = int(sig_counts.get(sig, 0)) + 1
                    prepared.append({"tc": tc, "idx": oidx, "name": name,
                                     "args": args, "parse_err": parse_err,
                                     "spec": dispatch.get(name) or {}})
                for p in prepared:
                    if p["parse_err"]:
                        err = (f"[error] {p['name']} arguments were not valid "
                               f"JSON: {p['parse_err']}. The tool was not "
                               "executed.")
                        await q.put(("event", {"tool_call": {
                            "name": p["name"], "arguments": {},
                            "id": p["tc"].get("id") or "",
                            "index": p["idx"]}}))
                        await q.put(("event", {"tool_result": {
                            "name": p["name"], "id": p["tc"].get("id") or "",
                            "output": err[:6000]}}))
                    else:
                        await q.put(("event", {"tool_call": {
                            "name": p["name"], "arguments": p["args"],
                            "id": p["tc"].get("id") or "",
                            "index": p["idx"]}}))
                        _alog("tool_call name=%s arg_keys=%s", p["name"],
                              ",".join(sorted(p["args"].keys()))[:200])
                _plock = asyncio.Lock()
                _psem = asyncio.Semaphore(4)

                async def _run_one(p):
                    nonlocal ask_used
                    if p["parse_err"]:
                        return p, (f"[error] {p['name']} arguments were not "
                                   f"valid JSON: {p['parse_err']}. The tool "
                                   "was not executed.")
                    name, args, spec = p["name"], p["args"], p["spec"]
                    try:
                        async def _exec():
                            if spec.get("kind") == "ask_user":
                                ask_used = True
                                return await _ask_user(args, user, q)
                            if spec.get("kind") == "todos":
                                todos = _normalize_todos(args)
                                chat_id = getattr(c, "chat_id", "") or ""
                                _set_master_todos(_owner(request),
                                                  _store_key(request),
                                                  chat_id, todos)
                                await q.put(("event", {"todos": {
                                    "chat_id": chat_id, "todos": todos}}))
                                return _todo_summary(todos)
                            if spec.get("kind") == "board":
                                return await _handle_board_tool(
                                    spec.get("tool"), args, _owner(request),
                                    "", user, session)
                            if spec.get("kind") == "kanban":
                                return await _handle_kanban_tool(
                                    spec.get("tool"), args, request,
                                    _owner(request),
                                    str(args.get("chat_id") or
                                        getattr(c, "chat_id", "") or ""))
                            if spec.get("kind") == "agents":
                                return await _handle_agent_tool(
                                    spec.get("tool"), args, ctx or {}, c,
                                    request, fwd, user, session,
                                    companion=companion)
                            if spec.get("kind") == "agent_bus":
                                _run = _board_get(_owner(request),
                                                  getattr(c, "chat_id", "") or "") or {}
                                return await _handle_agent_bus_tool(
                                    spec.get("tool"), args,
                                    owner=_owner(request), agent=None,
                                    scope=str(_run.get("run_id")
                                              or getattr(c, "chat_id", "") or ""),
                                    from_name="orchestrator")
                            if spec.get("kind") == "automation":
                                return await _handle_automation_tool(
                                    spec.get("tool"), args, request,
                                    str(getattr(c, "model", "") or ""))
                            if spec.get("kind") == "decision":
                                return await _handle_decision_tool(
                                    args, str(spec.get("model") or ""), request)
                            if spec.get("kind") == "spill":
                                return _read_spill(_owner(request), args)
                            return await _execute_tool_text(
                                name, args, spec, user, session, terminal_err,
                                owner=_owner(request), companion=companion,
                                permission_q=q, store_key=_store_key(request),
                                agent_rules=agent_rules, request=request)
                        if _parallel and name in _PARALLEL_SAFE_TOOLS:
                            async with _psem:
                                text = await _exec()
                        else:
                            async with _plock:
                                text = await _exec()
                    except Exception as e:  # noqa: BLE001
                        import traceback
                        _alog("tool_exception name=%s error=%s trace=%s",
                              name, type(e).__name__ + ": " + str(e),
                              traceback.format_exc()[-2000:])
                        text = (f"[error] {name} raised "
                                f"{type(e).__name__}: {e or '(no message)'}")
                    _alog("tool_result name=%s chars=%d", name, len(text or ""))
                    if (not str(text or "").startswith("[error]")
                            and name in ("write", "edit", "patch")):
                        try:
                            _maybe_auto_reindex(_owner(request),
                                                _store_key(request),
                                                getattr(c, "chat_id", "") or "",
                                                name)
                        except Exception:
                            pass
                    if str(text or "").startswith("[error]"):
                        _alog("tool_error name=%s detail=%s", name,
                              str(text)[:300])
                    shown, spill = _spill_show(
                        _owner(request), getattr(c, "chat_id", "") or "",
                        name, str(text or ""))
                    ev = {"name": name, "id": p["tc"].get("id") or "",
                          "output": shown}
                    if spill:
                        ev["spill_id"] = spill["id"]
                        ev["spill_chars"] = spill["chars"]
                    await q.put(("event", {"tool_result": ev}))
                    return p, shown
                if _parallel and len(prepared) > 1:
                    _results = await asyncio.gather(
                        *(_run_one(p) for p in prepared))
                else:
                    _results = []
                    for p in prepared:
                        _results.append(await _run_one(p))
                for p, text in _results:
                    if p["parse_err"]:
                        convo.append({"role": "tool",
                                      "tool_call_id": p["tc"].get("id") or "call",
                                      "content": text})
                        if fmt_retries < 2:
                            fmt_retries += 1
                            convo.append({"role": "user",
                                          "content": _invalid_tool_args_nudge(
                                              p["name"], p["parse_err"])})
                        continue
                    convo.append({"role": "tool",
                                  "tool_call_id": p["tc"].get("id") or "call",
                                  "content": text})
                    if _tool_args_retryable(p["name"], text) and fmt_retries < 2:
                        fmt_retries += 1
                        convo.append({"role": "user",
                                      "content": _tool_args_retry_nudge(
                                          p["name"], text)})
                    elif _tool_failed(text):
                        convo.append({"role": "user",
                                      "content": _tool_failure_nudge(
                                          p["name"], text)})
        try:
            if final:
                await companion_harness.broadcast_event(ev_owner, {
                    "type": "message.updated",
                    "properties": {"sessionID": ev_session, "role": "assistant",
                                   "content": str(final)[:8000]},
                })
            await companion_harness.broadcast_event(ev_owner, {
                "type": "session.idle",
                "properties": {"id": ev_session},
            })
        except Exception:
            pass
        ctx["turn_done"] = True
        _journal_turn(_owner(request), getattr(c, "chat_id", "") or "",
                      model, convo,
                      "failed" if final_status_msg else "done", final)
        await q.put(("done", (final, content_streamed, final_status_msg)))

    _steer_key = (_owner(request), str(getattr(c, "chat_id", "") or ""))

    async def _run_live(q):
        if _steer_key[1]:
            _steer_open(_steer_key)
        try:
            await _run(q)
        finally:
            if _steer_key[1]:
                _steer_close(_steer_key)

    async def _stream():
        yield ": connected\n\n"
        q: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(_run_live(q))
        # Closing the client connection (Stop) must also close the upstream
        # HTTP stream; Ollama has no cancel endpoint, so the TCP close is the
        # terminate signal that stops cloud generation.
        _outer = asyncio.current_task()
        if _outer is not None:
            _outer.add_done_callback(
                lambda _t: task.cancel() if not task.done() else None)
        final = ""
        content_streamed = False
        final_status_msg = False
        seq = 0
        while True:
            try:
                kind, payload = await asyncio.wait_for(q.get(), timeout=10.0)
            except asyncio.TimeoutError:
                if task.done() and q.empty():
                    break
                yield ": keepalive\n\n"
                continue
            if kind == "delta":
                yield "data: " + json.dumps(
                    {"seq": seq, "choices": [{"delta": payload}]}) + "\n\n"
                seq += 1
                continue
            if kind == "event":
                payload = dict(payload or {})
                payload["seq"] = seq
                seq += 1
                yield "data: " + json.dumps(payload) + "\n\n"
                continue
            if kind == "done":
                if isinstance(payload, tuple):
                    final = payload[0]
                    content_streamed = bool(payload[1])
                    final_status_msg = (bool(payload[2])
                                        if len(payload) > 2 else False)
                else:
                    final = payload or ""
                break
        if task.done():
            try:
                task.result()
            except Exception as e:  # noqa: BLE001
                detail = public_error(e, "error", "stream_task_failed")
                final = f"Tool loop failed: {detail}"
                # A failed turn must not leave its workers running.
                try:
                    assistant_agents.cancel_all(
                        _owner(request), getattr(c, "chat_id", "") or None)
                except Exception:
                    pass
                content_streamed = False
        if hits:
            yield "data: " + json.dumps(
                {"seq": seq, "memory": hits}) + "\n\n"
            seq += 1
        if final and (not content_streamed or final_status_msg):
            # Status messages (cap hit, denial, model failure, empty) are not
            # part of the streamed model text, so emit them even when content
            # was already streamed. Natural final text is skipped here to avoid
            # duplicating what the client already received.
            yield "data: " + json.dumps(
                {"seq": seq,
                 "choices": [{"delta": {"content": final}}]}) + "\n\n"
            seq += 1
        if final:
            yield "data: " + json.dumps(
                {"seq": seq, "final": str(final)[:200000]}) + "\n\n"
            seq += 1
        # Persist the completed turn server-side so a client that disconnects
        # right after the last token (or a farm restart) still has the answer
        # on next load. The client's richer save (tools/reasoning) wins later.
        chat_id = str(getattr(c, "chat_id", "") or "")
        if chat_id:
            try:
                # Save the client's clean conversation (no injected system
                # prompt/tool scaffolding) plus the final assistant turn.
                saved = [{"role": str(getattr(m, "role", "user") or "user"),
                          "content": str(getattr(m, "content", "") or "")}
                         for m in (getattr(c, "messages", None) or [])]
                saved.append({"role": "assistant", "content": str(final or "")})
                await run_in_threadpool(
                    _save_chat, _owner(request), chat_id, saved,
                    None, None, _store_key(request))
            except Exception as e:  # noqa: BLE001
                _alog("turn_persist_failed chat=%s error=%s",
                      chat_id, str(e)[:300], level=logging.WARNING)
        # Structured terminal marker (in addition to [DONE]) so clients can
        # distinguish a clean finish from a truncated stream even when a proxy
        # swallows the [DONE] frame.
        yield "data: " + json.dumps(
            {"seq": seq, "type": "done",
             "final": str(final or "")[:200000]}) + "\n\n"
        seq += 1
        yield "data: [DONE]\n\n"
        _alog("chat_done model=%s mode=tools chars=%d", c.model, len(final or ""))

    return StreamingResponse(_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


_ACP_SESSIONS: dict = {}


def _sse(obj) -> str:
    return "data: " + json.dumps(obj) + "\n\n"


def _backend_refusal_text(backend_id: str, res: dict) -> str:
    code = str((res or {}).get("code") or "backend_unavailable")
    hints = {
        "backend_not_granted": "this account is not granted this harness",
        "backend_unavailable": "no machine is offering this harness",
        "harness_offline": "the machine that hosts it is offline",
        "backend_auth_required": "sign in to the harness on its host",
        "capability_missing": "the harness lacks a required capability",
    }
    return ("Cloud harness '%s' cannot start: %s (%s). If the hosting machine's "
            "companion is offline, reconnect it and retry."
            % (backend_id, hints.get(code, code), code))


_LOCAL_ACP: dict = {}
_ACTIVE_CHAT_TURNS: dict = {}
_LOCAL_ACP_TTL = 7200.0
_LOCAL_ACP_MAX = 8


async def _local_acp_close(entry) -> None:
    try:
        tr = entry.get("transport") if isinstance(entry, dict) else entry
        if tr is not None:
            await tr.close()
    except Exception:
        pass


async def _local_acp_evict(keep=None) -> None:
    now = time.time()
    for k, v in list(_LOCAL_ACP.items()):
        if k == keep:
            continue
        if now - float(v.get("used") or 0) > _LOCAL_ACP_TTL:
            await _local_acp_close(v)
            _LOCAL_ACP.pop(k, None)
    extra = len(_LOCAL_ACP) - _LOCAL_ACP_MAX
    if extra > 0:
        order = sorted(_LOCAL_ACP.items(),
                       key=lambda kv: float(kv[1].get("used") or 0))
        for k, v in order:
            if extra <= 0:
                break
            if k == keep:
                continue
            await _local_acp_close(v)
            _LOCAL_ACP.pop(k, None)
            extra -= 1


async def close_local_acp() -> None:
    for v in list(_LOCAL_ACP.values()):
        await _local_acp_close(v)
    _LOCAL_ACP.clear()


def _recent_transcript(messages, *, limit=40, max_chars=16000) -> str:
    """Compact prior-chat transcript used when a fresh ACP session starts.

    The adapter keeps its own conversation for a live session, so this is only
    prepended to the first prompt after a new session (farm restart, lost
    session) so Claude does not lose the chat context.
    """
    msgs = list(messages or [])
    prior = msgs[:-1][-limit:] if msgs else []
    lines, budget = [], max_chars
    for m in prior:
        role = getattr(m, "role", "") or ""
        content = str(getattr(m, "content", "") or "").strip()
        if not content:
            continue
        if len(content) > 4000:
            content = content[:4000] + " …"
        line = f"{role}: {content}"
        if budget - len(line) < 0:
            break
        budget -= len(line)
        lines.append(line)
    if not lines:
        return ""
    return ("Earlier conversation in this chat (for context; the user's new "
            "message follows):\n" + "\n".join(lines) + "\n\n")


def _machine_context(request) -> str:
    """Tell the external harness which companion is the user's own machine."""
    try:
        owner = _owner(request)
        harnesses = companion_harness.harnesses(owner, include_offline=True)
    except Exception:
        return ""
    if not harnesses:
        return ""
    sel = companion_harness.selected(owner) or ""
    m = next((h for h in harnesses if h.get("id") == sel), None)
    if m is None:
        m = next((h for h in harnesses if h.get("connected")), None)
    if m is None:
        return ""
    name = m.get("name") or m.get("id") or "companion"
    plat = m.get("platform") or ""
    ws = m.get("workspace") or ""
    return ("User's own machine: " + name + (f" ({plat})" if plat else "")
            + (f", workspace {ws}" if ws else "")
            + ". For requests about \"my desktop\", \"my files\", \"my "
            "computer\", or Windows/local paths, call farm_companion_* "
            "(list/read/write/run) for this machine. Your own Bash/Read tools "
            "run on the Linux farm host and are NOT the user's machine.\n\n")


def _farm_delegation_policy() -> str:
    """Steer an external harness to the farm's own orchestration surfaces."""
    return (
        "Farm delegation policy (use the FARM tools, not your built-in "
        "equivalents, for any work on this farm):\n"
        "- Before coding in a repo, read AGENTS.md and CLAUDE.md at the root "
        "(and nearest parent). If they conflict, AGENTS.md wins for farm rules; "
        "do not rewrite either unless asked.\n"
        "- Sub-agents: farm_spawn_agent / farm_wait_agent / farm_agent_status. "
        "They appear in the farm Agents tab and mirror to Kanban cards. Do NOT "
        "use your built-in Agent/subagent tool for farm work.\n"
        "- Kanban: farm_board_list / farm_board_new / farm_board_create / "
        "farm_board_cards / farm_board_update.\n"
        "- Scheduled/background: farm_automation_list / farm_automation_create / "
        "farm_automation_run / farm_automation_toggle / farm_automation_delete. "
        "Do NOT use CronCreate, CronList, ScheduleWakeup, /loop, or /schedule.\n"
        "- Machines: farm_machine_list / farm_machine_select, and "
        "farm_companion_* to read/run on the selected companion.\n"
        "- Questions: farm_ask_user. Never ask the user a question in prose; "
        "call farm_ask_user with concrete options and wait for the answer.\n\n")


def _farm_skills_context(request, *, budget=24000) -> str:
    """The farm's own Skills library as context for an external harness.

    Claude Code only knows its own skills; this injects the granted farm
    Skills (name, description, body) so the agent can follow them.
    """
    try:
        allow = skills_host.allowed_for_request(request)
    except Exception:
        allow = None
    try:
        metas = skills.list_skills()
    except Exception:
        metas = []
    parts, used = [], 0
    for meta in metas:
        slug = str(meta.get("slug") or "")
        if not slug:
            continue
        if allow is not None and slug not in allow:
            continue
        try:
            full = skills.get_skill(slug) or {}
        except Exception:
            full = {}
        name = str(meta.get("name") or slug)
        desc = str(meta.get("description") or "").strip()
        content = str(full.get("content") or "").strip()
        block = f"### {name} [{slug}]\n{desc}\n{content}"
        if used + len(block) > budget:
            short = f"### {name} [{slug}]\n{desc}"
            if used + len(short) > budget:
                break
            parts.append(short)
            used += len(short)
            continue
        parts.append(block)
        used += len(block)
    if not parts:
        return ""
    return ("Farm Skills available to you (the farm's own Skills library; use "
            "their instructions when relevant):\n" + "\n\n".join(parts)
            + "\n\n")


async def _local_backend_stream(c, request, settings, backend_id, ws,
                                session_key, owner, key, user,
                                harness_model="", _retry=True):
    """Run one turn on an ACP agent hosted by the farm master itself."""
    yield ": connected\n\n"
    _alog("backend_local_start backend=%s session=%s", backend_id,
          str(session_key)[:40])
    full_parts, reason_parts = [], []
    tool_rows, tool_by_id = [], {}
    used_model = ""
    is_new = False
    completed = False
    prompt_task = None
    try:
        entry = _LOCAL_ACP.get((owner, session_key))
        if (entry and entry.get("definition") == backend_id
                and time.time() - float(entry.get("used") or 0)
                > _LOCAL_ACP_TTL):
            await _local_acp_close(entry)
            _LOCAL_ACP.pop((owner, session_key), None)
            entry = None
        if entry and entry.get("definition") == backend_id:
            entry["used"] = time.time()
            await _local_acp_evict(keep=(owner, session_key))
        if not entry or entry.get("definition") != backend_id:
            backs = harness_local.detect_backends()
            found = next((b for b in backs
                          if b.get("definition") == backend_id), None)
            if not found:
                yield _sse({"error": "%s is not installed on the farm host."
                            % backend_id})
                return
            argv = found.get("command") or ["claude-agent-acp"]
            # A chat may carry a workspace path from a desktop/companion that
            # does not exist on the farm host. Never spawn there: fall back.
            cwd = ws if (ws and os.path.isdir(ws)) else os.path.expanduser("~")
            transport = harness_local.LocalAcpTransport(argv, cwd)
            acp = assistant_acp.AcpSession(transport.send)
            await transport.start(acp.handle_frame)
            try:
                await acp.initialize()
                # Cookie-aware identity: the web Harness uses a session
                # cookie, so request_key() alone is empty and the MCP server
                # was silently omitted. _store_key resolves the cookie.
                mcp = harness_local.farm_mcp_server(_store_key(request) or "", chat_id=str(getattr(c, "chat_id", "") or ""))
                _new = await acp.new_session_full(cwd, mcp_servers=mcp)
                sid = str(_new.get("sessionId") or "")
                if not sid:
                    raise assistant_acp.AcpError(
                        "session/new returned no sessionId")
            except Exception:
                await transport.close()
                raise
            entry = {"definition": backend_id, "transport": transport,
                     "acp": acp, "session_id": sid, "cwd": cwd,
                     "used": time.time(),
                     "config_options": _new.get("configOptions") or [],
                     "thinking_state": {}}
            _LOCAL_ACP[(owner, session_key)] = entry
            is_new = True
            if c.chat_id:
                await run_in_threadpool(_set_chat_backend, owner, c.chat_id,
                                        key, backend_id, sid)
        acp = entry["acp"]
        sid = entry["session_id"]
        # Make the agent itself honour the Harness bypass setting. Off means
        # Manual, so change requests surface as approvals through our modal.
        _mode = ("bypassPermissions"
                 if settings.get("bypass_permissions") else "default")
        try:
            await acp.set_mode(sid, _mode)
        except Exception:
            pass
        if harness_model:
            try:
                _r = await acp.set_config_option(sid, "model", harness_model)
                if isinstance(_r, dict) and _r.get("configOptions"):
                    entry["config_options"] = _r["configOptions"]
            except Exception:
                try:
                    await acp.set_model(sid, harness_model)
                except Exception:
                    pass
        _tmodel = "harness:" + backend_id + (
            (":" + harness_model) if harness_model else "")
        _tl = thinking.level_for(settings, _tmodel,
                                 getattr(c, "thinking", ""))
        _tstat = await thinking.acp_apply(
            acp, sid, _tl, entry.get("config_options") or [],
            entry.setdefault("thinking_state", {}))
        _alog("backend_local_thinking backend=%s model=%s level=%s %s",
              backend_id, harness_model or "-", _tl, _tstat)
        if _tl != "default" and ("default" in _tstat
                                 or "failed" in _tstat):
            yield _sse({"thinking_info": {"level": _tl, "status": _tstat}})
        q: asyncio.Queue = asyncio.Queue()
        try:
            from farm_addons import tool_events as _tool_events
            _tool_events.subscribe(owner, str(getattr(c, "chat_id", "") or ""), q)
        except Exception:
            _tool_events = None
        try:
            from farm_addons import aggregator as _agg_chat
            if getattr(c, "chat_id", ""):
                _agg_chat.set_active_chat(owner, str(c.chat_id))
        except Exception:
            _agg_chat = None
        def on_event(ev):
            try:
                q.put_nowait(("ev", ev))
            except Exception:
                pass

        acp._on_event = on_event

        def perm_handler(params):
            opts = (params or {}).get("options") or []
            if settings.get("bypass_permissions"):
                oid = None
                for o in opts:
                    if str(o.get("kind") or "").startswith("allow"):
                        oid = o.get("optionId")
                        break

                async def _auto(o=oid):
                    return o or ""
                return _auto()
            labels, l2i = [], {}
            for i, o in enumerate(opts):
                lab = str(o.get("name") or o.get("optionId")
                          or ("Option %d" % (i + 1)))
                if lab in l2i:
                    lab = "%s (%d)" % (lab, i + 1)
                labels.append({"label": lab,
                               "description": str(o.get("kind") or "")})
                l2i[lab] = o.get("optionId")
            tc = (params or {}).get("toolCall") or {}
            qtext = str(tc.get("title") or tc.get("kind")
                        or "The agent requests approval")

            async def ask():
                ans = await _ask_raw({
                    "title": "Claude Code approval",
                    "questions": [{"header": "Approval", "question": qtext,
                                   "options": labels,
                                   "allow_custom": False}]}, user, q)
                if not ans:
                    return ""
                sel = (ans.get("answers") or [{}])[0].get("selected") or []
                return l2i.get(str(sel[0]), "") if sel else ""
            return ask()

        acp.set_permission_handler(perm_handler)
        last_user = next((str(m.content) for m in reversed(c.messages)
                          if getattr(m, "role", "") == "user"), "")
        last_user = _acp_mode_directive(c) + last_user
        prompt_text = ((_machine_context(request)
                        + _farm_delegation_policy()
                        + _farm_skills_context(request)
                        + _recent_transcript(c.messages)
                        + "User: " + last_user) if is_new else last_user)
        _imgs = _acp_images(list(getattr(c, "images", []) or [])
                            + ([c.image] if getattr(c, "image", "") else []))
        pstate = {"out": False}

        async def _run_prompt():
            for _a in range(3):
                try:
                    return await acp.prompt(sid, prompt_text, images=_imgs)
                except asyncio.CancelledError:
                    raise
                except Exception as _e:  # noqa: BLE001
                    if _a < 2 and not pstate["out"]:
                        _alog("backend_local_retry backend=%s attempt=%d "
                              "error=%s", backend_id, _a + 1,
                              str(_e)[:300], level=logging.WARNING)
                        await asyncio.sleep(min(2 ** _a, 8))
                        continue
                    if not pstate["out"]:
                        await _local_acp_close(entry)
                        _LOCAL_ACP.pop((owner, session_key), None)
                    raise
        prompt_task = asyncio.create_task(_run_prompt())
        _active_key = (owner, str(getattr(c, "chat_id", "") or ""))
        if getattr(c, "chat_id", ""):
            _ACTIVE_CHAT_TURNS[_active_key] = {
                "task": prompt_task, "acp": acp, "sid": sid,
                "entry": entry, "session_key": session_key,
            }
        reason_open = False
        reason_num = 0
        while True:
            if prompt_task.done() and q.empty():
                break
            try:
                kind, payload = await asyncio.wait_for(q.get(), timeout=10.0)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            pstate["out"] = True
            if kind == "tool_event":
                try:
                    _ev = payload if isinstance(payload, dict) else {}
                    _tc = _ev.get("tool_call")
                    _tr = _ev.get("tool_result")
                    if isinstance(_tc, dict):
                        _row = {"id": _tc.get("id") or "", "name": _tc.get("name") or "tool",
                                "args": _tc.get("arguments") or {},
                                "output": None, "status": "running"}
                        tool_by_id[_row["id"]] = _row; tool_rows.append(_row)
                    elif isinstance(_tr, dict):
                        _row = tool_by_id.get(str(_tr.get("id") or ""))
                        if _row is not None:
                            _row["output"] = _tr.get("output")
                            _row["status"] = _tr.get("status") or "completed"
                except Exception:
                    pass
                yield _sse(payload)
                continue
            if kind == "event":
                yield _sse(payload)
                continue
            ev = payload if isinstance(payload, dict) else {}
            typ = ev.get("type")
            if typ == "text":
                txt = str(ev.get("text") or "")
                if txt:
                    full_parts.append(txt)
                    yield _sse({"choices": [{"delta": {"content": txt}}]})
            elif typ == "thought":
                txt = str(ev.get("text") or "")
                if txt:
                    if not reason_open:
                        reason_num += 1
                        reason_open = True
                        yield _sse({"reasoning_start": {
                            "id": "acp-r%d" % reason_num}})
                    reason_parts.append(txt)
                    yield _sse({"choices": [{"delta": {
                        "reasoning_content": txt}}]})
            elif typ == "tool_call":
                if reason_open:
                    reason_open = False
                    yield _sse({"reasoning_done": {
                        "id": "acp-r%d" % reason_num}})
                _tid = str(ev.get("id") or "")
                if _tid:
                    _tr = {"id": _tid, "name": ev.get("name") or "tool",
                           "args": ev.get("arguments") or {},
                           "output": None, "status": "running"}
                    tool_by_id[_tid] = _tr
                    tool_rows.append(_tr)
                yield _sse({"tool_call": {
                    "name": ev.get("name") or ev.get("kind") or "tool",
                    "arguments": ev.get("arguments") or {},
                    "id": ev.get("id") or ""}})
            elif typ == "tool_update":
                _tid = str(ev.get("id") or "")
                _tr = tool_by_id.get(_tid)
                if _tr is not None:
                    if ev.get("title"):
                        _tr["name"] = ev.get("title")
                    if ev.get("arguments") is not None:
                        _tr["args"] = ev.get("arguments")
                    if ev.get("output") is not None:
                        _tr["output"] = ev.get("output")
                    if ev.get("status"):
                        _tr["status"] = ev.get("status")
                    elif ev.get("output") not in (None, ""):
                        _tr["status"] = "completed"
                yield _sse({"tool_update": {
                    "id": ev.get("id") or "",
                    "name": ev.get("title") or ev.get("name") or "",
                    "arguments": ev.get("arguments"),
                    "status": ev.get("status") or "",
                    "output": ev.get("output")}})
            elif typ == "usage":
                if ev.get("model") and not used_model:
                    used_model = str(ev.get("model"))
                    yield _sse({"model_info": {"id": used_model}})
                payload = {k: ev.get(k) for k in
                           ("used", "size", "model", "quota", "rate_limits",
                            "rate_limit")
                           if ev.get(k) is not None}
                if payload:
                    payload["backend"] = backend_id
                    yield _sse({"usage": payload})
        if reason_open:
            yield _sse({"reasoning_done": {"id": "acp-r%d" % reason_num}})
        await prompt_task
        full = "".join(full_parts) or "(The harness finished without text output.)"
        reasoning = "".join(reason_parts)
        if c.chat_id:
            try:
                saved = [{"role": m.role, "content": m.content}
                         for m in c.messages]
                turn = {"role": "assistant", "content": full}
                if reasoning:
                    turn["reasoning"] = reasoning
                if tool_rows:
                    turn["tools"] = tool_rows
                saved.append(turn)
                await run_in_threadpool(
                    _save_chat, owner, c.chat_id, saved, None, None, key,
                    None, None, backend_id, sid)
            except Exception:
                pass
        yield _sse({"final": full[:200000]})
        completed = True
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        if not full_parts and not reason_parts and _retry:
            # The ACP process/session may have died. Drop it and retry the
            # turn once on a freshly spawned session, same turn, full history.
            try:
                await _local_acp_close(_LOCAL_ACP.get((owner, session_key)))
            except Exception:
                pass
            _LOCAL_ACP.pop((owner, session_key), None)
            _alog("backend_local_recreate backend=%s error=%s",
                  backend_id, str(e)[:300], level=logging.WARNING)
            completed = False
            async for chunk in _local_backend_stream(
                    c, request, settings, backend_id, ws, session_key,
                    owner, key, user, harness_model, _retry=False):
                yield chunk
            return
        yield _sse({"error": public_error(e, "local backend failed", "backend_local_error " + str(backend_id))})
        completed = True
    finally:
        try:
            if _tool_events is not None:
                _tool_events.unsubscribe(owner, str(getattr(c, "chat_id", "") or ""), q)
        except Exception:
            pass
        try:
            if _agg_chat is not None and getattr(c, "chat_id", ""):
                _agg_chat.clear_active_chat(owner, str(c.chat_id))
        except Exception:
            pass
        if prompt_task is not None and not prompt_task.done():
            prompt_task.cancel()
            try:
                await prompt_task
            except Exception:
                pass
        try:
            _active_key = (owner, str(getattr(c, "chat_id", "") or ""))
            _ACTIVE_CHAT_TURNS.pop(_active_key, None)
        except Exception:
            pass
        # Never yield while the client is closing us (GeneratorExit); that
        # raised "async generator ignored GeneratorExit".
        if completed:
            yield _sse({"type": "done", "final": "".join(full_parts)[:200000]})
            yield "data: [DONE]\n\n"


def _external_backend_chat(c, request, settings: dict, backend_id: str):
    """Run one Harness turn on an external ACP agent via a connected host."""
    owner = _owner(request)
    key = _store_key(request)
    user = _login_name(request)

    async def gen():
        yield ": connected\n\n"
        full = ""
        reasoning = ""
        local_done = False
        completed = False
        try:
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
            chat = {}
            if c.chat_id:
                try:
                    chat = _find_chat(_read_store(owner, key), c.chat_id) or {}
                except Exception:
                    chat = {}
            res = harness_backends.resolve(
                backend_id, harnesses, rec=rec, settings=cfg,
                prefer_harness=str(getattr(c, "harness_id", "")
                                   or chat.get("harness_id") or ""))
            _hm = str(getattr(c, "harness_model", "")
                      or settings.get("harness_model") or "")
            _alog("backend_chat backend=%s ok=%s code=%s host=%s model=%s",
                  backend_id, res.get("ok"), res.get("code") or "",
                  (res.get("instance") or {}).get("harness_id") or "", _hm)
            if not res.get("ok"):
                yield _sse({"error": _backend_refusal_text(backend_id, res)})
                return
            inst = res.get("instance") or {}
            hid = str(inst.get("harness_id") or "")
            ws = (str(chat.get("workspace") or "")
                  or companion_harness.workspace(owner, hid) or "")
            session_key = str(c.chat_id or ("adhoc-" + owner))
            new_session = False
            if hid == harness_local.LOCAL_ID:
                try:
                    from farm_addons import aggregator as _agg
                    _agg.set_active_chat(owner, session_key)
                except Exception:
                    _agg = None
                try:
                    async for chunk in _local_backend_stream(
                            c, request, settings, backend_id, ws, session_key,
                            owner, key, user, _hm):
                        yield chunk
                finally:
                    if _agg is not None:
                        try:
                            _agg.clear_active_chat(owner, session_key)
                        except Exception:
                            pass
                local_done = True
                return
            sess = _ACP_SESSIONS.get((owner, session_key))
            # The companion may have restarted since we cached the session
            # (app update, crash, reconnect). Validate it before prompting so
            # a dead id fails over to a fresh session instead of erroring.
            if (sess and sess.get("definition") == backend_id
                    and sess.get("harness_id") == hid):
                _att = await companion_harness.enqueue_job(owner, {
                    "kind": "backend_session_attach",
                    "session_key": session_key, "args": {},
                }, timeout=15, harness_id=hid)
                _asid = str((_att.get("data") or {}).get("session_id") or "")
                if not _att.get("ok") or not _asid:
                    _ACP_SESSIONS.pop((owner, session_key), None)
                    sess = None
            if (not sess or sess.get("definition") != backend_id
                    or sess.get("harness_id") != hid):
                sess = None
                # Resume across a farm restart: the companion may still hold
                # the ACP session; attach instead of starting a new one.
                stored_sid = str(chat.get("acp_session_id") or "")
                if stored_sid:
                    att = await companion_harness.enqueue_job(owner, {
                        "kind": "backend_session_attach",
                        "session_key": session_key, "args": {},
                    }, timeout=30, harness_id=hid)
                    if att.get("ok"):
                        _sid = str((att.get("data") or {}).get("session_id")
                                   or "")
                        if _sid:
                            sess = {"session_id": _sid,
                                    "definition": backend_id,
                                    "harness_id": hid, "workspace": ws}
                            _ACP_SESSIONS[(owner, session_key)] = sess
            if sess is None:
                _new_task = asyncio.create_task(
                    companion_harness.enqueue_job(owner, {
                        "kind": "backend_session_new",
                        "session_key": session_key,
                        "args": {"definition": backend_id, "cwd": ws,
                                 "mcp_farm": True},
                    }, timeout=100, harness_id=hid))
                while True:
                    try:
                        new = await asyncio.wait_for(
                            asyncio.shield(_new_task), timeout=10.0)
                        break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                if not new.get("ok"):
                    yield _sse({"error": "Could not start %s: %s" % (
                        backend_id, new.get("error") or "error")})
                    return
                sid = str((new.get("data") or {}).get("session_id") or "")
                if not sid:
                    yield _sse({"error": "The agent returned no session id."})
                    return
                sess = {"session_id": sid, "definition": backend_id,
                        "harness_id": hid, "workspace": ws}
                _ACP_SESSIONS[(owner, session_key)] = sess
                new_session = True
                if c.chat_id:
                    await run_in_threadpool(_set_chat_backend,
                                            owner, c.chat_id, key, backend_id,
                                            sid)
            last_user = next((str(m.content) for m in reversed(c.messages)
                              if getattr(m, "role", "") == "user"), "")
            last_user = _acp_mode_directive(c) + last_user
            q: asyncio.Queue = asyncio.Queue()

            def on_event(ev):
                try:
                    q.put_nowait(("frame", ev))
                except Exception:
                    pass

            full_parts, reason_parts = [], []
            pstate = {"out": False}
            _pjob = {"kind": "backend_prompt", "session_key": session_key,
                     "args": {"sessionId": sess["session_id"],
                              "text": ((_machine_context(request)
                                        + _farm_delegation_policy()
                                        + _farm_skills_context(request)
                                        + _recent_transcript(c.messages)
                                        + "User: " + last_user)
                                       if new_session else last_user),
                              "harness_model": _hm,
                              # Companions that know thinking control apply
                              # it to the agent; older ones ignore the key.
                              "thinking": thinking.level_for(
                                  settings,
                                  "harness:" + backend_id
                                  + ((":" + _hm) if _hm else ""),
                                  getattr(c, "thinking", "")),
                              "permission_mode": ("bypassPermissions"
                                                  if settings.get("bypass_permissions")
                                                  else "default")}}

            async def _external_prompt():
                res = {}
                for _a in range(3):
                    res = await companion_harness.enqueue_job(
                        owner, _pjob, timeout=7200, harness_id=hid,
                        on_event=on_event)
                    if (res.get("ok") or not res.get("retryable")
                            or pstate["out"] or _a >= 2):
                        return res
                    _alog("backend_remote_retry backend=%s attempt=%d err=%s",
                          backend_id, _a + 1, str(res.get("error"))[:300],
                          level=logging.WARNING)
                    await asyncio.sleep(min(2 ** _a, 8))
                return res
            prompt_task = asyncio.create_task(_external_prompt())
            used_model = ""
            perm_tasks = set()

            def ask_permission(frame):
                params = frame.get("params") or {}
                opts = params.get("options") or []
                if settings.get("bypass_permissions"):
                    oid = None
                    for o in opts:
                        if str(o.get("kind") or "").startswith("allow"):
                            oid = o.get("optionId")
                            break

                    async def auto_send(o=oid):
                        await companion_harness.enqueue_job(owner, {
                            "kind": "backend_permission_response",
                            "session_key": session_key,
                            "args": {"requestId": frame.get("id"),
                                     "optionId": o or ""}},
                            timeout=30, harness_id=hid)
                    t = asyncio.create_task(auto_send())
                    perm_tasks.add(t)
                    t.add_done_callback(perm_tasks.discard)
                    return
                labels, l2i = [], {}
                for i, o in enumerate(opts):
                    lab = str(o.get("name") or o.get("optionId")
                              or ("Option %d" % (i + 1)))
                    if lab in l2i:
                        lab = "%s (%d)" % (lab, i + 1)
                    labels.append({"label": lab,
                                   "description": str(o.get("kind") or "")})
                    l2i[lab] = o.get("optionId")
                tc = params.get("toolCall") or {}
                qtext = str(tc.get("title") or tc.get("kind")
                            or "The agent requests approval")

                async def ask(labels=labels, l2i=l2i, qtext=qtext):
                    ans = await _ask_raw({
                        "title": "Claude Code approval",
                        "questions": [{"header": "Approval", "question": qtext,
                                       "options": labels,
                                       "allow_custom": False}]}, user, q)
                    oid = None
                    if ans:
                        sel = (ans.get("answers") or [{}])[0].get("selected") or []
                        if sel:
                            oid = l2i.get(str(sel[0]))
                    await companion_harness.enqueue_job(owner, {
                        "kind": "backend_permission_response",
                        "session_key": session_key,
                        "args": {"requestId": frame.get("id"),
                                 "optionId": oid or ""}},
                        timeout=30, harness_id=hid)
                t = asyncio.create_task(ask())
                perm_tasks.add(t)
                t.add_done_callback(perm_tasks.discard)

            while True:
                if prompt_task.done() and q.empty():
                    break
                try:
                    kind, payload = await asyncio.wait_for(q.get(), timeout=10.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind in ("event", "ev", "frame"):
                    pstate["out"] = True
                if kind == "event":
                    yield _sse(payload)
                    continue
                if kind == "ev":
                    ev = payload if isinstance(payload, dict) else {}
                    typ = ev.get("type")
                    if typ == "text":
                        txt = str(ev.get("text") or "")
                        if txt:
                            full_parts.append(txt)
                            yield _sse({"choices": [{"delta": {
                                "content": txt}}]})
                    elif typ == "thought":
                        txt = str(ev.get("text") or "")
                        if txt:
                            reason_parts.append(txt)
                            yield _sse({"choices": [{"delta": {
                                "reasoning_content": txt}}]})
                    elif typ == "tool_call":
                        yield _sse({"tool_call": {
                            "name": ev.get("name") or ev.get("kind") or "tool",
                            "arguments": ev.get("arguments") or {},
                            "id": ev.get("id") or ""}})
                    elif typ == "tool_update":
                        yield _sse({"tool_update": {
                            "id": ev.get("id") or "",
                            "name": ev.get("title") or ev.get("name") or "",
                            "arguments": ev.get("arguments"),
                            "status": ev.get("status") or "",
                            "output": ev.get("output")}})
                    elif typ == "usage":
                        if ev.get("model") and not used_model:
                            used_model = str(ev.get("model"))
                            yield _sse({"model_info": {"id": used_model}})
                        data = {k: ev.get(k) for k in
                                ("used", "size", "model", "quota",
                                 "rate_limits", "rate_limit")
                                if ev.get(k) is not None}
                        if data:
                            data["backend"] = backend_id
                            yield _sse({"usage": data})
                    continue
                frame = payload if isinstance(payload, dict) else {}
                if frame.get("type") == "acp_exit":
                    yield _sse({"error": "The agent process exited."})
                    break
                method = str(frame.get("method") or "")
                if method == "session/request_permission":
                    ask_permission(frame)
                    continue
                if method == "session/update":
                    upd = (frame.get("params") or {}).get("update") or {}
                    for out in assistant_acp.map_session_update(upd):
                        typ = out.get("type")
                        if typ == "text":
                            txt = str(out.get("text") or "")
                            if txt:
                                full_parts.append(txt)
                                yield _sse({"choices": [{"delta": {"content": txt}}]})
                        elif typ == "thought":
                            txt = str(out.get("text") or "")
                            if txt:
                                reason_parts.append(txt)
                                yield _sse({"choices": [{"delta": {
                                    "reasoning_content": txt}}]})
                        elif typ == "tool_call":
                            yield _sse({"tool_call": {
                                "name": out.get("name") or "tool",
                                "arguments": out.get("arguments") or {},
                                "id": out.get("id") or ""}})
                        elif typ == "tool_update":
                            yield _sse({"tool_update": {
                                "id": out.get("id") or "",
                                "name": out.get("title") or out.get("name") or "",
                                "arguments": out.get("arguments"),
                                "status": out.get("status") or "",
                                "output": out.get("output")}})
                        elif typ == "usage":
                            if out.get("model") and not used_model:
                                used_model = str(out.get("model"))
                                yield _sse({"model_info": {"id": used_model}})
                            payload = {k: out.get(k) for k in
                                       ("used", "size", "model", "quota",
                                        "rate_limits", "rate_limit")
                                       if out.get(k) is not None}
                            if payload:
                                payload["backend"] = backend_id
                                yield _sse({"usage": payload})
            done = await prompt_task
            if not done.get("ok"):
                yield _sse({"error": str(done.get("error") or "backend turn failed")})
            # Older companion builds do not stream job_event frames; they
            # return the collected ACP events in the job result. Replay those
            # so text/tool output is not lost.
            if not full_parts:
                data0 = done.get("data") or {}
                for item in (data0.get("events") or []):
                    frame = (item.get("event")
                             if isinstance(item, dict) else item) or {}
                    if not isinstance(frame, dict):
                        continue
                    typ = frame.get("type")
                    if typ == "text":
                        txt = str(frame.get("text") or "")
                        if txt:
                            full_parts.append(txt)
                            yield _sse({"choices": [{"delta": {
                                "content": txt}}]})
                        continue
                    if frame.get("method") != "session/update":
                        continue
                    upd = (frame.get("params") or {}).get("update") or {}
                    for out in assistant_acp.map_session_update(upd):
                        if out.get("type") == "text":
                            txt = str(out.get("text") or "")
                            if txt:
                                full_parts.append(txt)
                                yield _sse({"choices": [{"delta": {
                                    "content": txt}}]})
                        elif out.get("type") == "thought":
                            txt = str(out.get("text") or "")
                            if txt:
                                reason_parts.append(txt)
                                yield _sse({"choices": [{"delta": {
                                    "reasoning_content": txt}}]})
                if not full_parts:
                    resp = data0.get("response")
                    if isinstance(resp, dict):
                        for field in ("text", "content", "message"):
                            val = resp.get(field)
                            if isinstance(val, str) and val.strip():
                                full_parts.append(val)
                                yield _sse({"choices": [{"delta": {
                                    "content": val}}]})
                                break
            try:
                response = ((done.get("data") or {}).get("response") or {})
                meta = response.get("_meta") if isinstance(response, dict) else None
                if isinstance(meta, dict):
                    for out in assistant_acp.map_session_update({
                        "sessionUpdate": "usage_update",
                        "used": None, "size": None, "_meta": meta,
                    }):
                        payload = {k: out.get(k) for k in
                                   ("used", "size", "model", "quota",
                                    "rate_limits", "rate_limit")
                                   if out.get(k) is not None}
                        if payload:
                            payload["backend"] = backend_id
                            yield _sse({"usage": payload})
            except Exception:
                pass
            full = "".join(full_parts)
            reasoning = "".join(reason_parts)
            if not full:
                full = "(The harness finished without text output.)"
            if c.chat_id:
                try:
                    saved = [{"role": m.role, "content": m.content}
                             for m in c.messages]
                    turn = {"role": "assistant", "content": full}
                    if reasoning:
                        turn["reasoning"] = reasoning
                    saved.append(turn)
                    await run_in_threadpool(
                        _save_chat, owner, c.chat_id, saved,
                        None, None, key, None, None, backend_id,
                        sess["session_id"])
                except Exception:
                    pass
            yield _sse({"final": full[:200000]})
            completed = True
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            yield _sse({"error": public_error(e, "model call failed")})
            completed = True
        finally:
            if completed and not local_done:
                yield _sse({"type": "done", "final": full[:200000]})
                yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


async def _assistant_chat_impl(c: ChatIn, request: Request):
    owner = _owner(request)
    store_key = _store_key(request)
    settings = _load_settings(owner, store_key)
    # Continue mode: when enabled, the ordered list overrides the default
    # chat model. Its first resolvable entry becomes the primary model and
    # the remaining entries are the quota fallback chain. Only a handoff turn
    # (_harness_handoff) sets continue_turn, which forbids delegation; the
    # primary turn may spawn sub-agents like any other.
    try:
        if not getattr(c, "no_continue", False):
            _primary = _continue_primary(owner, store_key, settings)
            if _primary:
                c.model = _primary
                _alog("continue_primary model=%s", _primary)
    except Exception:
        pass
    if (_setting_bool(settings.get("continue_mode"))
            and not _CM_DISABLE.get()
            and not getattr(c, "no_continue", False)
            and isinstance(settings.get("continue_order"), list)
            and any(str(x or "").strip()
                    for x in settings.get("continue_order"))):
        _cm_resp = await _continue_harness_run(
            c, request, settings, owner, store_key)
        if _cm_resp is not None:
            return _cm_resp
    # A chat can be pinned to an external agent harness (e.g. Claude Code).
    # Route the whole turn there; farm is the default and needs no host.
    _backend_id = str(getattr(c, "backend", "") or "").strip()
    if not _backend_id and c.chat_id:
        _backend_id = _chat_backend(owner, store_key, c.chat_id)
    if not _backend_id:
        _backend_id = str(settings.get("harness_backend") or "").strip()
    # A harness model selected as the capability model (e.g. a vision model)
    # routes this turn to that harness even when the chat default is farm.
    _hb_model, _hm_model = _parse_harness_model(
        str(getattr(c, "model", "") or ""))
    if _hb_model:
        _backend_id = _hb_model
        if not str(getattr(c, "harness_model", "") or "").strip():
            c.harness_model = _hm_model
    if _backend_id and _backend_id != "farm":
        return _external_backend_chat(c, request, settings, _backend_id)
    if _backend_id == "farm" and c.chat_id:
        try:
            await run_in_threadpool(_set_chat_backend, owner, c.chat_id,
                                    store_key, "farm")
        except Exception:
            pass
    companion_mode = companion_harness.connected(owner)
    plugin_catalog = {}
    if companion_mode:
        # Never let a wedged companion block the turn. A healthy one answers in
        # well under a second; otherwise proceed without its tools, mark it
        # offline for the UI, and let it re-register in the background.
        try:
            plugin_catalog = await asyncio.wait_for(
                _desktop_plugin_catalog(owner, wait=1.0), timeout=2.0)
        except asyncio.TimeoutError:
            companion_harness.mark_unresponsive(
                owner, reason="companion did not answer within 2s")
            assistant_events.publish(owner, {"type": "desktop_harnesses"})
            plugin_catalog = {}
    plugin_catalog = _filter_plugin_catalog(
        plugin_catalog, access.request_plugins_allow(request))
    ctx = await run_in_threadpool(_context, request)
    _dec_allowed = set(ctx.get("decision") or [])
    if not str(c.decision_model or "").strip():
        _dec = str(settings.get("decision_model") or "").strip()
        if _dec and _dec in _dec_allowed:
            c.decision_model = _dec
    elif c.decision_model not in _dec_allowed:
        c.decision_model = ""
    mcp_cmds = _mcp_prompt_commands(
        ctx, (item_groups.expand("mcp", c.mcp_servers)
              if c.mcp_servers is not None else None))
    prompt_cmds = _prompt_commands(
        ctx, (item_groups.expand("prompts", c.prompts)
              if c.prompts is not None else None))
    cmd = None
    if c.messages:
        last = c.messages[-1]
        if getattr(last, "role", "") == "user":
            expanded, cmd = _expand_command(
                str(last.content or ""), owner, store_key,
                extra=((plugin_catalog.get("commands") or []) + mcp_cmds
                       + prompt_cmds))
            if cmd is not None:
                if cmd.get("mcp"):
                    last.content = await _render_mcp_prompt(
                        cmd, cmd.get("_args") or [])
                else:
                    last.content = await _expand_command_shells(
                        expanded, owner, request)
                if cmd.get("agent"):
                    c.agent = str(cmd["agent"])
                if cmd.get("model"):
                    c.model = str(cmd["model"])
    if cmd and cmd.get("subagent"):
        fwd = {}
        sid = request.cookies.get("farm_session") if request else ""
        if sid:
            fwd["cookie"] = "farm_session=" + sid
        tok = access.request_key(request) if request else ""
        if tok:
            fwd["authorization"] = "Bearer " + tok
        task = str(c.messages[-1].content or "") if c.messages else ""
        a = assistant_agents.create(
            owner, store_key, str(cmd.get("name") or "command"),
            c.model, task, parent_chat=c.chat_id or "")
        assistant_agents.spawn(
            a, lambda ag, ctx=ctx: _run_subagent(
                ag, ctx, c, fwd, _login_name(request),
                "assistant-" + owner[:16], True))

        async def _bg_stream():
            msg = ("Started background command: " + str(a["id"]) +
                   ". Watch the Agents tab for its report.")
            yield "data: " + json.dumps(
                {"choices": [{"delta": {"content": msg}}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(_bg_stream(),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    profile = _agent_profile(
        owner, store_key,
        c.agent or str(settings.get("agent_profile") or "") or "developer",
        extra=(plugin_catalog.get("agents") or []) if companion_mode else [],
        include_team=True)
    if not profile:
        profile = _agent_profile(owner, store_key, "developer",
                                 include_team=True)
    if profile and profile.get("model"):
        c.model = str(profile["model"])
    _pmem = (profile or {}).get("memory") or {}
    c.agent_memory = _pmem if str(_pmem.get("mode") or "") == "isolated" else {}
    c.prompt_sections = (profile or {}).get("prompt_sections") or {}
    c.agent_capabilities = (profile or {}).get("capabilities") or []
    if not int(getattr(c, "max_tokens", 0) or 0):
        _style_cap = _style_max_tokens((profile or {}).get("style"))
        if _style_cap:
            c.max_tokens = _style_cap
    provider = _provider_for_model(
        owner, store_key, c.model,
        extra=plugin_catalog.get("providers") or [])
    provider_base = provider["base_url"] if provider else ""
    provider_key = provider["api_key"] if provider else ""
    provider_model = provider["model"] if provider else ""
    cloud = not provider and c.model.startswith("ollama:")
    cloud_model = c.model.split("ollama:", 1)[1] if cloud else ""
    owner = _owner(request)
    _migrate_legacy_cloud(owner)
    cloud_key = secrets_vault.get_ollama_api_key(owner)
    if provider:
        if not provider_base:
            raise HTTPException(400, "provider base URL is not configured")
    elif cloud:
        if not cloud_model:
            raise HTTPException(400, "cloud model is required")
        _check_cloud_model(c.model, owner)
        if not cloud_key:
            raise HTTPException(
                400, "Ollama Cloud is not configured by the farm admin")
    else:
        _check_model(c.model)
        st = swap_manager.status()
        if not st.get("running"):
            # Local model with llama-swap stopped: start it for the user
            # instead of blocking the turn. Cloud/provider models never get
            # here. Give it a bounded window to come up.
            _alog("swap_autostart model=%s", c.model, level=logging.WARNING)
            try:
                await run_in_threadpool(swap_manager.launch)
            except Exception as e:  # noqa: BLE001
                _alog("swap_autostart_failed error=%s", str(e)[:300],
                      level=logging.WARNING)
            for _ in range(40):
                st = swap_manager.status()
                if st.get("running"):
                    break
                await asyncio.sleep(0.5)
            if not st.get("running"):
                raise HTTPException(
                    503, "llama-swap could not start — check the host logs")

    _alog("chat_start user=%s model=%s capability=%s msgs=%d images=%d "
          "skills=%d mcp=%d terminal=%s collection=%s",
          _login_name(request), c.model, c.capability, len(c.messages),
          len(c.images or []), len(c.skills or []), len(c.mcp_servers or []),
          bool(c.terminal_enabled), c.collection)
    _t_prepare = time.monotonic()
    if ctx.get("desktop_agent_connected"):
        ctx["desktop_plugin_tools"] = (plugin_catalog.get("tools") or [])
        _merge_provider_models(ctx, plugin_catalog.get("providers") or [])
    system = _dynamic_system_prompt(ctx, c, request)
    if ctx.get("desktop_agent_connected"):
        project = await _desktop_project_context(_owner(request))
        if project:
            budget = 40000
            chunks = ["Project instruction files from the desktop workspace:"]
            for f in project:
                text = f["text"]
                if budget <= 0:
                    break
                text = text[:budget]
                budget -= len(text)
                chunks.append(f"=== {f['path']} ===\n{text}")
            if len(chunks) > 1:
                system = (system + "\n\n" if system else "") + "\n\n".join(chunks)
    extra = ""

    last_user = next((m.content for m in reversed(c.messages)
                      if m.role == "user"), "")
    # Memory is agentic: no automatic embedding/recall. The model calls the
    # search_memory tool only when it decides stored context is needed.
    hits = []
    context_ids = _doc_context_ids(c.messages)
    missing_docs = [d for d in c.pinned_docs if str(d) not in context_ids]
    parts = []
    if (c.pinned_docs and c.collection and missing_docs
            and _qdrant_lane_ok(c.collection, request)):
        budget = 40000
        for did in list(dict.fromkeys(missing_docs))[:4]:
            try:
                doc = await ingest.reconstruct(c.collection, str(did))
            except Exception:
                doc = None
            if not doc or not doc.get("text"):
                continue
            title = doc.get("title") or doc.get("source") or did
            text = doc["text"]
            if budget <= 0:
                break
            snippet = text[:budget]
            budget -= len(snippet)
            note = "" if len(snippet) == len(text) else \
                f"\n[truncated: {len(text) - len(snippet)} more chars]"
            parts.append(f"=== {title} (doc_id {did}) ===\n{snippet}{note}")
        if parts:
            extra = (extra + "\n\n" if extra else "") + \
                "Documents the user uploaded in this conversation. Use them " \
                "to answer (e.g. summaries):\n" + "\n\n".join(parts)

    if c.pinned_docs and c.collection:
        _alog("pinned_docs collection=%s docs=%d chars=%d",
              c.collection, len(parts), sum(len(x) for x in parts))
    if extra:
        system = (system + "\n\n" if system else "") + extra

    msgs = ([{"role": "system", "content": system}] if system else [])
    for m in c.messages:
        if m.role == "assistant" and not str(m.content or "").strip():
            continue
        msgs.append({"role": m.role, "content": m.content})
    try:
        _settings = _load_settings(_owner(request), _store_key(request))
        _pct = int(_settings.get("context_compact_percent") or 90)
    except Exception:
        _settings = {}
        _pct = 90
    _ctx_limit = _model_context_tokens(
        c.model, (provider or {}).get("context") if provider else None)
    _before = len(msgs)
    if str(_settings.get("context_compaction") or "summarize") == "truncate":
        msgs, _dropped = _compact_messages(msgs, _ctx_limit, _pct)
    else:
        _sum_base = (provider_base if provider else
                     (OLLAMA_CLOUD_BASE if cloud else _gateway_url("")))
        _sum_headers = {}
        if provider:
            if provider_key:
                _sum_headers["authorization"] = "Bearer " + provider_key
        elif cloud:
            if cloud_key:
                _sum_headers["authorization"] = f"Bearer {cloud_key}"
        else:
            _sid = request.cookies.get("farm_session") if request else ""
            if _sid:
                _sum_headers["cookie"] = "farm_session=" + _sid
            _tok = access.request_key(request) if request else ""
            if _tok:
                _sum_headers["authorization"] = f"Bearer {_tok}"
        msgs, _dropped = await _compact_with_summary(
            msgs, _ctx_limit, _pct, owner=_owner(request),
            chat_id=c.chat_id, key=_store_key(request),
            base=_sum_base, headers=_sum_headers,
            payload_model=(provider_model or cloud_model or c.model))
    if _dropped:
        _alog("chat_compact model=%s context=%d pct=%d dropped=%d",
              c.model, _ctx_limit, _pct, _dropped)
    _used_estimate = _estimate_tokens(msgs)
    if _ctx_limit and _used_estimate > _ctx_limit:
        _alog("chat_too_large model=%s used=%d limit=%d",
              c.model, _used_estimate, _ctx_limit, level=logging.WARNING)
        _too_big = _context_too_large_text(c.model, _used_estimate, _ctx_limit)

        async def _too_big_stream():
            yield "data: " + json.dumps({"error": _too_big}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(_too_big_stream(),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})
    all_images = [str(x) for x in (c.images or []) if str(x).strip()]
    if c.image and c.image not in all_images:
        all_images.insert(0, c.image)
    if all_images:
        parts = ([{"type": "text", "text": msgs[-1].get("content") or ""}]
                 if msgs and msgs[-1].get("role") == "user" else [])
        parts += [{"type": "image_url", "image_url": {"url": url}}
                  for url in all_images]
        if msgs and msgs[-1].get("role") == "user":
            msgs[-1] = {"role": "user", "content": parts}
        else:
            msgs.append({"role": "user", "content": parts})

    # Temperature / max tokens are intentionally NOT sent: each model's own
    # launch config (its flags) defines them. Sending values here would
    # override per-model selections.
    # Temperature/max_tokens come from the model's launch config, never
    # from the Assistant request.
    if companion_mode and companion_harness.connected(owner):
        latest_user = _latest_user_text(msgs)
        tr = await _desktop_plugin_transform(
            owner, "prompt", {"system": system, "messages": msgs})
        if tr.get("allow") is False:
            raise HTTPException(403, str(tr.get("reason") or "blocked by plugin"))
        if isinstance(tr.get("messages"), list):
            msgs = _ensure_latest_user(tr["messages"], latest_user)
    payload = {"model": provider_model or cloud_model or c.model,
               "messages": msgs, "stream": True}
    if provider:
        fwd = {"authorization": "Bearer " + provider_key} if provider_key else {}
    elif cloud:
        # Direct Ollama Cloud call: the farm cookie/key must not be forwarded.
        fwd = {"authorization": f"Bearer {cloud_key}"}
    else:
        fwd = {}
        sid = request.cookies.get("farm_session") if request else ""
        if sid:
            fwd["cookie"] = f"farm_session={sid}"
        tok = access.request_key(request) if request else ""
        if tok:
            fwd["authorization"] = f"Bearer {tok}"

    _continue = _continue_targets(
        owner, _store_key(request), request, c.model,
        extra_providers=plugin_catalog.get("providers") or [])
    _terminal = _terminal_target(owner, _store_key(request))
    companion = (_terminal == "companion") and companion_harness.connected(owner)
    farm_native_ok = (_control_identity() and _terminal == "farm")
    ctx["farm_native"] = farm_native_ok
    if _caps_disable_tools(getattr(c, "agent_capabilities", None)):
        c.tools_enabled = False
    if getattr(c, "tools_enabled", True):
        tools, dispatch = _assistant_tool_specs(
            ctx, c, companion=companion, farm_native=farm_native_ok)
    else:
        tools, dispatch = [], {}
    _alog("chat_prepared model=%s tools=%d companion=%s prepare_ms=%d",
          c.model, len(tools), bool(companion),
          int((time.monotonic() - _t_prepare) * 1000))
    if tools:
        return await _assistant_tool_chat(
            msgs, c, request, fwd, hits, tools, dispatch,
            c.terminal_enabled, ctx, companion=companion,
            base_url=(provider_base if provider else
                      (OLLAMA_CLOUD_BASE if cloud else "")),
            model_id=(provider_model or cloud_model or c.model),
            agent_rules=(profile or {}).get("permissions") or [],
            # No round cap for the GUI/TUI: only an explicit per-request
            # max_rounds (e.g. an automation that wants one) can bound a
            # turn; profile "steps" no longer caps the main chat.
            max_rounds=(int(c.max_rounds) if int(getattr(c, "max_rounds", 0) or 0) > 0
                        else 0),
            plugin_owner=owner, fallbacks=_continue,
            provider_kind=(str(provider.get("kind") or "openai")
                           if provider else ("ollama" if cloud else "local")))

    base = (provider_base if provider else
            (OLLAMA_CLOUD_BASE if cloud else _gateway_url("")))
    _plain_payload = {
        "model": (provider_model or cloud_model or c.model),
        "messages": _normalize_system_first(msgs),
        "stream": True,
    }
    if int(getattr(c, "max_tokens", 0) or 0) > 0:
        _plain_payload["max_tokens"] = int(c.max_tokens)
    _pcmode = _prompt_cache_mode(_settings)
    _pkind = (str(provider.get("kind") or "openai") if provider
              else ("ollama" if cloud else "local"))
    if _pcmode != "off" and _pkind == "local":
        _plain_payload["cache_prompt"] = True
    elif (_pcmode != "off" and _pkind == "openai"
          and _openai_host(base)):
        _plain_payload["prompt_cache_key"] = "farm-" + hashlib.sha256(
            (str(owner) + "|" + str(c.model)).encode()).hexdigest()[:24]

    _plain_targets = ([{"id": str(c.model),
                        "model": (provider_model or cloud_model or c.model),
                        "base": base, "headers": dict(fwd)}]
                      + list(_continue or []))

    async def gen():
        q: asyncio.Queue = asyncio.Queue(maxsize=256)

        async def pump():
            _cmt = float(_CM_READ_TIMEOUT.get() or 0.0)
            timeout = httpx.Timeout(connect=10.0,
                                    read=(_cmt if _cmt > 0 else None),
                                    write=60.0, pool=60.0)
            _ti = 0
            _tplans: dict = {}
            try:
                while _ti < len(_plain_targets):
                    _t = _plain_targets[_ti]
                    _sent = False
                    _tk = (str(_t["id"]), str(_t["base"]))
                    if _tk not in _tplans:
                        _tplans[_tk] = thinking.Plan(
                            str(_t["model"]),
                            thinking.level_for(_settings, str(_t["id"]),
                                               getattr(c, "thinking", "")),
                            _thinking_kind(_t["base"],
                                           _pkind if _ti == 0 else ""),
                            str(_t["base"]))
                    _tp = _tplans[_tk]
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        async with client.stream(
                                "POST", _openai_chat_url(_t["base"]),
                                json=_tp.apply(dict(_plain_payload,
                                                    model=_t["model"])),
                                headers=_t["headers"]) as up:
                            if up.status_code != 200:
                                body = (await up.aread()).decode()[:2000]
                                try:
                                    detail = json.loads(body).get(
                                        "error", {}).get("message", body)
                                except Exception:
                                    detail = body or f"upstream {up.status_code}"
                                if (not _sent and _tp.step_down(
                                        up.status_code, str(detail))):
                                    _alog("thinking_fallback model=%s "
                                          "level=%s status=%s now=%s",
                                          _t["model"], _tp.level,
                                          up.status_code, _tp.describe(),
                                          level=logging.WARNING)
                                    await q.put(("event", {"thinking_info": {
                                        "level": _tp.level,
                                        "model": str(_t["id"]),
                                        "status": _tp.describe()}}))
                                    continue
                                if (_is_quota_error(up.status_code, detail)
                                        and not _sent
                                        and _ti + 1 < len(_plain_targets)):
                                    _nxt = _plain_targets[_ti + 1]
                                    await q.put(("event", {"continue": {
                                        "from": _t["id"], "to": _nxt["id"],
                                        "reason": str(detail)[:200]}}))
                                    if _nxt.get("kind") == "harness":
                                        async def _emit_p(_c=None, _r=None):
                                            if _r:
                                                await q.put(("line", "data: " + json.dumps(
                                                    {"choices": [{"delta": {
                                                        "reasoning_content": _r}}]})))
                                            if _c:
                                                await q.put(("line", "data: " + json.dumps(
                                                    {"choices": [{"delta": {
                                                        "content": _c}}]})))
                                        try:
                                            _txt = await _harness_handoff(
                                                c, request, _nxt, c.messages,
                                                _emit_p)
                                        except Exception as _he:  # noqa: BLE001
                                            await q.put(("error", _model_failure_text(
                                                str(_he), _nxt["id"])))
                                            return
                                        if _txt:
                                            await q.put(("line", "data: " + json.dumps(
                                                {"choices": [{"delta": {
                                                    "content": _txt}}]})))
                                        await q.put(("done", None))
                                        return
                                    _alog("continue_switch from=%s to=%s "
                                          "status=%s", _t["id"], _nxt["id"],
                                          up.status_code, level=logging.WARNING)
                                    _ti += 1
                                    continue
                                await q.put(("error", _model_failure_text(
                                    detail, _t["model"])))
                                return
                            async for line in up.aiter_lines():
                                if line.strip():
                                    _sent = True
                                    await q.put(("line", line))
                    await q.put(("done", None))
                    return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await q.put(("error", f"swap error: {e}"))

        task = asyncio.create_task(pump())
        collected = ""
        completed = False
        try:
            yield ": connected\n\n"
            if hits:
                yield "data: " + json.dumps({"memory": hits}) + "\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind == "line":
                    line = str(value or "").strip()
                    if line.startswith("data:"):
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            # Emit our own structured terminal frame below so
                            # clients can tell a clean finish from a cut stream.
                            completed = True
                            continue
                        try:
                            ev = json.loads(payload)
                        except Exception:
                            ev = None
                        if isinstance(ev, dict):
                            ch = ev.get("choices") or []
                            if ch and isinstance(ch[0], dict):
                                delta = ch[0].get("delta") or {}
                                part = delta.get("content")
                                if isinstance(part, str):
                                    collected += part
                    yield value + "\n"
                elif kind == "event":
                    yield "data: " + json.dumps(value) + "\n\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'error': value})}\n\n"
                    break
                else:
                    completed = True
                    break
            if completed:
                chat_id = str(getattr(c, "chat_id", "") or "")
                if chat_id:
                    try:
                        saved = [{"role": str(getattr(m, "role", "user") or "user"),
                                  "content": str(getattr(m, "content", "") or "")}
                                 for m in (getattr(c, "messages", None) or [])]
                        saved.append({"role": "assistant",
                                      "content": str(collected or "")})
                        await run_in_threadpool(
                            _save_chat, _owner(request), chat_id, saved,
                            None, None, _store_key(request))
                        try:
                            import assistant_budget
                            last_user = ""
                            for m in reversed(getattr(c, "messages", None) or []):
                                if str(getattr(m, "role", "")) == "user":
                                    last_user = str(getattr(m, "content", "") or "")
                                    break
                            assistant_budget.record(
                                _owner(request),
                                prompt=_estimate_tokens([
                                    {"role": "user", "content": last_user}]),
                                completion=(len(str(collected or "")) + 3) // 4,
                                model=c.model, kind="chat")
                        except Exception:  # noqa: BLE001
                            pass
                    except Exception as e:  # noqa: BLE001
                        _alog("turn_persist_failed chat=%s error=%s",
                              chat_id, str(e)[:300], level=logging.WARNING)
                yield "data: " + json.dumps(
                    {"type": "done",
                     "final": str(collected or "")[:200000]}) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            _alog("chat_done model=%s mode=stream", c.model)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- decision proxy ----------------
class DecisionIn(pydantic.BaseModel):
    model: str
    state: str
    questions: dict


@router.post("/api/assistant/decision")
async def assistant_decision(d: DecisionIn, request: Request):
    _check_model(d.model)
    fwd = _gateway_headers(request)
    try:
        async with httpx.AsyncClient(timeout=7200) as client:
            r = await client.post(_gateway_url("/v1/systemone"),
                                  json={"model": d.model, "state": d.state,
                                        "questions": d.questions},
                                  headers=fwd)
            if r.status_code != 200:
                try:
                    msg = (r.json().get("error") or {}).get("message")
                except Exception:
                    msg = r.text[:400]
                raise HTTPException(r.status_code, msg or "decision failed")
            return r.json()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))


# ---------------- decision chat (chat model styles input, then decision model) ----
_DECIDE_SYSTEM = """You prepare input for a decision model. Read the conversation and \
return ONLY a JSON object, no prose, no code fences:
{"state": "<concise factual situation>", "questions": {"decision": {"type": "choice", \
"instructions": "<the question to decide>", "criteria": {"<option>": "<short description>"}}}}
Rules: 2-8 short option keys; each option is a possible answer; state summarises the \
situation and any constraints; do not invent facts."""


def _extract_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?", "", t).strip()
    t = re.sub(r"```$", "", t).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    return json.loads(t[start:end + 1])


async def _complete(model: str, messages: list, system: str,
                    request: Request) -> str:
    payload = {"model": model, "temperature": 0.2, "max_tokens": 900,
               "messages": ([{"role": "system", "content": system}]
                            if system else []) + messages}
    timeout = httpx.Timeout(connect=10.0, read=3600.0, write=60.0, pool=60.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(_gateway_url("/v1/chat/completions"),
                              json=payload,
                              headers=_gateway_headers(request))
        if r.status_code != 200:
            try:
                msg = (r.json().get("error") or {}).get("message")
            except Exception:
                msg = r.text[:400]
            raise HTTPException(r.status_code, msg or "model call failed")
        data = r.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


async def _prepare_decision(chat_model, messages, system, request) -> dict:
    convo = "\n".join(f"{m.role}: {m.content}" for m in messages[-10:])
    user = ("Conversation so far:\n" + convo +
            "\n\nReturn the decision JSON now.")
    sys_prompt = _DECIDE_SYSTEM + (
        "\n\nExtra instructions:\n" + system if (system or "").strip() else "")
    content = await _complete(chat_model, [{"role": "user", "content": user}],
                              sys_prompt, request)
    try:
        data = _extract_json(content)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"model did not return valid JSON ({e})")
    state = str(data.get("state") or "").strip()
    questions = data.get("questions")
    if not state:
        raise ValueError("prepared JSON is missing 'state'")
    if not isinstance(questions, dict) or not questions:
        raise ValueError("prepared JSON is missing 'questions'")
    norm = {}
    for qid, q in questions.items():
        if not isinstance(q, dict) or str(q.get("type")) != "choice":
            raise ValueError("only 'choice' questions are supported")
        criteria = q.get("criteria")
        if not isinstance(criteria, dict) or len(criteria) < 2:
            raise ValueError("a choice question needs at least 2 options")
        norm[str(qid)] = {
            "type": "choice",
            "instructions": str(q.get("instructions") or "Choose the best option"),
            "criteria": {str(k): (None if v is None else str(v))
                         for k, v in criteria.items()},
        }
    return {"state": state, "questions": norm}


class DecideChatIn(pydantic.BaseModel):
    chat_model: str
    decision_model: str
    messages: list[Msg] = []
    system_prompt: str = ""


def _decision_context(prepared, decision):
    lines = ["A TypeSafe/Laya decision model evaluated the user's request."]
    if prepared.get("state"):
        lines.append("Situation: " + str(prepared["state"]))
    for qid, ans in (decision.get("answers") or {}).items():
        if not isinstance(ans, dict) or ans.get("type") != "choice":
            continue
        probs = ans.get("probabilities") or {}
        top = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)[:6]
        lines.append(
            f"Decision '{qid}': {ans.get('choice')} "
            f"(confidence {ans.get('confidence')}). Options: "
            + ", ".join(f"{k}={v:.2f}" for k, v in top))
    lines.append(
        "Answer the user's last message using this decision. Present the "
        "recommendation and brief reasoning naturally; do not dump raw JSON.")
    return "\n".join(lines)


@router.post("/api/assistant/decide")
async def assistant_decide_chat(d: DecideChatIn, request: Request):
    """Chat-integrated decision: the chat model structures the request, the
    decision model answers, then the chat model replies in natural language.
    Streams SSE: a `decision` event first, then chat deltas."""
    _check_model(d.chat_model)
    _check_model(d.decision_model)
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")
    try:
        prepared = await _prepare_decision(
            d.chat_model, d.messages, d.system_prompt, request)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, f"could not prepare decision: {e}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"decision preparation failed: {e}")
    try:
        async with httpx.AsyncClient(timeout=7200) as client:
            r = await client.post(
                _gateway_url("/v1/systemone"),
                json={"model": d.decision_model, "state": prepared["state"],
                      "questions": prepared["questions"]},
                headers=_gateway_headers(request))
            if r.status_code != 200:
                try:
                    msg = (r.json().get("error") or {}).get("message")
                except Exception:
                    msg = r.text[:400]
                raise HTTPException(r.status_code, msg or "decision failed")
            decision = r.json()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))

    system = (d.system_prompt or "").strip()
    context = _decision_context(prepared, decision)
    system = (system + "\n\n" if system else "") + context
    msgs = [{"role": "system", "content": system}] + [
        {"role": m.role, "content": m.content} for m in d.messages]
    payload = {"model": d.chat_model, "messages": msgs, "stream": True}
    fwd = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        fwd["cookie"] = f"farm_session={sid}"
    tok = access.request_key(request) if request else ""
    if tok:
        fwd["authorization"] = f"Bearer {tok}"

    base = _gateway_url("")
    event = {"decision": {"prepared": prepared,
                          "answers": decision.get("answers") or {},
                          "decision_model": d.decision_model,
                          "chat_model": d.chat_model}}

    async def gen():
        yield "data: " + json.dumps(event) + "\n\n"
        q: asyncio.Queue = asyncio.Queue(maxsize=256)

        async def pump():
            timeout = httpx.Timeout(connect=10.0, read=None, write=60.0,
                                    pool=60.0)
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream(
                            "POST", _openai_chat_url(base),
                            json=payload, headers=fwd) as up:
                        if up.status_code != 200:
                            body = (await up.aread()).decode()[:2000]
                            await q.put(("error", body))
                            return
                        async for line in up.aiter_lines():
                            if line.strip():
                                await q.put(("line", line))
                await q.put(("done", None))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await q.put(("error", f"swap error: {e}"))

        task = asyncio.create_task(pump())
        try:
            yield ": connected\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind == "line":
                    yield value + "\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'error': value})}\n\n"
                    break
                else:
                    break
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- document ingest ----------------
class DocFile(pydantic.BaseModel):
    filename: str
    data_b64: str


class IngestIn(pydantic.BaseModel):
    collection: str
    model: str
    files: list[DocFile] = []
    chunk_size: int = 900
    overlap: int = 120
    distance: str = "Cosine"


_TEXT_EXT = {"txt", "md", "markdown", "rst", "log", "csv", "tsv", "json",
             "toml", "ini", "cfg",
             "yaml", "yml", "toml", "ini", "cfg", "xml", "html", "htm",
             "py", "js", "ts", "tsx", "jsx", "sh", "css", "sql", "c", "h",
             "cpp", "go", "rs", "java"}


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
                 ("&gt;", ">"), ("&#39;", "'"), ("&quot;", '"')):
        text = text.replace(a, b)
    return re.sub(r"[ \t]+", " ", text)


def _csv_to_text(text: str, delimiter: str) -> str:
    """Stdlib CSV/TSV -> Markdown table; capped so huge files stay sane."""
    import csv
    import io as _io
    try:
        rows = []
        for i, row in enumerate(csv.reader(_io.StringIO(text),
                                           delimiter=delimiter)):
            if i >= 5000:
                rows.append(["... truncated ..."])
                break
            cells = []
            for c in row[:100]:
                c = str(c or "").replace("|", "\\|").replace("\n", " ")
                cells.append(c[:500])
            rows.append(cells)
    except Exception:
        return text
    if not rows:
        return text
    def line(cells):
        return "| " + " | ".join(cells) + " |"
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = [line(rows[0]), "| " + " | ".join(["---"] * width) + " |"]
    out += [line(r) for r in rows[1:]]
    return "\n".join(out)


def _markitdown_text(data: bytes, ext: str):
    try:
        from markitdown import MarkItDown
        res = MarkItDown().convert_stream(
            io.BytesIO(data), file_extension="." + ext)
        text = str(getattr(res, "text_content", "") or "")
        return text if text.strip() else None
    except Exception:
        return None


def extract_text(filename: str, data: bytes) -> str:
    """Best-effort text extraction for common document types."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext in ("pdf", "docx", "pptx", "xlsx", "xlsm", "csv", "tsv",
               "html", "htm", "xml", "json", "epub", "rtf", "odt",
               "ods", "odp", "eml", "msg", "ipynb", "zip"):
        converted = _markitdown_text(data, ext)
        if converted:
            return converted
    if ext in ("csv", "tsv"):
        text = data.decode("utf-8", "replace")
        return _csv_to_text(text, "\t" if ext == "tsv" else ",")
    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except Exception:
            raise ValueError("PDF support needs the 'pypdf' package")
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    if ext in ("docx", "doc"):
        try:
            import docx
        except Exception:
            raise ValueError("DOCX support needs the 'python-docx' package")
        document = docx.Document(io.BytesIO(data))
        return "\n".join(p.text for p in document.paragraphs)
    if ext in ("xlsx", "xlsm"):
        try:
            import openpyxl
        except Exception:
            raise ValueError("XLSX support needs the 'openpyxl' package")
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True,
                                    data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"# Sheet: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                if any(cells):
                    out.append("\t".join(cells))
        return "\n".join(out)
    text = data.decode("utf-8", "replace")
    if ext in ("html", "htm", "xml"):
        return _strip_html(text)
    if ext in ("json",):
        try:
            return json.dumps(json.loads(text), indent=2)
        except Exception:
            return text
    if ext in _TEXT_EXT or not ext:
        return text
    # unknown binary type: refuse rather than embed garbage
    raise ValueError(f"unsupported file type '.{ext}'")


def _require_collection(request: Request, name: str,
                        allow_create: bool = False) -> None:
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    if not _granted(request, name):
        raise HTTPException(403,
                            f"collection '{name}' is not granted to this key")
    if name not in qdrant.collections() and not allow_create:
        raise HTTPException(400, f"collection '{name}' does not exist")


class PromptIn(pydantic.BaseModel):
    agent: str = ""
    skills: list[str] | None = None
    prompts: list[str] | None = None
    mcp_servers: list[str] | None = None
    plugin_tools: list[str] | None = None
    terminal_enabled: bool = False
    collection: str = ""
    embedding_model: str = ""
    pinned_docs: list[str] = []
    system_prompt: str = ""


@router.post("/api/assistant/system-prompt")
async def assistant_system_prompt_preview(k: PromptIn, request: Request):
    """Return the assembled dynamic system prompt for the caller's current
    capabilities + their extra instructions (settings preview)."""
    ctx = await run_in_threadpool(_context, request)
    return {"prompt": _dynamic_system_prompt(ctx, k, request)}


class AnswerItem(pydantic.BaseModel):
    selected: list[str] = []
    custom: str = ""


class AnswerIn(pydantic.BaseModel):
    question_id: str
    # one entry per question in the form; legacy single answers still work
    answers: list[AnswerItem] = []
    selected: list[str] = []
    custom: str = ""


@router.post("/api/assistant/answer")
async def assistant_answer(k: AnswerIn, request: Request):
    """Resolve a pending ask_user question (single or multi-question form)."""
    entry = _ASK_PENDING.get(k.question_id)
    if not entry:
        raise HTTPException(404, "question expired or unknown")
    who = _login_name(request)
    if entry.get("user") and who and entry["user"] != who:
        raise HTTPException(403, "not your question")
    fut = entry.get("future")
    if fut is None or fut.done():
        raise HTTPException(409, "already answered")
    answers = [{"selected": a.selected, "custom": a.custom} for a in k.answers]
    if not answers:
        answers = [{"selected": k.selected, "custom": k.custom}]
    fut.set_result({"answers": answers})
    _alog("ask_user_answered id=%s answers=%d",
          k.question_id, len(answers))
    return {"ok": True}


class CommandsBulkIn(pydantic.BaseModel):
    commands: list = []


@router.put("/api/assistant/commands")
async def replace_commands(k: CommandsBulkIn, request: Request):
    vals = []
    for c in (k.commands or []):
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip().lstrip("/")[:80]
        tpl = str(c.get("template") or "").strip()
        if not name or not tpl:
            continue
        c = dict(c)
        c["name"] = name
        c["template"] = tpl[:8000]
        vals.append(c)
    _save_commands(_owner(request), _store_key(request), vals)
    return {"ok": True}


class WorkspaceIn(pydantic.BaseModel):
    workspace: str = ""
    harness_id: str = ""


@router.post("/api/assistant/companion/workspace")
async def assistant_workspace(k: WorkspaceIn, request: Request):
    owner = _owner(request)
    hid = k.harness_id or companion_harness.selected(owner) or "default"
    companion_harness.set_workspace(owner, k.workspace, hid,
                                    lock=bool(k.workspace))
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    return {"ok": True, "workspace": companion_harness.workspace(owner, hid)}


class HarnessResultIn(pydantic.BaseModel):
    id: str
    exit_code: int = 0
    output: str = ""
    data: dict | list | None = None


async def _desktop_read_job(request: Request, op: str, args: dict,
                             allow_home: bool = False):
    owner = _owner(request)
    if not companion_harness.connected(owner):
        raise HTTPException(400, "desktop harness is not connected")
    if not companion_harness.workspace(owner) and not allow_home:
        raise HTTPException(400, "desktop workspace is not set")
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": op, "args": args}, 60)
    if not res.get("ok"):
        raise HTTPException(502, str(res.get("error") or "desktop job failed"))
    data = res.get("data")
    if isinstance(data, dict) and data.get("error"):
        raise HTTPException(400, str(data["error"]))
    return data


@router.get("/api/assistant/mcp-prompts")
async def list_mcp_prompts(request: Request):
    ctx = await run_in_threadpool(_context, request)
    return {"commands": _mcp_prompt_commands(
        ctx, None)}


@router.get("/api/assistant/desktop/plugin-catalog")
async def desktop_plugin_catalog(request: Request):
    if not companion_harness.connected(_owner(request)):
        raise HTTPException(400, "desktop harness is not connected")
    data = await _desktop_plugin_catalog(_owner(request))
    return _filter_plugin_catalog(
        data, access.request_plugins_allow(request))


@router.get("/api/assistant/desktop/fs")
async def desktop_fs(request: Request, path: str = ""):
    return await _desktop_read_job(request, "list_dir", {"path": path})


@router.get("/api/assistant/desktop/file")
async def desktop_file(request: Request, path: str):
    if not path:
        raise HTTPException(400, "path is required")
    return await _desktop_read_job(request, "read", {"path": path}, allow_home=True)


class DesktopWorkspaceIn(pydantic.BaseModel):
    path: str = ""


@router.post("/api/assistant/desktop/workspace")
async def desktop_set_workspace(k: DesktopWorkspaceIn, request: Request):
    owner = _owner(request)
    if not companion_harness.connected(owner):
        raise HTTPException(400, "desktop harness is not connected")
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": "set_workspace",
                "args": {"path": k.path}}, 15)
    if not res.get("ok"):
        raise HTTPException(502, str(res.get("error") or "workspace switch failed"))
    data = res.get("data") or {}
    path = str(data.get("workspace") or k.path or "")
    hid = companion_harness.selected(owner) or "default"
    companion_harness.set_workspace(owner, path, hid, lock=True)
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    return {"ok": True, "workspace": path}


# ---------------- farm-native artifacts ----------------
class NativeArtifactPathsIn(pydantic.BaseModel):
    paths: list[str] = []


def _native_artifacts_dir() -> str:
    return os.environ.get("FARM_NATIVE_ARTIFACTS") or os.path.join(os.getcwd(), "artifacts")


def _native_artifact_path(rel: str) -> tuple[str, str]:
    base = os.path.realpath(_native_artifacts_dir())
    clean = str(rel or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in clean.split("/"):
        raise HTTPException(400, "invalid artifact path")
    try:
        full = under(base, clean)
    except ValueError:
        raise HTTPException(400, "invalid artifact path") from None
    return base, full


def _native_artifact_rows() -> list:
    base = _native_artifacts_dir()
    rows = []
    if not os.path.isdir(base):
        return rows
    for root, _dirs, files in os.walk(base):
        for name in files:
            full = os.path.join(root, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            rows.append({"path": rel, "size": st.st_size, "modified": st.st_mtime})
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows[:500]


@router.get("/api/assistant/native/artifacts")
async def native_artifacts(request: Request):
    if not _control_identity():
        raise HTTPException(404, "not found")
    return {"artifacts": await run_in_threadpool(_native_artifact_rows)}


@router.get("/api/assistant/native/artifacts/download")
async def native_artifact_download(request: Request, path: str = ""):
    if not _control_identity():
        raise HTTPException(404, "not found")
    base, full = _native_artifact_path(path)
    if not os.path.isfile(full):
        raise HTTPException(404, "artifact not found")
    return Response(content=open(full, "rb").read(), media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="' +
                             os.path.basename(full).replace('"', '') + '"'})


@router.post("/api/assistant/native/artifacts/zip")
async def native_artifact_zip(k: NativeArtifactPathsIn, request: Request):
    if not _control_identity():
        raise HTTPException(404, "not found")
    if not k.paths:
        raise HTTPException(400, "no artifacts selected")
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in k.paths[:200]:
            _base, full = _native_artifact_path(rel)
            if os.path.isfile(full):
                zf.write(full, rel)
    return Response(content=buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="artifacts.zip"'})


@router.delete("/api/assistant/native/artifacts")
async def native_artifact_delete(request: Request, path: str = ""):
    if not _control_identity():
        raise HTTPException(404, "not found")
    _base, full = _native_artifact_path(path)
    if not os.path.isfile(full):
        raise HTTPException(404, "artifact not found")
    os.remove(full)
    try:
        parent = os.path.dirname(full)
        while parent != _base and not os.listdir(parent):
            os.rmdir(parent); parent = os.path.dirname(parent)
    except OSError:
        pass
    return {"ok": True}


@router.get("/api/assistant/desktop/artifacts")
async def desktop_artifacts(request: Request):
    owner = _owner(request)
    if not companion_harness.connected(owner):
        return {"artifacts": []}
    data = await _desktop_read_job(request, "artifacts_list", {}, allow_home=True)
    rows = []
    for e in ((data or {}).get("entries") or []):
        if not isinstance(e, dict) or not e.get("path"):
            continue
        rows.append({"path": str(e["path"]), "size": int(e.get("size") or 0),
                     "modified": float(e.get("mtime") or 0) / 1000.0,
                     "source": "desktop"})
    return {"artifacts": rows}


class ArtifactPathsIn(pydantic.BaseModel):
    paths: list[str] = []


@router.post("/api/assistant/desktop/artifacts/zip")
async def desktop_artifact_zip(k: ArtifactPathsIn, request: Request):
    if not k.paths:
        raise HTTPException(400, "no artifacts selected")
    data = await _desktop_read_job(request, "read_many",
                                   {"paths": k.paths[:100]}, allow_home=True)
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in ((data or {}).get("files") or []):
            try:
                zf.writestr(str(f.get("path") or "artifact"),
                            base64.b64decode(f.get("data") or ""))
            except Exception:
                pass
    return Response(content=buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="artifacts.zip"'})


@router.post("/api/assistant/desktop/artifacts/delete")
async def desktop_artifact_delete_many(k: ArtifactPathsIn, request: Request):
    if not k.paths:
        return {"ok": True, "deleted": [], "errors": []}
    data = await _desktop_read_job(request, "delete_paths",
                                   {"paths": k.paths[:200]}, allow_home=True)
    return {"ok": True, **(data or {})}


@router.delete("/api/assistant/desktop/artifacts")
async def desktop_artifact_delete(request: Request, path: str = ""):
    if not path:
        raise HTTPException(400, "path is required")
    await _desktop_read_job(request, "delete_path", {"path": path}, allow_home=True)
    return {"ok": True}


@router.get("/api/assistant/desktop/git/status")
async def desktop_git_status(request: Request):
    return await _desktop_read_job(request, "vcs_status", {})


@router.get("/api/assistant/desktop/git/diff")
async def desktop_git_diff(request: Request, path: str = "",
                           staged: bool = False):
    path = _safe_repo_path(path)
    return await _desktop_read_job(
        request, "vcs_diff", {"path": path, "staged": staged})


_PAIR_CODES: dict = {}


def _pair_cleanup():
    now = time.time()
    for code, ent in list(_PAIR_CODES.items()):
        if float(ent.get("expires") or 0) < now:
            _PAIR_CODES.pop(code, None)


def _pair_issue(request: Request) -> dict:
    """A one-time pairing code for the caller's own key (header or session)."""
    _pair_cleanup()
    key = (access.request_token_from_scope(request.scope)
           or access.request_key(request) or "").strip()
    if not key:
        raise HTTPException(400, "An API-key identity is required for pairing")
    code = secrets.token_urlsafe(24)
    base = str(request.base_url).rstrip("/")
    pin = str(os.environ.get("FARM_TLS_PIN") or "").strip()
    ca_url = base + "/api/tls/ca.crt" if os.environ.get("FARM_TLS_CA") else ""
    _PAIR_CODES[code] = {"key": key, "expires": time.time() + 300,
                         "base": base, "pin": pin, "ca_url": ca_url}
    return {"code": code, "expires_in": 300, "url": base,
            "tls_pin": pin, "tls_ca_url": ca_url,
            "pair_url": base + "/companion/pair?code=" + code}


@router.post("/api/companion/pair")
async def companion_pair_create(request: Request):
    return _pair_issue(request)


@router.get("/companion/sso-done")
async def companion_sso_done(request: Request):
    """Where a companion's single sign-on lands. The companion apps cannot
    finish SSO inside their own window (providers refuse embedded views, and
    the apps send other sites to the system browser), so they start SSO in
    the browser with next=/companion/sso-done. After sign-in the browser
    holds the session; this hands that person's own key to the app through
    the usual one-time pairing link, which the app asks to confirm."""
    from fastapi.responses import RedirectResponse
    try:
        r = _pair_issue(request)
    except HTTPException:
        return RedirectResponse("/", status_code=303)
    return RedirectResponse("/companion/pair?code=" + r["code"],
                            status_code=303,
                            headers={"Cache-Control": "no-store"})


class PairExchangeIn(pydantic.BaseModel):
    code: str = ""


@router.post("/api/companion/pair/exchange")
async def companion_pair_exchange(k: PairExchangeIn):
    _pair_cleanup()
    ent = _PAIR_CODES.pop(str(k.code or ""), None)
    if not ent:
        raise HTTPException(404, "pairing code expired or already used")
    return {"url": ent["base"], "key": ent["key"],
            "pin": ent.get("pin") or "", "tls_pin": ent.get("pin") or "",
            "ca_url": ent.get("ca_url") or ""}


@router.get("/api/companion/pair/{code}/qr.svg")
async def companion_pair_qr(code: str):
    _pair_cleanup()
    if code not in _PAIR_CODES:
        raise HTTPException(404, "pairing code expired")
    import qrcode
    import qrcode.image.svg
    base = _PAIR_CODES[code]["base"]
    url = base + "/companion/pair?code=" + code
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


@router.get("/companion/pair")
async def companion_pair_page(code: str = ""):
    # Only a code this farm issued is echoed into the page (taken from the
    # farm's own table, never the request string), and the JSON is made safe
    # for a <script> block: json.dumps alone leaves "</script>" intact.
    known = next((k for k in list(_PAIR_CODES) if k == str(code or "")), "")
    pin = str(_PAIR_CODES.get(known, {}).get("pin") or "") if known else ""

    def _js(v: str) -> str:
        return (json.dumps(v).replace("<", "\\u003c").replace(">", "\\u003e")
                .replace("&", "\\u0026"))
    # The deep link is completed with the farm base by JS after load.
    return HTMLResponse("""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect companion</title>
<style>body{font:16px system-ui;background:#11151c;color:#e2e8f3;padding:24px;text-align:center}
a,button{display:block;margin:10px auto;padding:12px 16px;border-radius:10px;
background:#23324a;color:#e2e8f3;text-decoration:none;border:0;font:inherit;max-width:320px}
small{color:#7b87a3}</style></head><body>
<h2>Opening the companion…</h2>
<p>If nothing happens, install the app or open it manually.</p>
<a id="open" href="#">Open companion</a>
<a href="https://github.com/dakotacookson/llama-farm-chat-companion/releases/latest">Download Android / desktop</a>
<p><small>Pairing code expires in 5 minutes and works once.</small></p>
<script>
var code = %s;
var pin = %s;
var base = location.origin;
var link = "llamafarm-companion://connect?url=" + encodeURIComponent(base)
  + "&pair=" + encodeURIComponent(code)
  + (pin ? "&pin=" + encodeURIComponent(pin) : "");
document.getElementById("open").href = link;
setTimeout(function(){ location.href = link; }, 250);
</script></body></html>""" % (_js(known), _js(pin)))


@router.post("/api/assistant/companion/harness/poll")
async def assistant_harness_poll(request: Request, timeout: int = 25,
                                 workspace: str | None = None,
                                 harness_id: str | None = None,
                                 harness_name: str | None = None,
                                 platform_name: str = "",
                                 arch: str = "", version: str = "",
                                 backends: str = ""):
    """Long-poll for a job from one desktop companion harness."""
    owner = _owner(request)
    name = str(harness_name or "").strip()
    if not name or name.lower() in ("default", "unknown", "companion"):
        name = (request.client.host if request.client else "") or "Companion"
    job = await companion_harness.poll(
        owner, max(5, min(int(timeout), 50)), workspace,
        harness_id=harness_id, harness_name=name,
        platform=platform_name, arch=arch, version=version,
        backends=backends)
    _invalidate_config_cache(owner)
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    return {"job": job, "connected": companion_harness.connected(owner),
            "workspace": companion_harness.workspace(owner),
            "harnesses": companion_harness.harnesses(owner),
            "selected": companion_harness.selected(owner)}


class HarnessDisconnectIn(pydantic.BaseModel):
    id: str = ""


@router.post("/api/assistant/companion/harness/disconnect")
async def assistant_harness_disconnect(k: HarnessDisconnectIn,
                                       request: Request):
    owner = _owner(request)
    companion_harness.remove(owner, k.id)
    _invalidate_config_cache(owner)
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    return {"ok": True}


@router.get("/api/assistant/companion/harnesses")
async def assistant_harnesses(request: Request):
    return {"harnesses": companion_harness.harnesses(
                _owner(request), include_offline=True),
            "selected": companion_harness.selected(_owner(request))}


class HarnessSelectIn(pydantic.BaseModel):
    id: str = ""


@router.post("/api/assistant/companion/harnesses/select")
async def assistant_harnesses_select(k: HarnessSelectIn, request: Request):
    owner = _owner(request)
    if not companion_harness.select(owner, k.id):
        raise HTTPException(404, "harness not found")
    _invalidate_config_cache(owner)
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    return {"ok": True, "selected": k.id}


@router.websocket("/api/assistant/companion/harness/ws")
async def companion_harness_ws(websocket: WebSocket):
    """Persistent harness channel: farm pushes jobs, companion replies fast."""
    tok = (access.request_token_from_scope(websocket.scope) or "").strip()
    owner = (owner_id(tok)
             if tok else "console")
    q = websocket.query_params
    hid = str(q.get("harness_id") or "default")[:120]
    name = str(q.get("harness_name") or "").strip()[:120]
    workspace = str(q.get("workspace") or "")[:2000]
    await websocket.accept()
    companion_harness.connect_ws(
        owner, hid, name, workspace,
        platform=str(q.get("platform") or ""),
        arch=str(q.get("arch") or ""),
        version=str(q.get("version") or ""),
        backends=q.get("backends"))
    companion_harness.register_ws(
        owner, hid, websocket.send_json,
        lambda: asyncio.create_task(websocket.close()))
    _invalidate_config_cache(owner)
    assistant_events.publish(owner, {"type": "desktop_harnesses"})
    done = asyncio.Event()

    async def receive():
        try:
            while True:
                msg = await websocket.receive_json()
                kind = str((msg or {}).get("type") or "")
                if kind == "result":
                    companion_harness.submit(owner, str(msg.get("id") or ""),
                                             int(msg.get("exit_code") or 0),
                                             str(msg.get("output") or ""),
                                             msg.get("data"))
                elif kind == "job_event":
                    await companion_harness.dispatch_job_event(
                        owner, str(msg.get("id") or ""),
                        msg.get("event"))
                elif kind == "ping":
                    companion_harness.touch_ws(owner, hid)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            pass
        finally:
            done.set()

    recv_task = asyncio.create_task(receive())
    try:
        while not done.is_set():
            job = await companion_harness.next_ws_job(owner, hid, 20)
            if done.is_set():
                break
            if job:
                await websocket.send_json({"type": "job", "job": job})
            else:
                await websocket.send_json({"type": "ping"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        done.set()
        recv_task.cancel()
        try:
            await recv_task
        except Exception:
            pass
        companion_harness.unregister_ws(owner, hid)
        companion_harness.disconnect_ws(owner, hid)
        _invalidate_config_cache(owner)
        assistant_events.publish(owner, {"type": "desktop_harnesses"})


@router.post("/api/assistant/companion/harness/result")
async def assistant_harness_result(k: HarnessResultIn, request: Request):
    ok = companion_harness.submit(_owner(request), k.id, k.exit_code,
                                  k.output, k.data)
    if not ok:
        raise HTTPException(404, "job not found or expired")
    return {"ok": True}


class StopIn(pydantic.BaseModel):
    chat_id: str = ""


@router.post("/api/assistant/stop")
async def assistant_stop(k: StopIn, request: Request):
    """Stop this chat's cloud/local work: cancel sub-agents and close their
    upstream streams. The browser also aborts its SSE fetch, which closes the
    main request's upstream connection (Ollama Cloud has no cancel API)."""
    owner = _owner(request)
    n = assistant_agents.cancel_all(owner, k.chat_id or None)
    return {"ok": True, "cancelled": n}


@router.post("/api/assistant/chat")
async def assistant_chat(c: ChatIn, request: Request):
    """Stream headers immediately; prepare memory/tools with keepalives.

    The preamble can be slow (cold embedding model, Qdrant recall, pinned
    document reconstruction). Buffering it before the first byte caused
    browser fetch NetworkError. The inner implementation still returns the
    normal/tool SSE stream; this wrapper just fronts it.
    """
    async def _stream():
        yield ": connected\n\n"
        task = asyncio.create_task(_assistant_chat_impl(c, request))
        resp = None
        try:
            while True:
                try:
                    resp = await asyncio.wait_for(
                        asyncio.shield(task), timeout=10.0)
                    break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
            async for chunk in resp.body_iterator:
                yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            yield "data: " + json.dumps({"error": public_error(e, "request failed")}) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            if not task.done():
                task.cancel()
    return StreamingResponse(_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- sub-agents ----------------
def _persisted_agents(owner: str, key: str) -> list:
    try:
        data = _read_store(owner, key)
    except Exception:
        return []
    arr = data.get("agents")
    return [a for a in arr if isinstance(a, dict)] if isinstance(arr, list) else []


@_store_locked
def _purge_chat_records(owner: str, key: str, chat_id: str) -> None:
    """Drop persisted agent transcripts + master todos for a deleted/cleared
    chat so its run cards cannot reappear."""
    if chat_id:
        try:
            assistant_board.purge_chat(owner, chat_id)
        except Exception:
            pass
    if chat_id:
        try:
            from farm_addons import memory_brain as _mb
            _mb.forget_chat(owner, chat_id)
        except Exception:
            pass
        try:
            from farm_addons import memory_dream as _md
            _md.forget_chat(owner, chat_id)
        except Exception:
            pass
    try:
        data = _read_store(owner, key)
        arr = data.get("agents")
        if isinstance(arr, list):
            data["agents"] = [
                a for a in arr
                if not (isinstance(a, dict)
                        and (a.get("parent_chat") or "") == (chat_id or ""))]
        todos = data.get("todos")
        if isinstance(todos, dict):
            todos.pop(chat_id or "", None)
            data["todos"] = todos
        _write_store(owner, data, key)
    except Exception:
        pass


@_store_locked
def _persist_agent(owner: str, key: str, agent: dict) -> None:
    if not owner:
        return
    try:
        data = _read_store(owner, key)
    except Exception:
        data = {}
    arr = [a for a in (data.get("agents") or [])
           if isinstance(a, dict) and a.get("id") != agent.get("id")]
    arr.insert(0, agent)
    data["agents"] = arr[:40]
    try:
        _write_store(owner, data, key)
    except Exception:
        pass


assistant_agents.set_persister(_persist_agent)


@router.get("/api/assistant/todos")
async def assistant_todos(request: Request, chat_id: str = ""):
    return {"chat_id": chat_id,
            "todos": _load_master_todos(_owner(request), _store_key(request),
                                        chat_id)}


def _board_agent_stale(owner: str, a: dict) -> bool:
    cid = str((a or {}).get("board_card_id") or "")
    return bool(cid) and not assistant_board.get_card(str(owner or ""), cid)


@_store_locked
def _purge_missing_board_agents(owner: str, key: str) -> None:
    """Drop persisted sub-agent records whose board card no longer exists."""
    try:
        data = _read_store(owner, key)
    except Exception:
        return
    arr = data.get("agents")
    if not isinstance(arr, list):
        return
    keep = [a for a in arr
            if not (isinstance(a, dict) and _board_agent_stale(owner, a))]
    if len(keep) != len(arr):
        data["agents"] = keep
        try:
            _write_store(owner, data, key)
        except Exception:
            pass


@router.get("/api/assistant/agents")
async def assistant_agents_list(request: Request, model: str = "",
                               chat_id: str | None = None):
    owner = _owner(request)
    key = _store_key(request)
    _purge_missing_board_agents(owner, key)
    for a in list(assistant_agents.list_for(owner)):
        if _board_agent_stale(owner, a):
            assistant_agents.remove(owner, a["id"])
            continue
        # A finished/cancelled board card must not leave its worker running.
        cid = str(a.get("board_card_id") or "")
        if cid and str(a.get("status") or "") not in (
                "done", "error", "cancelled"):
            try:
                card = assistant_board.get_card(owner, cid) or {}
            except Exception:
                card = {}
            if str(card.get("status") or "") in (
                    "done", "blocked", "cancelled"):
                assistant_agents.cancel(a["id"])
    merged = {a.get("id"): a for a in _persisted_agents(owner, key)
              if a.get("id") and not _board_agent_stale(owner, a)}
    for a in assistant_agents.list_for(owner):
        merged[a["id"]] = a
    items = sorted(merged.values(), key=lambda x: x.get("created") or 0,
                   reverse=True)[:60]
    if chat_id is not None:
        items = [a for a in items
                 if (a.get("parent_chat") or "") == (chat_id or "")
                 or a.get("board_card_id") or a.get("automation_id")]
    if model:
        # "all agents for this model" (active + finished), plus all board work
        items = [a for a in items
                 if a.get("model") == model or a.get("board_card_id")
                 or a.get("automation_id")]
    cap = assistant_agents.capacity_snapshot(model) if model else None
    return {"agents": items, "capacity": cap}


@router.get("/api/assistant/agents/stream")
async def assistant_agents_stream(request: Request,
                                  chat_id: str | None = None):
    """SSE: initial snapshot, then live agent/step/delta events for this owner
    (optionally scoped to one chat)."""
    owner = _owner(request)
    q = assistant_agents.subscribe(owner)

    def _scoped(list_):
        if chat_id is None:
            return list_
        cid = chat_id or ""
        return [a for a in list_
                if ((a.get("parent_chat") or "") == cid
                    or a.get("board_card_id")
                    or a.get("automation_id"))
                and not _board_agent_stale(owner, a)]

    def _is_board_agent(agent_id):
        a = assistant_agents.get(str(agent_id or "")) or {}
        return bool(a.get("board_card_id"))

    def _keep(ev):
        if chat_id is None:
            return True
        if ev.get("type") == "agent":
            a = ev.get("agent") or {}
            return (((a.get("parent_chat") or "") == (chat_id or "")
                     or bool(a.get("board_card_id"))
                     or bool(a.get("automation_id")))
                    and not _board_agent_stale(owner, a))
        if ev.get("type") in ("agent_delta", "agent_step"):
            if (ev.get("chat_id") or "") == (chat_id or ""):
                return True
            if _is_board_agent(ev.get("id")):
                live = assistant_agents.get(str(ev.get("id") or "")) or {}
                return not _board_agent_stale(owner, live)
            return False
        return True

    async def gen():
        try:
            yield "data: " + json.dumps(
                {"type": "agents",
                 "agents": _scoped(assistant_agents.list_for(owner))}) + "\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    if ev.get("type") == "agents" and chat_id is not None:
                        ev = dict(ev)
                        ev["agents"] = _scoped(ev.get("agents") or [])
                    if not _keep(ev):
                        continue
                    yield "data: " + json.dumps(ev) + "\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            assistant_agents.unsubscribe(owner, q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.get("/api/assistant/agents/board")
async def assistant_agent_board(request: Request, chat_id: str = ""):
    owner = _owner(request)
    run = _board_get(owner, chat_id)
    if not run:
        for a in assistant_agents.list_for(owner):
            in_chat = (a.get("parent_chat") or "") == (chat_id or "")
            if in_chat and a.get("run_id"):
                run = {"run_id": a["run_id"], "dir": f"runs/{a['run_id']}"}
                break
    if not run:
        raise HTTPException(404, "no shared board for this chat")
    user = _login_name(request)
    session = "assistant-" + owner[:16]
    out = await _board_exec(user, session, run["dir"],
                            ["read", "--since", "0", "--limit", "200",
                             "--include-contract"])
    try:
        data = json.loads(out)
    except Exception:
        data = {"events": [], "contract": out}
    return {"run_id": run.get("run_id") or "",
            "contract": data.get("contract") or "",
            "events": data.get("events") or []}


@router.delete("/api/assistant/agents/{agent_id}")
async def delete_agent(agent_id: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    assistant_agents.remove(owner, agent_id)
    try:
        data = _read_store(owner, key)
        arr = data.get("agents")
        if isinstance(arr, list):
            data["agents"] = [a for a in arr
                              if not (isinstance(a, dict)
                                      and a.get("id") == agent_id)]
            _write_store(owner, data, key)
    except Exception:
        pass
    assistant_agents.publish(owner, {
        "type": "agents", "agents": assistant_agents.list_for(owner)})
    return {"ok": True}


@router.get("/api/assistant/agents/{agent_id}")
async def assistant_agent_detail(agent_id: str, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    a = assistant_agents.get(agent_id)
    if a is not None and a.get("owner") == owner:
        return {"agent": assistant_agents.detail(a)}
    for x in _persisted_agents(owner, key):
        if x.get("id") == agent_id:
            return {"agent": x}
    raise HTTPException(404, "agent not found")


@router.post("/api/assistant/agents/{agent_id}/cancel")
async def assistant_agent_cancel(agent_id: str, request: Request):
    owner = _owner(request)
    a = assistant_agents.get(agent_id)
    if not a or a.get("owner") != owner:
        raise HTTPException(404, "agent not found")
    assistant_agents.cancel(agent_id)
    return {"ok": True}


@router.post("/api/assistant/ingest")
async def assistant_ingest(k: IngestIn, request: Request):
    if not k.files:
        raise HTTPException(400, "no files")
    _require_collection(request, k.collection, allow_create=True)
    sources = []
    errors = []
    for f in k.files:
        try:
            data = base64.b64decode(f.data_b64 or "")
        except Exception:
            errors.append(f"{f.filename}: invalid base64")
            continue
        if len(data) > _MAX_DOC_BYTES:
            errors.append(f"{f.filename}: too large (>{_MAX_DOC_BYTES} bytes)")
            continue
        try:
            text = extract_text(f.filename, data)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{f.filename}: " + public_error(e, "could not read the file"))
            continue
        text = (text or "").strip()
        if not text:
            errors.append(f"{f.filename}: no text extracted")
            continue
        sources.append({"type": "text", "text": text[:_MAX_DOC_CHARS],
                        "label": f.filename})
    if not sources:
        raise HTTPException(400, "; ".join(errors) or "nothing to ingest")
    _alog("ingest_request user=%s collection=%s model=%s files=%d errors=%d",
          _login_name(request), k.collection, k.model, len(sources),
          len(errors))
    _t_ingest = time.monotonic()
    try:
        result = await ingest.ingest(k.collection, k.model, sources,
                                     chunk_size=k.chunk_size,
                                     overlap=k.overlap, distance=k.distance,
                                     owner=_owner(request),
                                     api_key=_req_key(request))
    except ValueError as e:
        _alog("ingest_rejected collection=%s error=%s", k.collection,
              str(e)[:400], level=logging.WARNING)
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        _alog("ingest_error collection=%s error=%s", k.collection,
              str(e)[:400], level=logging.ERROR)
        raise HTTPException(502, f"ingest failed: {e}")
    _alog("ingest_response collection=%s chunks=%s upserted=%s ms=%d",
          k.collection, result.get("chunks"), result.get("upserted"),
          int((time.monotonic() - _t_ingest) * 1000))
    result["errors"] = errors
    return result


# ---------------- memory management (per granted collection) ----------------
class MemoryNameIn(pydantic.BaseModel):
    name: str


class MemoryCreateIn(pydantic.BaseModel):
    name: str
    model: str = ""


def _scroll_point_ids(name: str) -> list:
    ids, offset = [], None
    while True:
        body = {"limit": 1000, "with_payload": False, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body)
        if st != 200 or not isinstance(data, dict):
            raise RuntimeError(f"scroll failed: {data}")
        result = data.get("result") or {}
        pts = result.get("points") or []
        ids.extend(p.get("id") for p in pts if p.get("id") is not None)
        offset = result.get("next_page_offset")
        if not pts or offset is None:
            break
    return ids


def _clear_points(name: str) -> int:
    ids = _scroll_point_ids(name)
    for i in range(0, len(ids), 1000):
        st, body = qdrant.request(
            "POST", f"/collections/{name}/points/delete?wait=true",
            {"points": ids[i:i + 1000]})
        if st not in (200, 201):
            raise RuntimeError(f"delete failed: {body}")
    return len(ids)


def _granted(request: Request, name: str) -> bool:
    """Own collections; everyone's for the management view (memory_spaces)."""
    allow = access.request_qdrant_allow(request)
    return (allow is None or name in allow
            or name == _user_collection(request))


@router.post("/api/assistant/memory/create")
async def memory_create(k: MemoryCreateIn, request: Request):
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    try:
        name = ingest._valid_name(k.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not _granted(request, name):
        raise HTTPException(403, f"collection '{name}' is not granted to this key")
    if name in qdrant.collections():
        return {"ok": True, "created": False}
    if not (k.model or "").strip():
        raise HTTPException(400, "embedding model is required to create a collection")
    try:
        vectors = await ingest.embed_texts(k.model, ["hello"],
                                           api_key=_req_key(request))
        dim = len(vectors[0]) if vectors and vectors[0] else 0
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"embedding failed: {e}")
    if not dim:
        raise HTTPException(502, "embedding model returned no vector")
    st, body = qdrant.create_collection(name, dim, "Cosine")
    if st not in (200, 201):
        raise HTTPException(502, f"create failed: {body}")
    addon_config.set_rag_collection_meta(name, {
        "dim": dim, "distance": "Cosine", "model": k.model, "count": 0})
    return {"ok": True, "created": True, "dim": dim}


@router.post("/api/assistant/memory/clear")
async def memory_clear(k: MemoryNameIn, request: Request):
    _require_collection(request, k.name)
    try:
        deleted = await run_in_threadpool(_clear_points, k.name)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"clear failed: {e}")
    return {"ok": True, "deleted": deleted}


@router.post("/api/assistant/memory/brain/wipe")
async def memory_brain_wipe(request: Request):
    from farm_addons import memory_brain
    try:
        res = await run_in_threadpool(memory_brain.wipe, _owner(request))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"brain wipe failed: {e}")
    return res


@router.post("/api/assistant/memory/qdrant/wipe")
async def memory_qdrant_wipe(request: Request):
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    # "Wipe my memory": only the caller's own collections, even for an admin
    # who may browse everyone's.
    import memory_spaces
    owned = memory_spaces.owned_collections(request)
    try:
        names = qdrant.collections()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"could not list collections: {e}")
    names = [n for n in names if n in owned]
    cleared = {}
    for name in names:
        try:
            cleared[name] = await run_in_threadpool(_clear_points, name)
        except Exception as e:  # noqa: BLE001
            cleared[name] = f"error: {e}"
    return {"ok": True, "collections": cleared}


@router.post("/api/assistant/memory/obsidian/wipe")
async def memory_obsidian_wipe(request: Request):
    # Each person wipes their own vault space only; there is no shared vault.
    import memory_spaces
    space = memory_spaces.vault_space(_owner(request), create=False)
    if not space or not os.path.isdir(space):
        return {"ok": True, "vault": "", "removed": 0}
    from farm_addons import obsidian
    try:
        res = await run_in_threadpool(obsidian.wipe_notes, space)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"obsidian wipe failed: {e}")
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "obsidian wipe failed")
    return res


@router.post("/api/assistant/memory/delete")
async def memory_delete(k: MemoryNameIn, request: Request):
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    name = (k.name or "").strip()
    if not name:
        raise HTTPException(400, "collection name required")
    if not _granted(request, name):
        raise HTTPException(403, f"collection '{name}' is not granted to this key")
    meta = addon_config.rag_collection_meta().get(name) or {}

    def _do():
        st, body = qdrant.delete_collection(name)
        if st not in (200, 201, 202, 204):
            raise RuntimeError(f"delete failed: {body}")
        recreated = False
        if meta.get("dim"):
            s2, b2 = qdrant.create_collection(
                name, int(meta["dim"]), meta.get("distance") or "Cosine")
            recreated = s2 in (200, 201)
        return recreated

    try:
        recreated = await run_in_threadpool(_do)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"delete failed: {e}")
    return {"ok": True, "deleted": True, "recreated": recreated}


@router.post("/api/assistant/memory/ensure")
async def memory_ensure(request: Request):
    """Create this user's own memory collection (<login>-assistant-farm) the
    first time they open the Assistant, when Qdrant is available."""
    name = _user_collection(request)
    available, reason = _memory_state()
    if not available:
        return {"collection": name, "created": False, "available": False,
                "reason": reason}
    try:
        if name in qdrant.collections():
            return {"collection": name, "created": False, "available": True}
    except Exception:
        pass
    ctx = await run_in_threadpool(_context, request)
    emb = ctx.get("embedding") or []
    if not emb:
        return {"collection": name, "created": False, "available": True,
                "reason": "no embedding model available"}
    model = emb[0]
    try:
        vectors = await ingest.embed_texts(model, ["hello"],
                                           api_key=_req_key(request))
        dim = len(vectors[0]) if vectors and vectors[0] else 0
    except Exception as e:  # noqa: BLE001
        return {"collection": name, "created": False, "available": True,
                "reason": public_error(e, "embedding failed")}
    if not dim:
        return {"collection": name, "created": False, "available": True,
                "reason": "embedding model returned no vector"}
    st, body = qdrant.create_collection(name, dim, "Cosine")
    if st not in (200, 201):
        return {"collection": name, "created": False, "available": True,
                "reason": f"create failed: {body}"}
    addon_config.set_rag_collection_meta(name, {
        "dim": dim, "distance": "Cosine", "model": model, "count": 0})
    return {"collection": name, "created": True, "dim": dim, "available": True}


class DocumentIn(pydantic.BaseModel):
    collection: str
    doc_id: str




@router.get("/api/assistant/memory/dream/status")
@router.post("/api/assistant/memory/dream/reset")
async def memory_dream_reset(request: Request):
    from farm_addons.memory_dream import reset as _reset
    try:
        body = await request.json()
    except Exception:
        body = {}
    return await run_in_threadpool(
        _reset, _owner(request), bool((body or {}).get("snapshots", True)))


async def memory_dream_status(request: Request):
    from farm_addons.memory_dream import status as _dream_status
    return _dream_status(_owner(request))


@router.post("/api/assistant/memory/dream")
async def memory_dream_run(request: Request):
    from farm_addons.memory_dream import run as _dream_run
    try:
        body = await request.json()
    except Exception:
        body = {}
    force = bool((body or {}).get("force"))
    return await run_in_threadpool(_dream_run, _owner(request), None, force)

@router.post("/api/assistant/memory/document")
async def memory_document(k: DocumentIn, request: Request):
    """Reconstruct a full document from its stored chunks (by doc_id)."""
    _require_collection(request, k.collection)
    try:
        doc = await ingest.reconstruct(k.collection, k.doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not doc:
        raise HTTPException(404, "document not found")
    return doc


class ChiefDirectiveIn(pydantic.BaseModel):
    text: str
    title: str = ""


@router.get("/api/assistant/chief")
async def chief_status(request: Request):
    """Chief of Staff operating picture (board, agents, memory)."""
    import assistant_chief
    return assistant_chief.status(_owner(request))


@router.post("/api/assistant/chief/directive")
async def chief_directive(k: ChiefDirectiveIn, request: Request):
    """Record a principal directive as private standing guidance."""
    import assistant_chief
    owner = _owner(request)
    out = assistant_chief.directive(owner, k.text, title=k.title)
    if out.startswith("[error]"):
        raise HTTPException(400, out)
    return {"ok": True, "message": out,
            "status": assistant_chief.status(owner)}


class DecisionAnswerIn(pydantic.BaseModel):
    choice: str = ""


class BrainSyncIn(pydantic.BaseModel):
    collection: str = ""
    model: str = ""
    scopes: list[str] | None = None
    limit: int = 2000


class BrainImportIn(pydantic.BaseModel):
    collection: str
    limit: int = 5000


class CodeIndexIn(pydantic.BaseModel):
    workspace: str
    collection: str = ""
    model: str = ""


class BudgetIn(pydantic.BaseModel):
    limit: int = 0
    model: str = ""


@router.get("/api/assistant/decisions")
async def decisions_list(request: Request):
    import assistant_decisions
    return {"decisions": assistant_decisions.list_open(_owner(request))}


@router.post("/api/assistant/decisions/{decision_id}")
async def decisions_answer(decision_id: str, k: DecisionAnswerIn,
                           request: Request):
    import assistant_decisions
    item = assistant_decisions.answer(_owner(request), decision_id,
                                      k.choice)
    if item is None:
        raise HTTPException(404, "decision not found or already closed")
    return {"ok": True, "decision": item}


@router.get("/api/assistant/brain")
async def brain_status(request: Request):
    from farm_addons import memory_brain
    import assistant_budget
    import assistant_decisions
    import assistant_learning
    owner = _owner(request)
    settings = _load_settings(owner, _store_key(request))
    rerank_dir = ""
    try:
        from farm_addons import rerank as rerank_mod
        rerank_mode = "onnx" if rerank_mod.available() else "lexical"
        rerank_dir = rerank_mod.model_dir()
    except Exception:  # noqa: BLE001
        rerank_mode = "lexical"
    try:
        from farm_addons import memory_extract
        extraction = memory_extract.status(owner)
    except Exception:  # noqa: BLE001
        extraction = {}
    extraction["model"] = str(settings.get("extract_model")
                              or _effective_chat_model(
                                  owner, _store_key(request), settings) or "")
    try:
        rec = access.current_key_record() or {}
        allowed = rec.get("memory_scopes")
        admin = bool(rec.get("admin")) or bool(access.is_admin(None))
    except Exception:  # noqa: BLE001
        allowed = None
        admin = False
    base = ["private:" + owner, "org:" + owner]
    scopes = [s for s in base if _scope_allowed(s, allowed)]
    try:
        prof = _agent_profile(
            owner, _store_key(request),
            str(settings.get("agent_profile") or ""),
            include_team=True) or {}
        mp = prof.get("memory") or {}
    except Exception:
        prof, mp = {}, {}
    return {"memory": memory_brain.stats(owner),
            "budget": assistant_budget.usage(owner),
            "decisions": assistant_decisions.list_open(owner),
            "learning": assistant_learning.auto_scan(owner)[:20],
            "scopes": scopes,
            "memory_profile": {
                "id": str(prof.get("id") or ""),
                "name": str(prof.get("name") or ""),
                "style": str(prof.get("style") or ""),
                "mode": str(mp.get("mode") or "shared"),
                "collection": str(mp.get("collection") or ""),
                "scope": str(mp.get("scope") or ""),
                "read": list(mp.get("read") or []),
                "write": list(mp.get("write") or []),
                "obsidian_folder": str(mp.get("obsidian_folder") or ""),
            },
            "collection": str(settings.get("collection") or ""),
            "embedding_model": str(settings.get("embedding_model") or ""),
            "retrieval": {"graph": bool(settings.get("memory_graph")),
                          "rerank": bool(settings.get("memory_rerank")),
                          "rerank_mode": rerank_mode,
                          "rerank_dir": rerank_dir,
                          "can_download": admin},
            "extraction": extraction,
            "metrics": memory_metrics.snapshot(owner)}


@router.get("/api/assistant/brain/metrics")
async def brain_metrics(request: Request):
    """Live save/recall reliability and latency for this identity."""
    return memory_metrics.snapshot(_owner(request))


_AUTO_INDEX_LAST: dict = {}


def _maybe_auto_reindex(owner: str, key: str, chat_id: str, name: str) -> None:
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return
    try:
        if not _setting_bool(_load_settings(owner, key).get("auto_reindex")):
            return
    except Exception:
        return
    ws = _repo_workspace(owner, key, chat_id)
    if not ws or not os.path.exists(os.path.join(ws, ".git")):
        return
    now = time.time()
    k = (owner, chat_id)
    if now - float(_AUTO_INDEX_LAST.get(k) or 0) < 30:
        return
    _AUTO_INDEX_LAST[k] = now
    try:
        asyncio.create_task(_auto_reindex(owner, key, ws))
    except Exception:
        pass


async def _auto_reindex(owner: str, key: str, ws: str) -> None:
    try:
        st = _load_settings(owner, key)
        model = str(st.get("embedding_model") or "").strip()
        if not model:
            return
        from farm_addons import memory_code
        res = await memory_code.index_codebase(owner, ws, "", model)
        _alog("auto_reindex ws=%s files=%s", ws,
              (res.get("code_index") or {}).get("files"))
    except Exception as e:  # noqa: BLE001
        _alog("auto_reindex_failed ws=%s error=%s", ws, str(e)[:300],
              level=logging.WARNING)


def _safe_repo_path(path: str) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    if p.startswith(("/", "\\")) or ".." in p.replace("\\", "/").split("/"):
        raise HTTPException(400, "path must stay inside the workspace")
    return p


def _repo_workspace(owner: str, key: str, chat_id: str) -> str:
    try:
        chat = _find_chat(_read_store(owner, key), chat_id) if chat_id else {}
    except Exception:
        chat = {}
    return str((chat or {}).get("workspace") or "").strip()


def _git_run(ws: str, args: list) -> dict:
    try:
        r = subprocess.run(["git", "-C", ws] + args, capture_output=True,
                           text=True, timeout=25)
        return {"ok": r.returncode == 0,
                "output": (r.stdout or r.stderr or "")[:40000]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": "git failed: " + str(e)[:300]}


@router.get("/api/assistant/repo/status")
async def repo_status(request: Request, chat_id: str = ""):
    owner = _owner(request)
    key = _store_key(request)
    ws = _repo_workspace(owner, key, chat_id)
    if ws and os.path.isdir(ws):
        data = await run_in_threadpool(
            _git_run, ws, ["status", "--porcelain=v1", "--branch"])
        return {"backend": "farm", "workspace": ws, **data}
    if (_terminal_target(owner, key) == "companion"
            and companion_harness.connected(owner)):
        return await _desktop_read_job(request, "vcs_status", {})
    raise HTTPException(400, "no workspace set for this chat — use Browse → Use this folder")


@router.get("/api/assistant/repo/diff")
async def repo_diff(request: Request, chat_id: str = "", path: str = "",
                    staged: bool = False):
    path = _safe_repo_path(path)
    owner = _owner(request)
    key = _store_key(request)
    ws = _repo_workspace(owner, key, chat_id)
    if ws and os.path.isdir(ws):
        args = ["diff"]
        if staged:
            args.append("--staged")
        if path:
            args += ["--", path]
        data = await run_in_threadpool(_git_run, ws, args)
        return {"backend": "farm", "workspace": ws, **data}
    if (_terminal_target(owner, key) == "companion"
            and companion_harness.connected(owner)):
        return await _desktop_read_job(
            request, "vcs_diff", {"path": path, "staged": staged})
    raise HTTPException(400, "no workspace for this chat")


class RepoIndexIn(pydantic.BaseModel):
    chat_id: str = ""
    collection: str = ""


@router.post("/api/assistant/repo/index")
async def repo_index(k: RepoIndexIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    ws = _repo_workspace(owner, key, k.chat_id)
    if not ws or not os.path.isdir(ws):
        if _terminal_target(owner, key) == "sandbox":
            raise HTTPException(400, "Open Terminal's filesystem isn't on the farm; "
                                "switch to Farm native or a companion to index a repo")
        raise HTTPException(400, "no workspace set for this chat — use Browse → Use this folder")
    settings = _load_settings(owner, key)
    model = str(settings.get("embedding_model") or "").strip()
    if not model:
        raise HTTPException(400, "set an embedding model first")
    from farm_addons import memory_code
    try:
        if not _may_index_into(request, str(k.collection or "")):
            raise HTTPException(403, "that collection is not yours")
        res = await memory_code.index_codebase(
            owner, ws, str(k.collection or ""), model,
            auto=_setting_bool(settings.get("auto_reindex")),
            api_key=_req_key(request))
        _alog("repo_index_ok owner=%s ws=%s files=%s", owner, ws,
              (res.get("code_index") or {}).get("files"))
        return res
    except ValueError as e:
        _alog("repo_index_rejected owner=%s ws=%s model=%s error=%s",
              owner, ws, model, str(e)[:300], level=logging.WARNING)
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        _alog("repo_index_failed owner=%s ws=%s error=%s", owner, ws,
              str(e)[:300], level=logging.WARNING)
        raise HTTPException(502, f"code index failed: {e}")


class RepoAutoIn(pydantic.BaseModel):
    enabled: bool = False
    chat_id: str = ""


@router.post("/api/assistant/repo/auto")
async def repo_auto(k: RepoAutoIn, request: Request):
    owner = _owner(request)
    key = _store_key(request)
    from farm_addons import memory_code
    _save_settings(owner, {"auto_reindex": bool(k.enabled)}, key)
    if not k.enabled:
        memory_code.set_auto(owner, False)
        try:
            import secrets_vault
            secrets_vault.set_auto_index_key(owner, "")
        except Exception:
            pass
        return {"ok": True, "enabled": False}
    try:
        import secrets_vault
        _k = _req_key(request)
        if _k:
            secrets_vault.set_auto_index_key(owner, _k)
    except Exception:
        pass
    ws = _repo_workspace(owner, key, k.chat_id)
    if not ws or not os.path.exists(os.path.join(ws, ".git")):
        raise HTTPException(400, "no git workspace for this chat")
    ent = memory_code.active(owner)
    same = bool(ent) and os.path.realpath(str(ent.get("root") or "")) == os.path.realpath(ws)
    if same:
        memory_code.set_auto(owner, True)
        return {"ok": True, "enabled": True, "indexed": False}
    settings = _load_settings(owner, key)
    model = str(settings.get("embedding_model") or "").strip()
    if not model:
        raise HTTPException(400, "set an embedding model first")
    await memory_code.index_codebase(owner, ws, "", model, auto=True,
                                     api_key=_req_key(request))
    return {"ok": True, "enabled": True, "indexed": True}


_BROWSE_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv",
                "dist", "build", ".next", "target"}


_SANDBOX_BROWSE = r"""
import os,base64,json
p=base64.b64decode(os.environ.get("FARM_BROWSE_PATH","")).decode() or "."
p=os.path.abspath(os.path.expanduser(p))
if os.path.isdir(p):
    items=[]
    try:
        names=sorted(os.listdir(p))
    except Exception as e:
        print(json.dumps({"error":str(e)})); raise SystemExit
    for n in names[:500]:
        f=os.path.join(p,n)
        try: st=os.stat(f)
        except Exception: continue
        items.append({"name":n,"path":f,"abs":f,
                      "type":"dir" if os.path.isdir(f) else "file",
                      "size":st.st_size})
    out={"type":"dir","abs":p,"entries":items}
elif os.path.isfile(p):
    try:
        size=os.path.getsize(p)
        data=open(p,"rb").read(200000)
        try: text=data.decode("utf-8")
        except Exception: text=data.decode("latin-1")
        out={"type":"file","abs":p,"size":size,"content":text}
    except Exception as e:
        out={"error":str(e)}
else:
    out={"error":"not found"}
print(json.dumps(out))
"""


async def _sandbox_repo_files(user: str, path: str) -> dict:
    import base64 as _b64
    from farm_addons import terminal
    p = _b64.b64encode(str(path or ".").encode()).decode()
    cmd = "FARM_BROWSE_PATH=" + p + " python3 -c '" + _SANDBOX_BROWSE + "'"
    res = await run_in_threadpool(
        terminal.exec_command, user, cmd, "", "assistant", 30)
    r = res.get("result") if isinstance(res, dict) else {}
    lines = []
    if isinstance(r, dict):
        for item in (r.get("output") or []):
            if isinstance(item, dict):
                lines.append(str(item.get("data") or item.get("text") or ""))
            else:
                lines.append(str(item))
    body = "".join(lines)
    data = {}
    for line in reversed(body.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except Exception:
                continue
    if not data:
        raise HTTPException(400, "Open Terminal is unavailable or returned no listing")
    if data.get("error"):
        raise HTTPException(400, str(data["error"]))
    data.setdefault("workspace", "")
    data["workspace_set"] = False
    data["backend"] = "sandbox"
    return data


@router.get("/api/assistant/repo/files")
async def repo_files(request: Request, chat_id: str = "", path: str = ""):
    owner = _owner(request)
    key = _store_key(request)
    ws = _repo_workspace(owner, key, chat_id)
    tgt = _terminal_target(owner, key)
    if tgt == "companion":
        raise HTTPException(400, "the companion workspace uses the desktop browser")
    if tgt == "sandbox":
        return await _sandbox_repo_files(_login_name(request), path)
    if tgt == "farm" and not _control_identity():
        raise HTTPException(403, "farm workspace browsing requires farm-native admin")
    workspace_set = bool(ws and os.path.isdir(ws))
    if not workspace_set:
        # No chat workspace yet: let farm-native/admin pick one. Start at the
        # service user's home (or /) instead of refusing to open the browser.
        ws = os.path.expanduser("~")
        if not os.path.isdir(ws):
            ws = "/"
    rel = _safe_repo_path(path)
    root = os.path.realpath(ws)
    try:
        target = under(root, rel)
    except ValueError:
        raise HTTPException(400, "path must stay inside the workspace") from None
    if os.path.isdir(target):
        entries = []
        try:
            names = sorted(os.listdir(target))
        except OSError as e:
            raise HTTPException(400, f"cannot list folder: {e}")
        for name in names:
            if name in _BROWSE_SKIP:
                continue
            full = os.path.join(target, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            is_dir = os.path.isdir(full)
            entries.append({
                "name": name,
                "path": os.path.relpath(full, root).replace(os.sep, "/"),
                "abs": full,
                "type": "dir" if is_dir else "file",
                "git": bool(is_dir and os.path.exists(
                    os.path.join(full, ".git"))),
                "size": int(st.st_size), "mtime": st.st_mtime})
            if len(entries) >= 500:
                break
        entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return {"workspace": root, "workspace_set": workspace_set,
                "path": rel, "abs": target, "type": "dir",
                "git": os.path.exists(os.path.join(target, ".git")),
                "entries": entries}
    if os.path.isfile(target):
        try:
            size = os.path.getsize(target)
            with open(target, "rb") as f:
                raw = f.read(200_000)
        except OSError as e:
            raise HTTPException(400, f"cannot read file: {e}")
        return {"workspace": root, "workspace_set": workspace_set,
                "path": rel, "abs": target, "type": "file", "size": size,
                "content": raw.decode("utf-8", "replace")}
    raise HTTPException(404, "path not found")


@router.get("/api/assistant/repo/index/status")
async def repo_index_status(request: Request, chat_id: str = ""):
    owner = _owner(request)
    key = _store_key(request)
    from farm_addons import memory_code
    try:
        active = memory_code.active(owner) or {}
    except Exception:
        active = {}
    ws = _repo_workspace(owner, key, chat_id)
    return {"active": active, "workspace": ws,
            "workspace_ok": bool(ws and os.path.isdir(ws)),
            "target": _terminal_target(owner, key)}


@router.get("/api/assistant/turns/{chat_id}")
async def get_turn(chat_id: str, request: Request):
    owner = _owner(request)
    data = _load_turn(owner, chat_id)
    if not data:
        return {"resumable": False}
    age = time.time() - float(data.get("updated") or 0)
    status = str(data.get("status") or "done")
    if status == "running" and age > 180:
        status = "interrupted"
    return {"resumable": status in ("running", "interrupted"),
            "status": status, "model": data.get("model") or "",
            "updated": data.get("updated"), "age_s": age,
            "messages": len(data.get("convo") or [])}


@router.post("/api/assistant/turns/{chat_id}/resume")
async def resume_turn(chat_id: str, request: Request):
    owner = _owner(request)
    data = _load_turn(owner, chat_id)
    if not data:
        raise HTTPException(404, "no saved turn for this chat")
    if str(data.get("status") or "") == "done":
        raise HTTPException(400, "that turn already finished")
    convo = data.get("convo") or []
    transcript = _convo_transcript(convo)
    if not transcript.strip():
        raise HTTPException(400, "saved turn has no transcript")
    prompt = ("Continue the interrupted Harness turn from this transcript. "
              "Do not repeat completed tool calls; pick up where it stopped."
              "\n\n" + transcript)
    c = ChatIn(model=str(data.get("model") or ""), chat_id=chat_id,
               messages=[Msg(role="user", content=prompt)])
    _journal_turn(owner, chat_id, c.model, convo, "running")
    return await _assistant_chat_impl(c, request)


@router.post("/api/assistant/brain/code/index")
async def brain_code_index(k: CodeIndexIn, request: Request):
    """Index an explicit farm-host git workspace into the code lane."""
    owner = _owner(request)
    workspace = str(k.workspace or "").strip()
    if not workspace:
        raise HTTPException(400, "workspace is required")
    # a farm-host folder: same rule as browsing one (farm-native admin), and
    # it must sit in the home, data or model-store folders
    if not _control_identity():
        raise HTTPException(403, "indexing a farm-host folder requires farm-native admin")
    try:
        workspace = within(workspace, local_import_roots())
    except ValueError:
        raise HTTPException(400, "workspace must be inside your home, the farm data folder or a model store") from None
    settings = _load_settings(owner, _store_key(request))
    model = str(k.model or settings.get("embedding_model") or "").strip()
    if not model:
        raise HTTPException(400, "an embedding model is required")
    from farm_addons import memory_code
    try:
        if not _may_index_into(request, str(k.collection or "")):
            raise HTTPException(403, "that collection is not yours")
        return await memory_code.index_codebase(
            owner, workspace, str(k.collection or ""), model,
            api_key=_req_key(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"code index failed: {e}")


@router.post("/api/assistant/brain/sync")
async def brain_sync(k: BrainSyncIn, request: Request):
    raise HTTPException(410, "brain→Qdrant sync is disabled: "
                        "Qdrant is for code and uploaded documents only")
    from farm_addons import memory_backends
    owner = _owner(request)
    settings = _load_settings(owner, _store_key(request))
    model = k.model or str(settings.get("embedding_model") or "")
    collection = k.collection or str(settings.get("collection") or "")
    if not model:
        raise HTTPException(400, "embedding model required")
    return await memory_backends.qdrant_sync(
        owner, collection=collection, model=model, scopes=k.scopes,
        limit=k.limit)


class RerankDownloadIn(pydantic.BaseModel):
    force: bool = False


@router.post("/api/assistant/brain/rerank/download")
async def rerank_download(request: Request, k: RerankDownloadIn | None = None):
    """Admin: download the optional ONNX cross-encoder into the model dir."""
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "")
    rec = access.key_record(tok) if tok else None
    admin = (bool((rec or {}).get("admin")) or bool(access.is_admin(None))
             or bool(access.first_run()))
    if not admin:
        raise HTTPException(403, "admin only")
    from farm_addons import rerank
    try:
        return await rerank.download(force=bool(k and k.force))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:300])


@router.post("/api/assistant/brain/extract")
async def brain_extract(request: Request):
    """Run the background fact extractor now (episodes -> structured facts)."""
    from farm_addons import memory_extract
    owner = _owner(request)
    started = time.monotonic()
    result = await run_in_threadpool(memory_extract.extract, owner, force=True)
    memory_metrics.record_extract(
        owner, ok=not bool(result.get("error")),
        facts=int(result.get("facts") or 0),
        skipped=bool(result.get("skipped")), error=bool(result.get("error")),
        ms=(time.monotonic() - started) * 1000.0)
    return result


@router.post("/api/assistant/brain/import")
async def brain_import(k: BrainImportIn, request: Request):
    raise HTTPException(410, "brain→Qdrant sync is disabled: "
                        "Qdrant is for code and uploaded documents only")
    from farm_addons import memory_backends
    owner = _owner(request)
    if not k.collection.strip():
        raise HTTPException(400, "collection required")
    return memory_backends.qdrant_import(owner, collection=k.collection,
                                         limit=k.limit)


@router.post("/api/assistant/budget")
async def budget_set(k: BudgetIn, request: Request):
    import assistant_budget
    owner = _owner(request)
    limit = assistant_budget.set_limit(owner, k.limit, model=k.model or None)
    return {"ok": True, "budget": assistant_budget.usage(owner),
            "limit": limit}


@router.get("/api/assistant/brain/points3d")
async def brain_points3d(request: Request, max: int = 2000):
    """File-brain records as 3D nodes for the Memory Visualize layer."""
    from farm_addons import memory_backends
    return memory_backends.brain_points(_owner(request), limit=max)


@router.get("/api/assistant/brain/record")
async def brain_record(request: Request, id: str):
    """Full record for one Memory Visualize brain node (core block or episode)."""
    from farm_addons import memory_brain
    owner = _owner(request)
    rid = str(id or "")
    try:
        from farm_addons import activity
        if rid:
            activity.record("brain", [rid], "GET")
            activity.bump_data()
    except Exception:
        pass
    if rid.startswith("core:"):
        label = rid[5:]
        text = memory_brain.core_get(owner, label)
        if not text.strip():
            raise HTTPException(404, "record not found")
        return {"id": rid, "kind": "core", "scope": "core", "origin": "owner",
                "text": text}
    for rec in memory_brain.active_records(owner):
        if str(rec.get("id")) == rid:
            return rec
    for rec in memory_brain.iter_records(owner):
        if str(rec.get("id")) == rid:
            return rec
    raise HTTPException(404, "record not found")


@router.get("/api/assistant/learning")
async def learning_list(request: Request):
    import assistant_learning
    return {"candidates": assistant_learning.auto_scan(_owner(request))}


@router.post("/api/assistant/learning/propose")
async def learning_propose(request: Request):
    import assistant_learning
    return {"candidates": assistant_learning.propose(_owner(request))}


@router.post("/api/assistant/learning/{candidate_id}/dismiss")
async def learning_dismiss(candidate_id: str, request: Request):
    import assistant_learning
    if not assistant_learning.dismiss(_owner(request), candidate_id):
        raise HTTPException(404, "candidate not found or already closed")
    return {"ok": True}


@router.post("/api/assistant/learning/{candidate_id}/promote")
async def learning_promote(candidate_id: str, request: Request):
    import assistant_learning
    out = assistant_learning.promote(_owner(request), candidate_id,
                                     model_eval=True)
    if not out.get("ok"):
        raise HTTPException(400, str(out.get("reason") or "promotion failed"))
    return out
