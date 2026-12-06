"""Obsidian graph provider: install / run / proxy the desktop app.

Obsidian has no server mode; we run the official Electron app headless
(Xvfb on Linux) and talk to its Local REST API plugin. Config lives under
``graph.obsidian`` in addons.yaml.
"""
import json
import os
import shutil
import ssl
import subprocess

from subprocess_hidden import hidden_kwargs
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from runtime_paths import data_dir

APPIMAGE_RE = "Obsidian-"


def _root():
    try:
        from farm_addons import config
        return config.load()
    except Exception:
        return {}


def settings() -> dict:
    g = _root().get("graph") if isinstance(_root().get("graph"), dict) else {}
    o = g.get("obsidian") if isinstance(g.get("obsidian"), dict) else {}
    home = os.path.expanduser("~")
    vault = str(o.get("vault_dir") or "").strip()
    standalone_mode = False
    try:
        import standalone
        standalone_mode = standalone.enabled()
    except Exception:  # noqa: BLE001
        pass
    if not vault and standalone_mode:
        # a local Harness always has a private vault for its memory notes
        # (synced notes land here; Obsidian itself is optional)
        vault = os.path.join(data_dir(), "vault")
    elif not vault and os.path.isdir("/mnt/obsidian/Obsidian"):
        vault = "/mnt/obsidian/Obsidian"
    return {
        "vault_dir": vault,
        "rest_port": int(o.get("rest_port") or 27124),
        "insecure_port": int(o.get("insecure_port") or 27123),
        "api_key": str(o.get("api_key") or ""),
        "install_dir": str(o.get("install_dir") or os.path.join(home, "obsidian")),
        "binary": str(o.get("binary") or ""),
        "appimage": str(o.get("appimage") or ""),
        "manage": bool(o.get("manage", True)),
    }


def save_settings(patch: dict) -> dict:
    from farm_addons import config
    data = config.load()
    g = data.get("graph") if isinstance(data.get("graph"), dict) else {}
    o = g.get("obsidian") if isinstance(g.get("obsidian"), dict) else {}
    for k in ("vault_dir", "rest_port", "insecure_port", "api_key",
              "install_dir", "binary", "appimage", "manage"):
        if k in patch and patch[k] is not None:
            o[k] = (int(patch[k]) if k in ("rest_port", "insecure_port")
                    else (bool(patch[k]) if k == "manage" else str(patch[k])))
    g["obsidian"] = o
    data["graph"] = g
    config.save(data)
    return settings()


def _plugin_data_path():
    v = settings()["vault_dir"]
    if not v:
        return ""
    return os.path.join(v, ".obsidian", "plugins",
                        "obsidian-local-rest-api", "data.json")


def plugin_key() -> str:
    p = _plugin_data_path()
    try:
        d = json.load(open(p))
        return str(d.get("apiKey") or "")
    except Exception:
        return ""


def api_key() -> str:
    return settings()["api_key"] or plugin_key()


def _binary() -> str:
    s = settings()
    if s["binary"] and os.path.exists(s["binary"]):
        return s["binary"]
    cands = [
        os.path.join(s["install_dir"], "squashfs-root", "obsidian"),
        os.path.join(s["install_dir"], "obsidian"),
    ]
    if os.name == "nt":
        home = os.path.expanduser("~")
        for base in (os.environ.get("LOCALAPPDATA"),
                     os.environ.get("PROGRAMFILES"),
                     os.environ.get("PROGRAMFILES(X86)")):
            if base:
                cands.append(os.path.join(base, "Obsidian", "Obsidian.exe"))
    elif sys.platform == "darwin":
        cands.append("/Applications/Obsidian.app/Contents/MacOS/Obsidian")
    else:
        for d in (os.path.join(os.path.expanduser("~"), ".local", "bin"),
                  "/usr/bin", "/usr/local/bin", "/opt"):
            cands.append(os.path.join(d, "obsidian"))
    for c in cands:
        if os.path.exists(c):
            return c
    if s["appimage"] and os.path.exists(s["appimage"]):
        return s["appimage"]
    if shutil.which("obsidian"):
        return shutil.which("obsidian") or ""
    return ""


