"""Harness backend registry and routing core.

Pure module: no FastAPI, no I/O. It normalizes the ``harness_backends`` block
of ``config/settings.yaml``, flattens the backend instances advertised by
connected companion hosts, and decides whether a pinned backend can start.

Security/anti-ban invariants (see ``docs/harness-backends.md``):
- Instances never carry secrets. Only the advertised, non-sensitive fields
  are copied out of a host's ``backends`` list.
- Routing never shares, centralizes, or relays credentials. We only pick the
  instance that a host already advertises.
- There is no silent fallback: a pinned definition that cannot start refuses
  instead of substituting another definition or the native farm loop.
"""
from __future__ import annotations

import copy

FARM_ID = "farm"

FARM_DEFINITION = {
    "id": FARM_ID,
    "label": "Farm",
    "driver": "native",
    "enabled": True,
    "experimental": False,
    "command": [],
    "install_hint": "",
    "capabilities": {
        "models": True,
        "reasoning": True,
        "compaction": True,
        "mcp": True,
        "resume": True,
        "steering": False,
    },
    "permission_modes": ["supervised", "full_access"],
}

DEFAULT_SETTINGS = {
    "default": FARM_ID,
    "definitions": {
        FARM_ID: FARM_DEFINITION,
        # External ACP harnesses. Detection and status are always shown;
        # starting them still requires a connected host that advertises the
        # definition and the caller being granted it. We never ship credentials.
        "claude-code": {
            "label": "Claude Code",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["claude-agent-acp"],
            "install_hint": "npm i -g @agentclientprotocol/claude-agent-acp",
            "login_hint": "claude",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True, "steering": False},
            "permission_modes": ["supervised", "full_access"],
        },
        "codex": {
            "label": "Codex",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["codex-acp"],
            "install_hint": "npm i -g @agentclientprotocol/codex-acp",
            "login_hint": "codex login",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
        "cursor": {
            "label": "Cursor",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["agent", "acp"],
            "install_hint": "install Cursor CLI (https://cursor.com/cli)",
            "login_hint": "agent login  # or: cursor-agent login",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
        "kiro": {
            "label": "Kiro",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["kiro-cli", "acp", "--agent-engine", "v3", "--auth-method", "cli", "--workspace-trust", "trusted"],
            "install_hint": "install Kiro CLI (https://kiro.dev/docs/cli/)",
            "login_hint": "kiro-cli login",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
        "copilot": {
            "label": "GitHub Copilot",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["copilot", "--acp", "--stdio"],
            "install_hint": "npm i -g @github/copilot",
            "login_hint": "copilot",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
        "antigravity": {
            "label": "Antigravity",
            "driver": "acp",
            "enabled": True,
            "experimental": True,
            "command": ["agy", "acp"],
            "install_hint": "install Antigravity CLI (https://antigravity.google/docs/install)",
            "login_hint": "agy acp --login",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
        "opencode": {
            "label": "OpenCode",
            "driver": "acp",
            "enabled": False,
            "experimental": True,
            "command": ["opencode", "acp"],
            "install_hint": "install OpenCode on the host",
            "capabilities": {"models": True, "reasoning": True,
                             "compaction": True, "mcp": True,
                             "resume": True},
            "permission_modes": ["supervised", "full_access"],
        },
    },
}

_STRING_FIELDS = ("label", "driver", "install_hint", "login_hint")
_BOOL_FIELDS = ("enabled", "experimental")


def _as_str(value, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _as_str_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item) for item in value if str(item).strip()]


def _normalize_definition(def_id: str, raw: dict, *, farm: bool = False) -> dict:
    ent = copy.deepcopy(raw)
    ent["id"] = def_id
    for field in _STRING_FIELDS:
        ent[field] = _as_str(ent.get(field))
    for field in _BOOL_FIELDS:
        # A well-formed definition is enabled unless explicitly disabled.
        ent[field] = bool(ent.get(field, field == "enabled"))
    caps = ent.get("capabilities")
    ent["capabilities"] = dict(caps) if isinstance(caps, dict) else {}
    ent["command"] = _as_str_list(ent.get("command"))
    ent["permission_modes"] = _as_str_list(ent.get("permission_modes"))
    if not ent["label"]:
        ent["label"] = def_id
    if farm:
        ent["driver"] = "native"
        ent["enabled"] = True
    return ent


def _raw_block(settings) -> dict:
    """Return the ``harness_backends`` block, tolerating either a full
    settings dict or an already-extracted block."""
    if not isinstance(settings, dict):
        return {}
    raw = settings.get("harness_backends")
    if raw is None and "definitions" in settings and "default" in settings:
        raw = settings
    return raw if isinstance(raw, dict) else {}


def load_config(settings: dict) -> dict:
    """Normalize the harness backend configuration.

    Missing/malformed input degrades to the built-in native farm definition.
    ``farm`` is always present and enabled, and the returned default always
    points at an enabled definition (falling back to ``farm``).
    """
    raw = _raw_block(settings)
    raw_defs = raw.get("definitions")
    if not isinstance(raw_defs, dict):
        raw_defs = {}

    defs: dict[str, dict] = {
        FARM_ID: _normalize_definition(FARM_ID, FARM_DEFINITION, farm=True)
    }
    # Ship the known external definitions (disabled unless enabled below) so a
    # host that advertises them is recognized without hand-editing settings.
    for key, value in DEFAULT_SETTINGS["definitions"].items():
        if key == FARM_ID:
            continue
        defs[key] = _normalize_definition(key, value)
    for key, value in raw_defs.items():
        def_id = str(key).strip()
        if not def_id or not isinstance(value, dict):
            continue
        defs[def_id] = _normalize_definition(
            def_id, value, farm=(def_id == FARM_ID))

    default = raw.get("default")
    if (not isinstance(default, str) or default not in defs
            or not defs[default].get("enabled")):
        default = FARM_ID
    return {"default": default, "definitions": defs}


def definitions(settings: dict) -> dict:
    return load_config(settings)["definitions"]


def enabled_definitions(settings: dict) -> dict:
    return {def_id: ent for def_id, ent in definitions(settings).items()
            if ent.get("enabled")}


def _parse_grant(value) -> set[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return None
    out = {str(item).strip() for item in value if str(item).strip()}
    if "*" in out:
        return None
    return out


def granted(rec: dict | None, settings: dict) -> set[str] | None:
    """Backend grants for an access key record.

    ``None`` means every enabled definition is allowed; a set is an explicit
    allowlist (an empty set means none). The key's own ``harness_backends``
    field wins; otherwise harness_backends from its access groups are merged.
    """
    if not isinstance(rec, dict):
        return None
    if "harness_backends" in rec:
        return _parse_grant(rec.get("harness_backends"))

    groups = rec.get("groups")
    if isinstance(groups, str):
        groups = [groups]
    if not isinstance(groups, (list, tuple, set)):
        return None
    cfg = settings.get("access_groups") if isinstance(settings, dict) else None
    if not isinstance(cfg, dict):
        return None

    merged: set[str] = set()
    found = False
    for group_id in groups:
        group = cfg.get(str(group_id).strip())
        if not isinstance(group, dict) or "harness_backends" not in group:
            continue
        found = True
        parsed = _parse_grant(group.get("harness_backends"))
        if parsed is None:
            return None
        merged.update(parsed)
    return merged if found else None


def default_definition(rec: dict | None, settings: dict) -> str:
    cfg = load_config(settings)
    allowed = granted(rec, settings)
    if isinstance(rec, dict):
        candidate = rec.get("harness_backend_default")
        if isinstance(candidate, str) and candidate.strip():
            candidate = candidate.strip()
            if (candidate in cfg["definitions"]
                    and cfg["definitions"][candidate].get("enabled")
                    and (allowed is None or candidate in allowed)):
                return candidate
    return cfg["default"]


def _instance(harness: dict, backend: dict) -> dict | None:
    if not isinstance(backend, dict):
        return None
    def_id = _as_str(backend.get("definition") or backend.get("id")).strip()
    if not def_id:
        return None
    harness_id = _as_str(harness.get("id")).strip()
    harness_name = _as_str(harness.get("name") or harness_id)
    harness_platform = _as_str(harness.get("platform"))
    caps = backend.get("capabilities")
    return {
        "definition": def_id,
        "version": _as_str(backend.get("version")),
        "auth": _as_str(backend.get("auth")),
        "account": _as_str(backend.get("account")),
        "capabilities": dict(caps) if isinstance(caps, dict) else {},
        "harness_id": harness_id,
        "harness_name": harness_name,
        "connected": bool(harness.get("connected")),
        "platform": _as_str(backend.get("platform") or harness_platform),
    }


def instances(harnesses: list[dict]) -> list[dict]:
    """Flatten every host's advertised ``backends`` into secret-free rows."""
    out: list[dict] = []
    if not isinstance(harnesses, (list, tuple)):
        return out
    for harness in harnesses:
        if not isinstance(harness, dict):
            continue
        backends = harness.get("backends")
        if not isinstance(backends, (list, tuple)):
            continue
        for backend in backends:
            row = _instance(harness, backend)
            if row is not None:
                out.append(row)
    return out


def candidates(definition: str, harnesses: list[dict],
               *, prefer_harness: str = "") -> list[dict]:
    """Connected, authenticated instances advertising ``definition``.

    ``prefer_harness`` (when it matches) is ordered first; the rest keep their
    original order. Never mixes in another definition.
    """
    prefer = _as_str(prefer_harness).strip()
    ready = [inst for inst in instances(harnesses)
             if inst["definition"] == definition
             and inst["connected"]
             and inst["auth"] in ("signed_in", "unknown")]
    if prefer:
        ready.sort(key=lambda inst: 0 if inst["harness_id"] == prefer else 1)
    return ready


def refusal(code: str, *, definition: str = "", harness_id: str = "",
            detail: str = "") -> dict:
    out = {"ok": False, "code": _as_str(code)}
    if definition:
        out["definition"] = definition
    if harness_id:
        out["harness_id"] = harness_id
    if detail:
        out["detail"] = detail
    return out


def _resolve_refusal(code: str, definition: str, *, harness_id: str = "",
                     detail: str = "") -> dict:
    out = refusal(code, definition=definition, harness_id=harness_id,
                  detail=detail)
    out["instance"] = None
    return out


def _farm_instance(cfg: dict) -> dict:
    farm = cfg["definitions"].get(FARM_ID) or FARM_DEFINITION
    return {
        "definition": FARM_ID,
        "version": _as_str(farm.get("version")),
        "auth": "signed_in",
        "account": "",
        "capabilities": dict(farm.get("capabilities") or {}),
        "harness_id": "",
        "harness_name": "Farm",
        "connected": True,
        "platform": "native",
    }


def resolve(definition: str, harnesses: list[dict], *, rec: dict | None = None,
            settings: dict, prefer_harness: str = "") -> dict:
    """Pick the instance for ``definition`` or refuse without falling back."""
    def_id = _as_str(definition).strip()
    cfg = load_config(settings)

    if def_id == FARM_ID:
        return {"ok": True, "definition": FARM_ID,
                "instance": _farm_instance(cfg), "code": ""}

    ent = cfg["definitions"].get(def_id)
    if ent is None or not ent.get("enabled"):
        return _resolve_refusal(
            "backend_unavailable", def_id,
            detail="definition is unknown or disabled")

    allowed = granted(rec, settings)
    if allowed is not None and def_id not in allowed:
        return _resolve_refusal("backend_not_granted", def_id)

    advertised = [inst for inst in instances(harnesses)
                  if inst["definition"] == def_id]
    if not advertised:
        return _resolve_refusal(
            "backend_unavailable", def_id,
            detail="no host advertises this backend")

    connected = [inst for inst in advertised if inst["connected"]]
    if not connected:
        return _resolve_refusal(
            "harness_offline", def_id,
            harness_id=_as_str(prefer_harness).strip())

    # "unknown" is the honest default: we never probe/login to learn auth
    # (anti-ban policy), so let the session start and let the agent report a
    # real auth failure. Explicit "signed_out" is refused up front.
    ready = [inst for inst in connected
             if inst["auth"] in ("signed_in", "unknown")]
    # Prefer hosts that look signed in; "unknown" is allowed but should not
    # shadow a host we can positively see is configured. This is how a fresh
    # or cleared install on one machine stops hijacking Claude turns.
    ready.sort(key=lambda i: 0 if i.get("auth") == "signed_in" else 1)
    if not ready:
        return _resolve_refusal(
            "backend_auth_required", def_id,
            harness_id=connected[0]["harness_id"])

    prefer = _as_str(prefer_harness).strip()
    chosen = ready[0]
    if prefer:
        for inst in ready:
            if inst["harness_id"] == prefer:
                chosen = inst
                break
    return {"ok": True, "definition": def_id, "instance": chosen, "code": ""}


def permission_modes(settings: dict, definition: str) -> list[str]:
    ent = definitions(settings).get(_as_str(definition).strip())
    if not isinstance(ent, dict):
        return []
    return list(_as_str_list(ent.get("permission_modes")))


def required_capabilities_ok(instance: dict, required: list[str]) -> bool:
    if not required:
        return True
    if not isinstance(instance, dict):
        return False
    caps = instance.get("capabilities")
    if not isinstance(caps, dict):
        return False
    return all(bool(caps.get(_as_str(cap).strip())) for cap in required)
