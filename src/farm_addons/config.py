"""Farm Addons config: single source of truth for MCP servers.

State lives in ``<data_dir>/config/farm_addons/addons.yaml`` (git-ignored,
mode 0600). Secrets (server env values) are Fernet-encrypted via
``secrets_vault`` and stored as ``enc:`` strings, never plaintext.
"""
import os
import threading

import yaml

import settings_persister
import secrets_vault
from runtime_paths import data_dir

_LOCK = threading.RLock()
_FILENAME = "addons.yaml"
_ENC_PREFIX = "enc:"


def config_dir() -> str:
    override = os.environ.get("FARM_ADDONS_CONFIG_DIR")
    if override:
        return override
    return os.path.join(data_dir(), "config", "farm_addons")


def config_path() -> str:
    return os.path.join(config_dir(), _FILENAME)


def skills_dir() -> str:
    """Legacy default location (kept for migration/compat)."""
    override = os.environ.get("FARM_ADDONS_SKILLS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.join(config_dir(), "skills")


def app_root() -> str:
    return os.path.realpath(data_dir())


def _default_skills_dir() -> str:
    """Default central skills store: ``.skills`` in the app directory."""
    return os.path.join(data_dir(), ".skills")


def _settings_path() -> str:
    return os.environ.get("FARM_SETTINGS_FILE") or os.path.join(
        data_dir(), "config", "settings.yaml")


def settings_skills_dir() -> str:
    try:
        with open(_settings_path(), "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return str(data.get("skills_dir") or "").strip()
    except Exception:
        return ""


def _normalize_path(p: str) -> str:
    p = os.path.expanduser(str(p or "").strip())
    if not p:
        return ""
    # Windows UNC (\server\share) on POSIX: normalize to //server/share;
    # the share still has to be mounted by the OS for this to resolve.
    if os.name != "nt" and p.startswith("\\"):
        p = "//" + p.lstrip("\\").replace("\\", "/")
    return p


def skills_store_dir() -> str:
    """Where skills live: env -> Settings ``skills_dir`` -> ``.skills``."""
    override = os.environ.get("FARM_ADDONS_SKILLS_DIR")
    if override:
        return _normalize_path(override)
    configured = settings_skills_dir()
    if configured:
        return _normalize_path(configured)
    return _default_skills_dir()


def logs_dir() -> str:
    override = os.environ.get("FARM_ADDONS_LOG_DIR")
    if override:
        return override
    return os.path.join(data_dir(), "generated", "farm_addons")


def defaults() -> dict:
    return {
        "endpoint": {
            "allowed_hosts": [],
            "allowed_origins": [],
            "default_policy": "legacy_all",
        },
        "mcp": {"servers": []},
        "skills": {
            "dir": _default_skills_dir(),
            "sources": [],
            "index_collection": "farm_addons_skills",
        },
        "rag": {
            "qdrant_url": "http://127.0.0.1:6333",
            "embed_model": "",
            "embed_dim": 0,
            "collections": [],
        },
        "updates": {"enabled": True, "interval_hours": 24},
    }


def _write_defaults(path: str) -> None:
    data = defaults()
    settings_persister.dump_yaml_preserving(data, path)
    try:
        settings_persister.ensure_private(path)
    except Exception:
        pass


def ensure_layout() -> None:
    for d in (
        config_dir(),
        skills_dir(),
        logs_dir(),
        os.path.join(logs_dir(), "mcp"),
    ):
        os.makedirs(d, exist_ok=True)
    p = config_path()
    if not os.path.exists(p):
        _write_defaults(p)
    else:
        try:
            settings_persister.ensure_private(p)
        except Exception:
            pass


def _fill_defaults(data) -> None:
    base = defaults()
    for key, val in base.items():
        if key not in data or data.get(key) is None:
            data[key] = val
            continue
        if isinstance(val, dict):
            for k2, v2 in val.items():
                if k2 not in data[key] or data[key].get(k2) is None:
                    data[key][k2] = v2
    # list/normalisation guards
    mcp = data.get("mcp")
    if not isinstance(mcp, dict):
        data["mcp"] = {"servers": []}
    if not isinstance(data["mcp"].get("servers"), list):
        data["mcp"]["servers"] = []
    for key in ("allowed_hosts", "allowed_origins"):
        ep = data.get("endpoint") or {}
        if not isinstance(ep.get(key), list):
            ep[key] = []
        data["endpoint"] = ep


def load() -> dict:
    p = config_path()
    if not os.path.exists(p):
        return defaults()
    with _LOCK:
        data = settings_persister.load_yaml_preserving(p)
    if not isinstance(data, dict):
        data = {}
    _fill_defaults(data)
    return data


def save(data) -> None:
    ensure_layout()
    with _LOCK:
        settings_persister.dump_yaml_preserving(data, config_path())
        try:
            settings_persister.ensure_private(config_path())
        except Exception:
            pass


# ---------------- secrets ----------------
def encrypt_secret(value: str) -> str:
    if value is None:
        return ""
    return _ENC_PREFIX + secrets_vault.encrypt_value(str(value))


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    raw = value[len(_ENC_PREFIX):] if value.startswith(_ENC_PREFIX) else value
    try:
        return secrets_vault.decrypt_value(raw)
    except Exception:
        return ""


# ---------------- servers ----------------
def servers() -> list:
    return list(load()["mcp"]["servers"])


def get_server(server_id: str):
    for s in servers():
        if str(s.get("id")) == str(server_id):
            return s
    return None


def save_server(server: dict) -> dict:
    data = load()
    items = data["mcp"]["servers"]
    sid = str(server.get("id") or "")
    for i, s in enumerate(items):
        if str(s.get("id")) == sid:
            items[i] = server
            break
    else:
        items.append(server)
    save(data)
    return server


def delete_server(server_id: str) -> bool:
    data = load()
    items = data["mcp"]["servers"]
    new = [s for s in items if str(s.get("id")) != str(server_id)]
    if len(new) == len(items):
        return False
    data["mcp"]["servers"] = new
    save(data)
    return True


def public_server(server: dict) -> dict:
    """API-safe view: never echo secret values, only keys + an is-set flag."""
    out = {k: v for k, v in server.items() if k != "env_enc"}
    env = server.get("env_enc") or {}
    if isinstance(env, dict):
        out["env_keys"] = sorted(env.keys())
        out["env_set"] = {k: bool(v) for k, v in env.items()}
    else:
        out["env_keys"] = []
        out["env_set"] = {}
    return out


def server_env(server: dict) -> dict:
    """Decrypted env for spawning (values only, never logged)."""
    env = server.get("env_enc") or {}
    if not isinstance(env, dict):
        return {}
    return {k: decrypt_secret(v) for k, v in env.items() if v}
