"""Standalone mode: the farm app as a local, single-user Harness sidecar.

`FARM_MODE=standalone` turns this process into the backend for the desktop
companion and the `lrf` TUI on one machine (SPEC-COMPANION-STANDALONE-MODE-001).
It is the same app, not a second backend; this module owns everything that
differs:

* **Mode + capability registry.** `capabilities()` is the single answer to
  "does this feature exist here?". Server-only capabilities (cluster, serving,
  models, engines, tests, access, code terminals) are absent in standalone:
  their API paths answer 404 (`denied_capability`) and `access` masks the
  matching `features`, so the web GUI hides their tabs through the existing
  `_featureTabAllowed` path. Clients read `mode`/`capabilities` from
  `/api/auth/me`.
* **Environment profile.** `prepare_env()` runs before any other farm module
  reads the environment: loopback bind, random free ports, a separate data
  dir, no gateway/service install/TLS.
* **Identity vs transport.** The Harness store is encrypted with a key derived
  from the caller's access key and owned by `sha256("assistant:"+key)`. A key
  that changed per launch would orphan every chat on restart, so the data is
  owned by a STABLE local profile key (an admin access key created once in
  this data dir) while clients authenticate with a PER-LAUNCH token that
  `resolve_token` maps onto it — the same seam a web-login cookie uses. Clients
  never see the profile key, and the default-deny gate stays on: a request
  without the launch token is still 401.
* **Runtime file + lock.** One sidecar per data dir. The live one publishes
  `{url, token, pid, ...}` in a 0600 `standalone-runtime.json`; any client
  attaches through it instead of starting a second process.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import sys
import time
import uuid

MODE_ENV = "FARM_MODE"
TOKEN_ENV = "FARM_STANDALONE_TOKEN"
RUNTIME_FILE = "standalone-runtime.json"
LOCK_FILE = "standalone.lock"
PROFILE_KEY_PREFIX = "local"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Exit code a second sidecar uses when the data dir is already served, so a
# spawning client knows to attach via the runtime file instead of failing.
EXIT_ALREADY_RUNNING = 3


def enabled() -> bool:
    return str(os.environ.get(MODE_ENV) or "").strip().lower() == "standalone"


def mode() -> str:
    return "standalone" if enabled() else "farm"


# ---------------------------------------------------------------------------
# Capability registry
# ---------------------------------------------------------------------------
# id -> GUI tabs it owns, API/WS path prefixes, and exact paths. Every
# capability listed here is server-only: present on a farm, absent in
# standalone. Harness, Farm Addons, themes, settings and auth are NOT listed —
# they are the standalone product. Some Harness features call a few of these
# paths opportunistically (status strip, palette); those calls already
# tolerate failure, and a 404 is a plain error in `api()` (no login modal).
CAPABILITIES: dict[str, dict] = {
    "cluster": {
        "tabs": ("dashboard", "visualizer", "machines", "groups"),
        "prefixes": ("/api/machines", "/api/discover", "/api/hardware",
                     "/api/readiness", "/api/groups", "/api/rpc-map",
                     "/api/rpc/", "/api/model-sync", "/api/fs/",
                     "/ws/flow"),
        "exact": ("/api/start-all",),
    },
    "serving": {
        "tabs": ("launch", "servegroups", "swapmetrics", "perf", "logs"),
        "prefixes": ("/api/launch", "/api/swap", "/api/swap-groups",
                     "/api/stats", "/api/usage", "/ws/logs", "/ws/swap"),
        "exact": (),
    },
    "models": {
        "tabs": ("models", "downloads"),
        # /api/models/icons* stays: model pickers resolve icons through it.
        "prefixes": ("/api/models/", "/api/downloads", "/api/hf",
                     "/api/tune", "/api/scan", "/img-proxy"),
        "exact": ("/api/models", "/api/safe-defaults"),
        "allow": ("/api/models/icons",),
    },
    "engines": {
        "tabs": (),
        "prefixes": ("/api/install-llama-cpp", "/api/install-llama-swap",
                     "/api/llama-cpp-latest", "/api/llama-cpp-updates",
                     "/api/tools/"),
        "exact": (),
    },
    "tests": {
        # The Harness uses /api/audio for dictation (and vision/embeddings
        # through its own flows), so only the standalone test endpoints that
        # nothing in the Harness calls are removed; the tabs all hide.
        "tabs": ("chat", "vision", "audio", "embeddings", "decision"),
        "prefixes": ("/api/chat", "/api/decision"),
        "exact": (),
    },
    "access": {
        "tabs": ("access", "client-config", "setup-guide", "user"),
        "prefixes": ("/api/views/keys", "/api/views/groups", "/api/users",
                     "/api/companion/pair", "/api/onboarding",
                     "/api/setup", "/api/auth/sso", "/api/tls",
                     "/api/endpoints", "/api/app/update", "/api/restart"),
        "exact": ("/api/views", "/companion/pair"),
    },
    "code_terminals": {
        "tabs": ("terminal",),
        "prefixes": ("/api/terminal", "/ws/terminal"),
        "exact": (),
    },
}

# farm surface ids (access.SURFACE_IDS) that standalone removes
SERVER_ONLY_SURFACES = ("tests", "serve", "logs", "code_terminals",
                        "machines", "groups")


def capabilities() -> dict:
    """{capability id: available} for this process."""
    on = not enabled()
    return {cap: on for cap in CAPABILITIES}


def capability_tabs() -> dict:
    """{capability id: [GUI tab ids]} — the GUI hides a tab whose capability
    is unavailable."""
    return {cap: list(spec["tabs"]) for cap, spec in CAPABILITIES.items()}


def capability_for_path(path: str) -> str:
    """The server-only capability owning `path`, or '' if none does."""
    p = str(path or "")
    for cap, spec in CAPABILITIES.items():
        if any(p.startswith(a) for a in spec.get("allow", ())):
            continue
        if p in spec.get("exact", ()):
            return cap
        if any(p == pre.rstrip("/") or p.startswith(pre)
               for pre in spec.get("prefixes", ())):
            return cap
    return ""


def denied_capability(path: str) -> str:
    """'' when `path` exists in this mode, else the missing capability id."""
    if not enabled():
        return ""
    return capability_for_path(path)


def mask_features(features: dict) -> dict:
    """Apply the standalone mask on top of a key's `features` (the local
    profile key is admin, so without this every surface would be on)."""
    out = dict(features or {})
    out["mode"] = mode()
    out["capabilities"] = capabilities()
    out["capability_tabs"] = capability_tabs()
    if enabled():
        surfaces = dict(out.get("surfaces") or {})
        for sid in SERVER_ONLY_SURFACES:
            surfaces[sid] = False
        out["surfaces"] = surfaces
    return out


# ---------------------------------------------------------------------------
# Environment profile
# ---------------------------------------------------------------------------
def default_data_dir() -> str:
    """Per-user standalone data dir, shared by the desktop companion and the
    TUI (and distinct from a packaged farm's LlamaRPCFarm dir)."""
    if os.name == "nt":
        root = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(root, "LlamaFarmStandalone")
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~/Library/Application Support"),
                            "LlamaFarmStandalone")
    root = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(root, "llama-farm-standalone")


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _valid_port(value) -> bool:
    try:
        return 1 <= int(str(value).strip()) <= 65535
    except (TypeError, ValueError):
        return False


