"""Farm-managed desktop plugin catalog."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from . import config
from safe_paths import local_import_roots, under, within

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
            "format": str(manifest.get("format") or "farm")[:20],
            "main": str(manifest.get("main") or "index.js")[:120],
            "type": str(manifest.get("type") or "")[:20],
            "package": str(manifest.get("package") or "")[:160],
            "npm_install": bool(manifest.get("npm_install")),
            "plugins_dir": root,
        }
        if include_code:
            try:
                entry["code"] = open(os.path.join(d, "index.js"),
                                     encoding="utf-8").read()[:600000]
            except Exception:
                entry["code"] = ""
            if entry.get("format") == "opencode":
                entry["files"] = _bundle_files(d)
        out.append(entry)
    return out


def _bundle_files(base: str) -> list:
    out = []
    total = 0
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            rel = os.path.relpath(os.path.join(root, name), base).replace(os.sep, "/")
            if rel in ("plugin.json", ".opencode-plugin-storage.json"):
                continue
            try:
                data = open(os.path.join(root, name), "rb").read()
            except Exception:
                continue
            total += len(data)
            if total > 40 * 1024 * 1024:
                raise ValueError("plugin bundle too large")
            out.append({"path": rel, "data": base64.b64encode(data).decode("ascii")})
    return out


def bundle() -> list:
    return [p for p in list_plugins(include_code=True) if p.get("enabled")]


def save_plugin(pid: str, manifest: dict, code: str) -> dict:
    pid = _safe(pid)
    d = under(plugins_dir(), pid)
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
        names = set(zf.namelist())
        manif = sorted([n for n in names if n == "plugin.json" or n.endswith("/plugin.json")], key=len)
        pkgs = sorted([n for n in names if n == "package.json" or n.endswith("/package.json")], key=len)
        if manif:
            mpath = manif[0]
            base = mpath[:-len("plugin.json")].rstrip("/")
            try:
                manifest = json.loads(zf.read(mpath))
            except Exception as e:
                raise ValueError("invalid plugin.json: " + str(e))
        elif pkgs:
            mpath = pkgs[0]
            base = mpath[:-len("package.json")].rstrip("/")
            try:
                manifest = json.loads(zf.read(mpath))
            except Exception as e:
                raise ValueError("invalid package.json: " + str(e))
            manifest["format"] = "opencode"
        else:
            raise ValueError("zip has no plugin.json or package.json")
        main = str(manifest.get("main") or "index.js")
        ipath = ((base + "/") if base else "") + main.lstrip("./")
        if ipath not in names:
            ipath = ((base + "/") if base else "") + "index.js"
        if ipath not in names:
            raise ValueError("zip has no " + main)
        code = zf.read(ipath).decode("utf-8", "replace")
    raw = str(manifest.get("id") or manifest.get("name") or "").strip()
    if not raw:
        raw = Path(mpath).parent.name or "plugin"
    pid = raw.replace("@", "").replace("/", "-").strip()
    return save_plugin(pid, manifest, code)


def install_path(path: str) -> dict:
    import io
    path = within((path or "").strip(), local_import_roots())
    if os.path.isfile(path) and path.lower().endswith(".zip"):
        return install_zip(open(path, "rb").read())
    if not os.path.isdir(path):
        raise ValueError("path must be a plugin zip or directory")
    buf = io.BytesIO()
    import zipfile
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if os.path.isfile(os.path.join(path, "plugin.json")) or \
                os.path.isfile(os.path.join(path, "package.json")):
            root = os.path.dirname(path)
        else:
            root = path
        for base, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules/.cache")]
            for name in files:
                full = os.path.join(base, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                zf.write(full, rel)
    return install_zip(buf.getvalue())


def install_npm(spec: str) -> dict:
    spec = str(spec or "").strip()
    if not re.match(r"^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+(?:@[A-Za-z0-9._^~<>=*+.-]+)?$",
                    spec, re.I):
        raise ValueError("invalid npm package")
    tmp = tempfile.mkdtemp(prefix="farm-plugin-")
    try:
        r = subprocess.run(
            ["npm", "pack", spec, "--pack-destination", tmp,
             "--ignore-scripts", "--json"],
            capture_output=True, text=True, timeout=240)
        if r.returncode != 0:
            raise ValueError("npm pack failed: " + (r.stderr or r.stdout)[-600:])
        archives = [f for f in os.listdir(tmp) if f.endswith(".tgz")]
        if not archives:
            raise ValueError("npm pack produced no archive")
        import tarfile
        with tarfile.open(os.path.join(tmp, archives[0]), "r:gz") as tf:
            tf.extractall(tmp, filter="data")
        src = os.path.join(tmp, "package")
        if not os.path.isdir(src):
            raise ValueError("package archive is malformed")
        try:
            meta = json.load(open(os.path.join(src, "package.json"), encoding="utf-8"))
        except Exception:
            meta = {}
        pid = str(meta.get("name") or archives[0][:-4]).replace("@", "").replace("/", "-")
        pid = _safe(pid)
        dest = os.path.join(plugins_dir(), pid)
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        shutil.copytree(src, dest)
        manifest = {
            "id": pid,
            "name": str(meta.get("name") or pid)[:120],
            "version": str(meta.get("version") or "")[:40],
            "format": "opencode",
            "main": str(meta.get("main") or "index.js")[:120],
            "type": str(meta.get("type") or "")[:20],
            "package": str(meta.get("name") or pid)[:160],
            "npm_install": True,
            "enabled": True,
            "timeout_ms": 60000,
        }
        with open(os.path.join(dest, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        return {"id": pid, "name": manifest["name"],
                "version": manifest["version"]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def download_zip(pid: str) -> bytes:
    import io
    import zipfile
    pid = _safe(pid)
    base = under(plugins_dir(), pid)
    if not os.path.isdir(base):
        raise ValueError("plugin not found")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for name in files:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                zf.write(full, rel)
    return buf.getvalue()


def delete_plugin(pid: str) -> bool:
    import shutil
    pid = _safe(pid)
    d = under(plugins_dir(), pid)
    if not os.path.isdir(d):
        return False
    shutil.rmtree(d)
    return True
