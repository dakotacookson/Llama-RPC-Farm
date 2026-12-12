"""Resolves store:// paths to platform-specific model storage roots.

Model configs store portable paths like `store://llm-models/foo.gguf`.
The roots live in config/stores.yaml with per-platform entries, so the
same configs work unmodified on Windows (UNC share) and on Linux
(CIFS mount) -- switching platforms is just moving the folder.
"""
import os
import sys

import yaml

from runtime_paths import data_dir
BASE_DIR = data_dir()
STORES_FILE = os.path.join(BASE_DIR, "config", "stores.yaml")

PREFIX = "store://"
IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
LOCAL_PLATFORM = "windows" if IS_WINDOWS else "macos" if IS_MACOS else "linux"


def _load_stores():
    if not os.path.exists(STORES_FILE):
        return {}
    with open(STORES_FILE, "r", encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("stores", {})


def resolve(path, platform=None):
    """Resolve store:// paths for a platform ("windows"|"linux",
    defaults to the current one). Non-store paths pass through."""
    if not path or not path.startswith(PREFIX):
        return path
    rest = path[len(PREFIX):]
    store_name, _, remainder = rest.partition("/")
    stores = _load_stores()
    roots = stores.get(store_name)
    if not roots:
        return path  # unknown store: leave as-is rather than guessing
    platform = platform or LOCAL_PLATFORM
    root = roots.get(platform) or roots.get("linux") or roots.get("windows")
    if not root:
        return path
    root = root.rstrip("/\\")
    if not remainder:
        return root
    if platform == "windows":
        # Windows store roots are UNC (\\host\share\...). Joining with "/"
        # produced "\\host\share\llm-models/dir/file.gguf" — mixed separators
        # that some consumer paths/APIs treat as an unreadable file.
        return root + "\\" + remainder.replace("/", "\\")
    return f"{root}/{remainder}"


def _store_alias(path):
    """store:// alias of a concrete path under a known store root (whole
    folder names only), or None"""
    if not path or path.startswith(PREFIX):
        return None
    p = path.replace("\\", "/")
    for name, roots in _load_stores().items():
        for root in (roots or {}).values():
            r = (root or "").replace("\\", "/").rstrip("/")
            if not r:
                continue
            same = (p.lower().startswith(r.lower() + "/") if r.startswith("//") or ":" in r[:3]
                    else p.startswith(r + "/"))
            if same:
                return f"{PREFIX}{name}/{p[len(r) + 1:]}"
    return None


def resolve_for(path, machine_os=None):
    """Resolve a store:// path for the OS of the machine that will consume
    it. machine_os is "linux" | "windows" | "macos" (from the machine
    config); defaults to the platform this app is running on. A concrete
    path under a known store root (e.g. the Linux mount) is translated
    too, so a model saved with an absolute path still opens on a Windows
    box."""
    alias = _store_alias(path)
    return resolve(alias or path, machine_os or LOCAL_PLATFORM)


def resolve_local(path, machine_os=None):
    """Resolve a store:// path for THIS app host, honoring storage_mode.

    shared mode -> the NAS/CIFS mount; sync mode -> this host's model_dir/
    default space. `machine_os` is accepted for call-site compatibility;
    the app host's own storage always wins. Lazy import avoids a
    model_sync <-> path_resolver cycle."""
    if not path or not str(path).startswith(PREFIX):
        return resolve(path)
    try:
        import model_sync
        return model_sync.resolve_model_path(
            model_sync.local_machine(), str(path))
    except Exception:
        return resolve(path)


def save_store(name, platform, root):
    """Set one store alias's root for one platform (setup wizard)."""
    import settings_persister
    name = str(name or "").strip()
    platform = str(platform or LOCAL_PLATFORM).strip().lower()
    root = str(root or "").strip()
    if not name:
        raise ValueError("store name is required")
    if platform not in ("linux", "macos", "windows"):
        raise ValueError("platform must be linux, macos or windows")
    if not root:
        raise ValueError("store path is required")
    data = settings_persister.load_yaml_preserving(STORES_FILE)
    stores = data.get("stores")
    if not isinstance(stores, dict):
        stores = {}
    entry = stores.get(name)
    if not isinstance(entry, dict):
        entry = {}
    entry[platform] = root.rstrip("/\\")
    stores[name] = entry
    data["stores"] = stores
    os.makedirs(os.path.dirname(STORES_FILE), exist_ok=True)
    settings_persister.dump_yaml_preserving(data, STORES_FILE)
    return {"name": name, "platform": platform, "root": entry[platform]}


def to_alias(path):
    """Reverse of resolve(): turn a concrete platform path back into its
    store:// alias so saved configs stay portable. Unknown paths pass
    through unchanged."""
    if not path or not path.startswith(PREFIX):
        stores = _load_stores()
        for name, roots in stores.items():
            for root in roots.values():
                if not root:
                    continue
                norm_root = root.rstrip("/\\")
                # normalize separators for comparison; case-insensitive only
                # on Windows/case-insensitive mounts (macOS APFS can be
                # case-sensitive: two distinct paths must not merge).
                p_norm = path.replace("\\", "/")
                r_norm = norm_root.replace("\\", "/")
                if IS_WINDOWS:
                    match = p_norm.lower().startswith(r_norm.lower())
                else:
                    match = p_norm.startswith(r_norm)
                if match:
                    remainder = path[len(norm_root):].strip("/\\")
                    return f"{PREFIX}{name}/{remainder}"
    return path