def prepare_env() -> None:
    """Configure the process for standalone BEFORE other modules read env.

    Called at the very top of app.py (and so by the frozen entry, which
    imports app first). Loopback/ports/TLS/service settings are forced, not
    defaulted: a user's shell or a stray runtime.env must never expose the
    sidecar on the LAN or turn it into a service install."""
    if not enabled():
        return
    env = os.environ
    env.setdefault("LLAMA_FARM_DATA_DIR", default_data_dir())
    os.makedirs(env["LLAMA_FARM_DATA_DIR"], exist_ok=True)
    _apply_pending_restore(env["LLAMA_FARM_DATA_DIR"])
    port = env.get("FARM_UI_PORT")
    if not _valid_port(port):
        port = str(_free_port())
    env["FARM_UI_PORT"] = env["LLAMA_FARM_PORT"] = str(port)
    env["LLAMA_FARM_HOST"] = "127.0.0.1"
    if not _valid_port(env.get("FARM_ADDONS_HTTP_PORT")) or \
            env.get("FARM_ADDONS_HTTP_PORT") == "8198":
        env["FARM_ADDONS_HTTP_PORT"] = str(_free_port())
    env["FARM_ADDONS_HTTP_BIND"] = "127.0.0.1"
    if not _valid_port(env.get("FARM_PROVIDER_BRIDGE_PORT")) or \
            env.get("FARM_PROVIDER_BRIDGE_PORT") == "8197":
        env["FARM_PROVIDER_BRIDGE_PORT"] = str(_free_port())
    env["FARM_GATEWAY_DISABLE"] = "1"
    env["FARM_ROTATE_SHARED_AGENT_TOKENS"] = "0"
    env["LLAMA_FARM_NO_SERVICE"] = "1"
    for k in ("FARM_TLS_CERT", "FARM_TLS_KEY", "FARM_PUBLIC_URL",
              "FARM_TRUSTED_PROXIES", "FARM_QDRANT_PROXY_URL"):
        env.pop(k, None)
    if not (env.get(TOKEN_ENV) or "").strip():
        env[TOKEN_ENV] = secrets.token_urlsafe(32)


