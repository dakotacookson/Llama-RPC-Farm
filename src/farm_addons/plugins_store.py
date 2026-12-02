"""Farm-managed desktop plugin catalog."""
import json
import os
from pathlib import Path
import re

from . import config

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def plugins_dir() -> str:
    d = os.path.join(config.config_dir(), "plugins")
    os.makedirs(d, exist_ok=True)
    return d


def _safe(pid: str) -> str:
    pid = str(pid or "").strip()
    if not _ID.match(pid):
        raise ValueError("invalid plugin id")
    return pid


def list_plugins(include_code: bool = False) -> list:
    out = []
    root = plugins_dir()
    for pid in sorted(os.listdir(root)):
        d = os.path.join(root, pid)
        if not os.path.isdir(d) or not _ID.match(pid):
            continue
        try:
            manifest = json.load(open(os.path.join(d, "plugin.json"),
                                      encoding="utf-8"))
        except Exception:
            manifest = {}
        entry = {
            "id": pid,
            "name": str(manifest.get("name") or pid)[:120],
            "version": str(manifest.get("version") or "")[:40],
            "enabled": manifest.get("enabled", True) is not False,
            "timeout_ms": int(manifest.get("timeout_ms") or 60000),
            "plugins_dir": root,
        }
        if include_code:
            try:
                entry["code"] = open(os.path.join(d, "index.js"),
                                     encoding="utf-8").read()[:600000]
            except Exception:
                entry["code"] = ""
        out.append(entry)
    return out


def bundle() -> list:
    return [p for p in list_plugins(include_code=True) if p.get("enabled")]


def save_plugin(pid: str, manifest: dict, code: str) -> dict:
    pid = _safe(pid)
    d = os.path.join(plugins_dir(), pid)
    os.makedirs(d, exist_ok=True)
    m = dict(manifest or {})
    m["id"] = pid
    m["name"] = str(m.get("name") or pid)[:120]
    m["enabled"] = m.get("enabled", True) is not False
    with open(os.path.join(d, "plugin.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, indent=2)
    with open(os.path.join(d, "index.js"), "w", encoding="utf-8") as f:
        f.write(str(code or "")[:600000])
    return {"id": pid, "name": m["name"]}


def install_zip(data: bytes) -> dict:
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = [n for n in zf.namelist() if n.endswith("/plugin.json") or n == "plugin.json"]
        if not names:
            raise ValueError("zip has no plugin.json")
        names.sort(key=len)
        mpath = names[0]
        base = mpath[:-len("plugin.json")].rstrip("/")
        if base:
            try:
                manifest = json.loads(zf.read(mpath))
            except Exception as e:
                raise ValueError("invalid plugin.json: " + str(e))
            ipath = (base + "/index.js").lstrip("/")
            if ipath not in zf.namelist():
                raise ValueError("zip has no index.js next to plugin.json")
            code = zf.read(ipath).decode("utf-8", "replace")
        else:
            try:
                manifest = json.loads(zf.read("plugin.json"))
            except Exception as e:
                raise ValueError("invalid plugin.json: " + str(e))
            if "index.js" not in zf.namelist():
                raise ValueError("zip has no index.js")
            code = zf.read("index.js").decode("utf-8", "replace")
    pid = str(manifest.get("id") or "").strip() or Path(mpath).parent.name or ""
    return save_plugin(pid, manifest, code)


def delete_plugin(pid: str) -> bool:
    import shutil
    pid = _safe(pid)
    d = os.path.join(plugins_dir(), pid)
    if not os.path.isdir(d):
        return False
    shutil.rmtree(d)
    return True