def _appimage() -> str:
    s = settings()
    if s["appimage"] and os.path.exists(s["appimage"]):
        return s["appimage"]
    d = s["install_dir"]
    try:
        for n in sorted(os.listdir(d), reverse=True):
            if n.startswith(APPIMAGE_RE) and n.endswith(".AppImage"):
                return os.path.join(d, n)
    except Exception:
        pass
    return ""


def _request_once(method, url, key, body, headers, timeout, insecure):
    data = None
    if body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else \
            json.dumps(body).encode("utf-8")
    hdrs = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        hdrs["Authorization"] = "Bearer " + key
    for k, v in (headers or {}).items():
        if k.lower() in ("content-type", "accept"):
            hdrs[k] = v
    req = urllib.request.Request(url, data=data,
                                 method=(method or "GET").upper(),
                                 headers=hdrs)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    kw = {"context": ctx} if url.startswith("https") else {}
    try:
        with urllib.request.urlopen(req, timeout=timeout, **kw) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except Exception as e:
        return None, {}, str(e).encode("utf-8", "replace")


def request_raw(method, path, body=None, params=None, headers=None,
                timeout=25):
    s = settings()
    key = api_key()
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    p = (path or "").lstrip("/")
    tries = ["https://127.0.0.1:%d/%s%s" % (s["rest_port"], p, q),
             "http://127.0.0.1:%d/%s%s" % (s["insecure_port"], p, q)]
    for url in tries:
        st, hdrs, raw = _request_once(method, url, key, body, headers,
                                      timeout, url.startswith("https"))
        if st is not None:
            return st, hdrs, raw
    return 0, {}, raw


def is_running() -> bool:
    try:
        st, _h, _r = request_raw("GET", "/", timeout=1.5)
        return st == 200
    except Exception:
        return False


def status() -> dict:
    s = settings()
    running = is_running()
    b = _binary()
    a = _appimage()
    return {
        "installed": bool(b or a), "running": running,
        "binary": b, "appimage": a, "vault_dir": s["vault_dir"],
        "rest_port": s["rest_port"], "insecure_port": s["insecure_port"],
        "api_key_set": bool(api_key()), "manage": s["manage"],
        "os": ("Windows" if os.name == "nt"
               else ("macOS" if sys.platform == "darwin" else "Linux")),
    }


def install_hint() -> dict:
    base = "https://github.com/obsidianmd/obsidian-releases/releases/latest"
    return {
        "windows": "Download the .exe from " + base + " and install it on the "
                   "Windows farm host.",
        "macos": "Download the .dmg (Apple Silicon or Intel) from " + base +
                 " and install it on the macOS farm host.",
        "linux": "The farm can download and run the official AppImage.",
    }