def ui_port() -> int:
    return int(os.environ.get("FARM_UI_PORT") or 0)


def base_url() -> str:
    return f"http://127.0.0.1:{ui_port()}"


# ---------------------------------------------------------------------------
# Identity: stable profile key + per-launch token
# ---------------------------------------------------------------------------
_PROFILE: dict = {}


def launch_token() -> str:
    return str(os.environ.get(TOKEN_ENV) or "").strip() if enabled() else ""


CONTROL_ENV = "FARM_STANDALONE_CONTROL"


def control_token() -> str:
    """Second per-launch secret, held only by the companion that spawned us
    (published in the 0600 runtime file, never sent to the web page). Pairing
    the profile with a farm, or unpairing it, requires it: sync is the
    companion's decision alone, made after a signed-in farm connection."""
    return str(os.environ.get(CONTROL_ENV) or "").strip() if enabled() else ""


def is_control_token(token: str) -> bool:
    ct = control_token()
    t = str(token or "").strip()
    return bool(ct and t) and hmac.compare_digest(t.encode(), ct.encode())


def is_launch_token(token: str) -> bool:
    lt = launch_token()
    t = str(token or "").strip()
    return bool(lt and t) and hmac.compare_digest(t.encode(), lt.encode())


def resolve_token(token: str) -> str:
    """Map the per-launch token onto the stable profile key; anything else is
    returned unchanged. Constant-time compare."""
    if is_launch_token(token):
        return profile_key() or str(token or "").strip()
    return token


def profile_key() -> str:
    if not enabled():
        return ""
    if _PROFILE.get("key"):
        return _PROFILE["key"]
    try:
        import settings_store
        cur = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE) or {}
        key = str(((cur.get("standalone") or {}).get("profile_key")) or "")
        keys = cur.get("access_keys") or {}
        if key and isinstance(keys, dict) and key in keys:
            _PROFILE["key"] = key
            return key
    except Exception:
        pass
    return ""


def ensure_profile() -> dict:
    """Create (once) the local profile: an admin access key that owns all
    standalone data, plus profile metadata. Marks the setup walkthrough done
    (standalone has no storage/engine wizard). Idempotent."""
    import access
    import settings_store
    path = settings_store.SETTINGS_FILE
    import settings_store  # local: avoids an import cycle
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        cur = settings_store._load_settings_yaml_preserving(path) or {}
        meta = cur.get("standalone") if isinstance(cur.get("standalone"), dict) else {}
        keys = cur.get(access.KEYS_SETTINGS_KEY)
        if not isinstance(keys, dict):
            keys = {}
        key = str(meta.get("profile_key") or "")
        changed = False
        if not key or key not in keys:
            key = access.generate_token(PROFILE_KEY_PREFIX)
            keys[key] = {"name": "local", "models": [], "admin": True,
                         "admin_unrestricted": True}
            meta = {
                "profile_id": meta.get("profile_id") or str(uuid.uuid4()),
                "profile_key": key,
                "device": socket.gethostname() or "local",
                "created": meta.get("created") or time.strftime(
                    "%Y-%m-%dT%H:%M:%S"),
            }
            changed = True
        if cur.get("setup_wizard_done") is not True:
            cur["setup_wizard_done"] = True
            changed = True
        if changed:
            cur[access.KEYS_SETTINGS_KEY] = keys
            cur["standalone"] = meta
            settings_store._dump_settings_yaml_preserving(cur, path)
            try:
                import settings_persister
                settings_persister.ensure_private(path)
            except Exception:
                pass
    _PROFILE["key"] = key
    return {"profile_id": meta.get("profile_id"), "device": meta.get("device")}


