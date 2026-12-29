"""Farm Addons config: single source of truth for MCP servers.

State lives in ``<data_dir>/config/farm_addons/addons.yaml`` (git-ignored,
mode 0600). Secrets (server env values) are Fernet-encrypted via
``secrets_vault`` and stored as ``enc:`` strings, never plaintext.
"""
import glob
import settings_store
import os
import re
import shutil
import subprocess
import threading
from urllib.parse import unquote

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


def _mount_table() -> dict:
    """source -> mountpoint for CIFS/SMB (Linux /proc/mounts, macOS mount)."""
    table = {}
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    table[parts[0].rstrip("/")] = parts[1]
    except Exception:
        pass
    if not table:
        try:
            out = subprocess.run(["mount"], capture_output=True, text=True,
                                 timeout=5).stdout
            for line in out.splitlines():
                m = re.match(r"(.+?) on (.+?) \(", line)
                if m:
                    table[m.group(1).rstrip("/")] = m.group(2)
        except Exception:
            pass
    return table


def _resolve_network(host: str, share: str, sub: str = "") -> str:
    """Map an SMB/UNC target to an existing mount; best-effort gio mount."""
    host = (host or "").split("@")[-1].lower()
    share = (share or "").strip("/")
    if not host or not share:
        return ""
    key = ("//" + host + "/" + share).lower()
    alt = (host + ":/" + share).lower()
    for src, mp in _mount_table().items():
        s = re.sub(r"^//[^/]+@", "//", src.rstrip("/")).lower()
        if s == key or s == alt:
            return os.path.join(mp, sub) if sub else mp
    if os.name != "nt" and shutil.which("gio"):
        try:
            subprocess.run(["gio", "mount", "smb://" + host + "/" + share],
                           capture_output=True, timeout=20)
        except Exception:
            pass
        pattern = ("/run/user/" + str(os.getuid()) +
                   "/gvfs/smb-share:server=" + host + ",share=" + share + "*")
        for d in glob.glob(pattern):
            return os.path.join(d, sub) if sub else d
    return ""


def _normalize_path(p: str) -> str:
    p = os.path.expanduser(str(p or "").strip())
    if not p:
        return ""
    m = re.match(r"(?:smb|cifs)://([^/]+)/([^/]+)(?:/(.*))?$", p)
    if m:
        host, share, sub = m.group(1), m.group(2), m.group(3) or ""
        if os.name == "nt":
            return "\\\\" + host + "\\" + share + (
                "\\" + sub.replace("/", "\\") if sub else "")
        resolved = _resolve_network(host, share, sub)
        return resolved or p
    if p.startswith("file://"):
        rest = unquote(p[7:])
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", rest):
            rest = rest[1:]
        return rest
    if os.name != "nt" and p.startswith("\\\\"):
        m2 = re.match(r"\\\\([^\\]+)\\([^\\]+)(?:\\(.*))?$", p)
        if m2:
            host, share, sub = m2.group(1), m2.group(2), m2.group(3) or ""
            resolved = _resolve_network(host, share, sub.replace("\\", "/"))
            if resolved:
                return resolved
            return ("//" + host + "/" + share +
                    ("/" + sub.replace("\\", "/") if sub else ""))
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
            # optional public address of /mcp (reverse proxy with a public
            # certificate); offered to clients first, its host is allowed
            "public_url": "",
            "default_policy": "legacy_all",
        },
        "mcp": {
            "servers": [],
            # "off" | "auto" | "bwrap" | "firejail" — opt-in stdio sandbox.
            "sandbox": "off",
            # extra environment variable names to pass to spawned servers
            # (on top of the always-safe base allowlist; never secrets).
            "env_allowlist": [],
            # require an explicit confirmed=true when installing from the
            # registry (defence against accidental/malicious installs).
            "require_confirm": False,
            # registry publisher allowlist (prefix match on registry name,
            # e.g. "io.github.microsoft"). Empty = no restriction.
            "allowed_publishers": [],
            # extra glob-ish tool name patterns treated as destructive, on
            # top of the upstream's destructiveHint annotations.
            "destructive_tools": [],
        },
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
            # per-collection ingest metadata: {name: {dim, distance, model,
            # count, updated}} so the dim guard can reject mismatched models.
            "collection_meta": {},
            "qdrant": {
                "container": "farm-qdrant",
                "image": "qdrant/qdrant:latest",
                "http_port": 6333,
                "grpc_port": 6334,
                "storage_dir": "",
                "restart": "unless-stopped",
                "bind_mode": "",
                "extra_args": [],
                "env": {},
            },
        },
        "terminals": {
            "open_terminal": {
                "container": "farm-open-terminal",
                "image": "ghcr.io/open-webui/open-terminal:latest",
                "port": 8100,
                "bind_host": "127.0.0.1",
                "storage_dir": "",
                "restart": "unless-stopped",
                "memory": "2g",
                "cpus": "1.0",
                "pids_limit": 256,
                "allowed_domains": [],
                "api_key_enc": "",
                "extra_args": [],
            },
        },
        "updates": {"enabled": True, "interval_hours": 24},
    }


def _write_defaults(path: str) -> None:
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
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
    # terminal provider nested defaults
    terms = data.get("terminals")
    if not isinstance(terms, dict):
        data["terminals"] = {"open_terminal": dict(
            base["terminals"]["open_terminal"])}
    else:
        ot = terms.get("open_terminal")
        if not isinstance(ot, dict):
            ot = {}
        for k, v in base["terminals"]["open_terminal"].items():
            ot.setdefault(k, v)
        terms["open_terminal"] = ot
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
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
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


# ---------------- MCP safety policy helpers ----------------
def mcp_section() -> dict:
    mcp = load().get("mcp") or {}
    return mcp if isinstance(mcp, dict) else {}


def sandbox_default() -> str:
    return str(mcp_section().get("sandbox") or "off").lower()


def sandbox_for(server: dict) -> str:
    return str((server or {}).get("sandbox") or sandbox_default()).lower()


def env_allowlist() -> list:
    vals = mcp_section().get("env_allowlist") or []
    return [str(v) for v in vals if str(v).strip()]


def require_confirm() -> bool:
    return bool(mcp_section().get("require_confirm", False))


def allowed_publishers() -> list:
    vals = mcp_section().get("allowed_publishers") or []
    return [str(v).strip() for v in vals if str(v).strip()]


def destructive_patterns() -> list:
    vals = mcp_section().get("destructive_tools") or []
    return [str(v).strip() for v in vals if str(v).strip()]


def rag_collection_meta() -> dict:
    rag = load().get("rag") or {}
    meta = rag.get("collection_meta") if isinstance(rag, dict) else None
    return meta if isinstance(meta, dict) else {}


def set_rag_collection_meta(name: str, info: dict) -> None:
    data = load()
    rag = data.get("rag")
    if not isinstance(rag, dict):
        rag = {}
        data["rag"] = rag
    meta = rag.get("collection_meta")
    if not isinstance(meta, dict):
        meta = {}
    meta[str(name)] = info
    rag["collection_meta"] = meta
    save(data)