def _download(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def _latest_appimage_url():
    req = urllib.request.Request(
        "https://api.github.com/repos/obsidianmd/obsidian-releases/releases/latest",
        headers={"User-Agent": "farm-addons"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
    arm = os.uname().machine.lower() in ("aarch64", "arm64")
    for a in d.get("assets", []):
        n = a.get("name", "")
        if n.endswith(".AppImage"):
            if arm and "arm64" in n:
                return n, a["browser_download_url"]
            if not arm and "arm64" not in n:
                return n, a["browser_download_url"]
    return "", ""


def install() -> dict:
    if os.name == "nt":
        return {"ok": False, "os": "Windows", "hint": install_hint()["windows"]}
    if sys.platform == "darwin":
        return {"ok": False, "os": "macOS", "hint": install_hint()["macos"]}
    s = settings()
    if _binary() or _appimage():
        return {"ok": True, "already": True, "status": status()}
    try:
        name, url = _latest_appimage_url()
    except Exception as e:
        return {"ok": False, "error": f"release lookup failed: {e}"}
    if not url:
        return {"ok": False, "error": "no AppImage asset found"}
    dest = os.path.join(s["install_dir"], name)
    try:
        _download(url, dest)
    except Exception as e:
        return {"ok": False, "error": f"download failed: {e}"}
    os.chmod(dest, 0o755)
    try:
        subprocess.run([dest, "--appimage-extract"], cwd=s["install_dir"], **hidden_kwargs(),
                       capture_output=True, timeout=180)
    except Exception as e:
        return {"ok": False, "error": f"extract failed: {e}", "appimage": dest}
    return {"ok": True, "appimage": dest, "status": status()}


def _seed_vault():
    s = settings()
    v = s["vault_dir"]
    if not v or not os.path.isdir(v):
        return False
    cfg_dir = os.path.join(os.path.expanduser("~"), ".config", "obsidian")
    os.makedirs(cfg_dir, exist_ok=True)
    p = os.path.join(cfg_dir, "obsidian.json")
    try:
        d = json.load(open(p))
    except Exception:
        d = {}
    d.setdefault("vaults", {})
    if not any(x.get("path") == v for x in d["vaults"].values()):
        import secrets
        d["vaults"][secrets.token_hex(8)] = {
            "path": v, "ts": int(time.time() * 1000), "open": True}
        json.dump(d, open(p, "w"), indent=2)
    # ensure Local REST API plugin enabled
    cp = os.path.join(v, ".obsidian", "community-plugins.json")
    try:
        arr = json.load(open(cp))
    except Exception:
        arr = []
    if "obsidian-local-rest-api" not in arr:
        arr.append("obsidian-local-rest-api")
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        json.dump(arr, open(cp, "w"), indent=2)
    return True


def start() -> dict:
    s = settings()
    if status()["running"]:
        return {"ok": True, "already": True}
    b = _binary()
    if not b or not os.path.exists(b):
        return {"ok": False, "error": "Obsidian not installed", "hint": install_hint()}
    _seed_vault()
    log = os.path.join(s["install_dir"], "obsidian.log")
    os.makedirs(s["install_dir"], exist_ok=True)
    env = dict(os.environ)
    if sys.platform == "darwin" and b.endswith(".app"):
        cmd = ["open", "-a", b]
    else:
        cmd = [b, "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]
        if not env.get("DISPLAY") and shutil.which("xvfb-run"):
            cmd = ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24"] + cmd
    try:
        with open(log, "ab") as f:
            subprocess.Popen(cmd, stdout=f, stderr=f, start_new_session=True, **hidden_kwargs(),
                             env=env)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    for _ in range(40):
        time.sleep(1)
        if status()["running"]:
            return {"ok": True, "started": True}
    return {"ok": False, "error": "REST API did not come up", "log": log}


def uninstall() -> dict:
    try:
        stop()
    except Exception:
        pass
    s = settings()
    d = s["install_dir"]
    removed = []
    try:
        if os.path.isdir(d):
            for name in os.listdir(d):
                if name == "squashfs-root" or (name.startswith("Obsidian-")
                                                and name.endswith(".AppImage")):
                    p = os.path.join(d, name)
                    try:
                        if os.path.isdir(p):
                            shutil.rmtree(p)
                        else:
                            os.remove(p)
                        removed.append(p)
                    except Exception:
                        pass
    except Exception:
        pass
    return {"ok": True, "removed": removed,
            "vault_preserved": s.get("vault_dir")}


def stop() -> dict:
    b = _binary()
    if not b:
        return {"ok": False, "error": "not installed"}
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/IM", "obsidian.exe", "/F"], **hidden_kwargs(),
                           capture_output=True, timeout=10)
        elif sys.platform == "darwin":
            subprocess.run(["killall", "Obsidian"], capture_output=True,
                           timeout=10)
        else:
            subprocess.run(["pkill", "-f", b], capture_output=True, timeout=10)
            subprocess.run(["pkill", "-f", "xvfb-run.*obsidian"],
                           capture_output=True, timeout=10)
        return {"ok": True, "stopped": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}