def profile_info() -> dict:
    """Non-secret profile metadata for /api/auth/me and diagnostics."""
    if not enabled():
        return {}
    try:
        import settings_store
        cur = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE) or {}
        meta = cur.get("standalone") or {}
        return {"profile_id": meta.get("profile_id"),
                "device": meta.get("device"), "created": meta.get("created")}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Host guard (DNS rebinding)
# ---------------------------------------------------------------------------
def host_allowed(host_header: str) -> bool:
    """True when the Host header names loopback (or is absent: non-browser
    clients). A page on another site that rebinds its DNS to 127.0.0.1 still
    sends its own hostname, so it is refused."""
    if not enabled():
        return True
    h = str(host_header or "").strip().lower()
    if not h:
        return True
    if h.startswith("["):
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    return h in LOOPBACK_HOSTS


# ---------------------------------------------------------------------------
# Runtime file + single-instance lock
# ---------------------------------------------------------------------------
_LOCK_HANDLE = None


def _data_dir() -> str:
    from runtime_paths import data_dir
    return data_dir()


def runtime_path(data_dir: str | None = None) -> str:
    return os.path.join(data_dir or _data_dir(), RUNTIME_FILE)


LAST_RESTORE: dict | None = None


def _apply_pending_restore(data_dir: str) -> None:
    """A restore staged in Settings → Local is applied here, before any
    module opens profile files, and only while no other sidecar runs."""
    global LAST_RESTORE
    import standalone_backup
    if not standalone_backup.pending(data_dir):
        return
    if not acquire_lock(data_dir):
        return  # another sidecar serves this profile; restore next start
    try:
        LAST_RESTORE = standalone_backup.apply_pending_restore(data_dir)
    except Exception as e:  # noqa: BLE001
        LAST_RESTORE = {"ok": False, "error": str(e)[:300]}
    finally:
        release_lock()


def release_lock() -> None:
    global _LOCK_HANDLE
    fh, _LOCK_HANDLE = _LOCK_HANDLE, None
    if fh is not None:
        try:
            fh.close()  # closing drops flock / msvcrt locks
        except OSError:
            pass


def acquire_lock(data_dir: str | None = None) -> bool:
    """Hold an exclusive lock on the data dir for this process's lifetime.
    False when another sidecar already serves it."""
    global _LOCK_HANDLE
    path = os.path.join(data_dir or _data_dir(), LOCK_FILE)
    fh = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    _LOCK_HANDLE = fh
    return True


def _version() -> str:
    try:
        from runtime_paths import asset_dir
        with open(os.path.join(asset_dir(), "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write_runtime(data_dir: str | None = None) -> str:
    """Publish how to reach this sidecar (0600, atomic)."""
    path = runtime_path(data_dir)
    try:
        import farm_addons.plain_http as plain
        addons_port = plain.port() if plain.enabled() else 0
    except Exception:
        addons_port = 0
    doc = {
        "url": base_url(), "port": ui_port(), "addons_port": addons_port,
        "token": launch_token(), "control": control_token(),
        "pid": os.getpid(), "version": _version(),
        "started": int(time.time()), "data_dir": data_dir or _data_dir(),
    }
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def clear_runtime(data_dir: str | None = None) -> None:
    """Remove the runtime file if it is ours (a newer sidecar may own it)."""
    path = runtime_path(data_dir)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        if int(doc.get("pid") or 0) == os.getpid():
            os.remove(path)
    except (OSError, ValueError):
        pass


def on_startup() -> None:
    ensure_profile()
    write_runtime()
    print(f"[standalone] Harness sidecar on {base_url()} "
          f"(data {_data_dir()})", flush=True)


def on_shutdown() -> None:
    clear_runtime()
