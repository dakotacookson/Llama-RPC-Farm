"""Local inference engine for standalone mode: one llama.cpp per computer.

Local models that need acceleration (Local Omni first) run on llama.cpp's
llama-server instead of a per-model PyTorch stack, so a single prebuilt
matched to this computer covers NVIDIA (CUDA), AMD (ROCm), Apple (Metal),
Intel/other GPUs (Vulkan) and CPU-only machines.

An existing llama.cpp is used when it is new enough: the usual places are
checked at once (PATH, ~/llama.cpp/bin as the farm installs it, Homebrew,
~/.local/bin), and a background scan of the whole computer (every fixed
drive, system folders pruned, time-boxed, cached) finds copies anywhere else. Otherwise the right
official prebuilt is downloaded into the local profile, picked with the
farm's own asset logic (llamacpp_installer._choose_release_for). Never
needs admin, never touches firewall rules or another install.
"""
from __future__ import annotations

import json
import os
import threading
import platform
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
import zipfile

from . import config

# LFM3-Omni (audio/vision/TTS, /v1/realtime) landed in b11960 (v0.8.0).
MIN_BUILD = 11960
_EXE = "llama-server.exe" if os.name == "nt" else "llama-server"
_ERR = ""


def _hidden():
    try:
        from subprocess_hidden import hidden_kwargs
        return hidden_kwargs()
    except Exception:  # noqa: BLE001
        return {}


def _run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, **_hidden())
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def base_dir() -> str:
    return os.path.join(config.config_dir(), "engine")


def _os_type() -> str:
    s = platform.system().lower()
    return "windows" if s == "windows" else "macos" if s == "darwin" else "linux"


def _arch() -> str:
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x86_64"


# ------------------------------------------------------------- hardware

def _win_gpus():
    code, out = _run(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_VideoController | "
                      "ForEach-Object { $_.Name }"], timeout=25)
    return [l.strip() for l in out.splitlines() if l.strip()] if code == 0 else []


def _linux_gpus():
    names = []
    if shutil.which("lspci"):
        code, out = _run(["lspci"])
        if code == 0:
            names = [l.split(": ", 1)[-1] for l in out.splitlines()
                     if re.search(r"VGA|3D controller|Display controller", l)]
    if not names:
        vendors = {"0x10de": "NVIDIA GPU", "0x1002": "AMD GPU", "0x8086": "Intel GPU"}
        try:
            for d in sorted(os.listdir("/sys/class/drm")):
                p = f"/sys/class/drm/{d}/device/vendor"
                if re.fullmatch(r"card\d+", d) and os.path.isfile(p):
                    v = open(p).read().strip()
                    if v in vendors:
                        names.append(vendors[v])
        except OSError:
            pass
    return names


def _mac_gpus():
    code, out = _run(["system_profiler", "SPDisplaysDataType"], timeout=25)
    return re.findall(r"Chipset Model:\s*(.+)", out) if code == 0 else []


def _nvidia_driver():
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                            "System32", "nvidia-smi.exe")
        exe = cand if os.path.isfile(cand) else None
    if not exe:
        return ""
    code, out = _run([exe, "--query-gpu=driver_version",
                      "--format=csv,noheader"])
    return out.strip().splitlines()[0].strip() if code == 0 and out.strip() else ""


def _rocm_runtime() -> bool:
    """ROCm/HIP runtime present? The ROCm prebuilts need it; otherwise an
    AMD GPU is served by the Vulkan build (driver only)."""
    if os.name == "nt":
        sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        return bool(os.environ.get("HIP_PATH")) or any(
            f.lower().startswith("amdhip64") for f in _listdir(sysdir))
    return bool(shutil.which("rocminfo")) or os.path.isdir("/opt/rocm")


def _listdir(p):
    try:
        return os.listdir(p)
    except OSError:
        return []


def _glibc():
    if _os_type() != "linux":
        return None
    lib, ver = platform.libc_ver()
    m = re.match(r"(\d+)\.(\d+)", ver or "")
    return (int(m.group(1)), int(m.group(2))) if lib == "glibc" and m else None


def hardware() -> dict:
    """This computer, in the shape llamacpp_installer expects, plus the
    backend we pin (ROCm/SYCL only when their runtime is really there)."""
    os_type, arch = _os_type(), _arch()
    names = (_win_gpus() if os_type == "windows" else
             _mac_gpus() if os_type == "macos" else _linux_gpus())
    low = " ".join(names).lower()
    if os_type == "macos":
        vendor, backend = "apple", "metal"
    elif "nvidia" in low:
        vendor, backend = "nvidia", "auto"
    elif "amd" in low or "radeon" in low:
        vendor = "amd"
        backend = "rocm" if _rocm_runtime() else "vulkan"
    elif "intel" in low and ("arc" in low or "iris" in low or "uhd" in low
                             or "graphics" in low):
        vendor, backend = "intel", "vulkan"
    else:
        vendor, backend = "", "cpu"
    driver = _nvidia_driver() if vendor == "nvidia" else ""
    return {"os": os_type, "arch": arch, "gpu_vendor": vendor,
            "gpu_names": names, "driver_version": driver,
            "backend": backend, "glibc": ".".join(map(str, _glibc() or ())) or ""}


# ------------------------------------------------------------- existing

def _build_of(exe: str) -> int:
    code, out = _run([exe, "--version"])
    # "version: 1.1.1-dev (build 12986, commit …)" (newer) or
    # "version: 11960 (abc123)" (older); prefer the explicit build number
    m = (re.search(r"\bbuild\s+(\d+)", out)
         or re.search(r"version:\s*(\d+)(?![\d.])", out)
         or re.search(r"\bb(\d{4,})\b", out))
    return int(m.group(1)) if m else 0


def _devices_of(exe: str) -> list:
    code, out = _run([exe, "--list-devices"], timeout=30)
    devs = []
    for line in out.splitlines():
        m = re.match(r"\s*([A-Za-z]+\d+):\s*(.+)", line)
        if m:
            devs.append(f"{m.group(1)}: {m.group(2).strip()}")
    return devs


def _current_dir() -> str:
    """The profile's installed build (pointer file: no symlink rights needed)."""
    try:
        with open(os.path.join(base_dir(), "current.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _candidates() -> list:
    home = os.path.expanduser("~")
    dirs = [_current_dir()]
    if os.name == "nt":
        dirs += [os.path.join(os.environ.get("USERPROFILE", home), "llama.cpp", "bin"),
                 os.path.join(os.environ.get("USERPROFILE", home), "llama.cpp")]
    else:
        dirs += [os.path.join(home, "llama.cpp", "bin"), os.path.join(home, "llama.cpp", "build", "bin"),
                 os.path.join(home, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
    seen, out = set(), []
    which = shutil.which("llama-server")
    for p in ([which] if which else []) + [os.path.join(d, _EXE) for d in dirs if d]:
        rp = os.path.realpath(p) if p else ""
        if rp and rp not in seen and os.path.isfile(rp):
            seen.add(rp)
            out.append(p)
    return out


# ----------------------------------------------- whole-computer scan

SCAN_BUDGET = 90.0              # seconds per scan
SCAN_MAX_AGE = 7 * 24 * 3600.0  # rescan weekly (or on demand)
_SKIP_NAMES = {
    "$recycle.bin", "system volume information", "windows", "winsxs",
    "$windows.~bt", "$windows.~ws", "$winreagent", "recovery", "msocache",
    "node_modules", ".git", "__pycache__", ".npm", ".cargo", ".rustup",
    "site-packages", ".venv", "venv", "proc", "sys", "dev", "snap",
    # temp folders: never run whatever happens to be named llama-server there
    "temp", "tmp", "$tmp", "inetcache",
}
_SKIP_PATHS_POSIX = ("/proc", "/sys", "/dev", "/run", "/snap", "/var/lib/docker",
                     "/var/lib/containers", "/System", "/private/var/vm")
_SCAN = {"running": False, "thread": None}


def _looks_real(path: str) -> bool:
    """A real llama.cpp build, not a script or stub that shares the name: a
    sizeable binary, or one with llama.cpp's ggml libraries beside it."""
    try:
        if os.path.getsize(path) >= 512 * 1024:
            return True
        folder = os.path.dirname(path)
        return any(n.lower().startswith(("ggml", "libggml", "llama.", "libllama"))
                   for n in os.listdir(folder))
    except OSError:
        return False


def _scan_file() -> str:
    return os.path.join(base_dir(), "scan.json")


def _load_scan() -> dict:
    try:
        with open(_scan_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _scan_roots() -> list:
    home = os.path.expanduser("~")
    roots = [home]
    if os.name == "nt":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if mask & (1 << i):
                    d = chr(65 + i) + ":\\"
                    # 3 = DRIVE_FIXED: no network, optical or removable drives
                    if ctypes.windll.kernel32.GetDriveTypeW(d) == 3:
                        roots.append(d)
        except Exception:
            roots.append(os.environ.get("SystemDrive", "C:") + "\\")
    else:
        roots.append("/")
    seen, out = set(), []
    for r in roots:
        k = os.path.normcase(os.path.realpath(r))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _walk_for_exe(roots, budget: float) -> tuple:
    """Every llama-server under roots, pruned and time-boxed: (paths, complete)."""
    deadline = time.monotonic() + budget
    found, seen = [], set()
    want = _EXE.lower() if os.name == "nt" else _EXE
    for root in roots:
        stack = [root]
        while stack:
            if time.monotonic() > deadline:
                return found, False
            d = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            name = e.name.lower() if os.name == "nt" else e.name
                            if name.lower() in _SKIP_NAMES:
                                continue
                            if os.name != "nt" and e.path.startswith(_SKIP_PATHS_POSIX):
                                continue
                            key = os.path.normcase(e.path)
                            if key not in seen:
                                seen.add(key)
                                stack.append(e.path)
                        elif (e.name.lower() if os.name == "nt" else e.name) == want \
                                and e.is_file(follow_symlinks=False) and _looks_real(e.path):
                            found.append(e.path)
                    except OSError:
                        continue
    return found, True


def _scan_now(budget: float = SCAN_BUDGET) -> dict:
    prev = {x.get("exe"): x for x in _load_scan().get("found", []) if isinstance(x, dict)}
    paths, complete = _walk_for_exe(_scan_roots(), budget)
    found = []
    for p in paths:
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        old = prev.get(p)
        build = old["build"] if old and old.get("mtime") == mt else _build_of(p)
        found.append({"exe": p, "mtime": mt, "build": build})
    d = {"at": time.time(), "complete": complete, "found": found}
    try:
        os.makedirs(base_dir(), exist_ok=True)
        with open(_scan_file(), "w", encoding="utf-8") as f:
            json.dump(d, f)
    except OSError:
        pass
    return d


def scan(wait: bool = False) -> dict:
    """Start (or join) a background whole-computer scan."""
    if not _SCAN["running"]:
        def run():
            try:
                _scan_now()
            finally:
                _SCAN["running"] = False
                _CACHE["found"] = None
        _SCAN["running"] = True
        _SCAN["thread"] = threading.Thread(target=run, name="llama-scan", daemon=True)
        _SCAN["thread"].start()
    if wait and _SCAN["thread"]:
        _SCAN["thread"].join()
    return scan_status()


def scan_status() -> dict:
    d = _load_scan()
    return {"running": _SCAN["running"], "at": d.get("at") or 0,
            "complete": bool(d.get("complete")), "count": len(d.get("found") or [])}


_CACHE = {"at": 0.0, "found": None}


def _rank(c: dict) -> tuple:
    # newest build; on a tie prefer our own copy, then not a backup folder
    low = c["exe"].lower()
    backup = any(t in low for t in (".bak", "backup", "stale", ".old", "\\old\\", "/old/"))
    return (c["build"], c["source"] == "profile", not backup)


def find(fresh: bool = False) -> dict:
    """Best llama-server on this computer: {exe, build, source, ok, devices}.
    ok means new enough for every local model (>= MIN_BUILD). Quick spots are
    checked directly; the rest comes from the cached whole-computer scan
    (started in the background when missing or a week old)."""
    now = time.time()
    if not fresh and _CACHE["found"] is not None and now - _CACHE["at"] < 120:
        return _CACHE["found"]
    cands, seen = [], set()
    prof = os.path.normcase(base_dir())
    def add(exe, build=None):
        k = os.path.normcase(os.path.realpath(exe))
        if k in seen or not os.path.isfile(exe):
            return
        seen.add(k)
        b = _build_of(exe) if build is None else build
        cands.append({"exe": exe, "build": b,
                      "source": "profile" if os.path.normcase(exe).startswith(prof) else "existing"})
    for exe in _candidates():
        add(exe)
    sc = _load_scan()
    for x in sc.get("found") or []:
        try:
            if os.path.getmtime(x["exe"]) == x.get("mtime"):
                add(x["exe"], x.get("build") or 0)
            else:
                add(x["exe"])
        except (OSError, KeyError, TypeError):
            continue
    if not _SCAN["running"] and (not sc or now - (sc.get("at") or 0) > SCAN_MAX_AGE):
        scan()
    best = max(cands, key=_rank) if cands else {}
    if best:
        best = dict(best)
        best["ok"] = best["build"] >= MIN_BUILD
        best["devices"] = _devices_of(best["exe"]) if best["ok"] else []
        best["others"] = len(cands) - 1
    _CACHE.update(at=now, found=best)
    return best


def status() -> dict:
    f = find()
    return {"installed": bool(f.get("ok")), "found": f, "min_build": MIN_BUILD,
            "dir": base_dir(), "error": _ERR, "scan": scan_status()}


# ------------------------------------------------------------- install

def plan(hw: dict | None = None) -> dict:
    import llamacpp_installer as li
    hw = hw or hardware()
    machine = {"name": "this-computer", "os": hw["os"],
               "gpu_vendor": hw["gpu_vendor"], "engine_backend": hw["backend"],
               "detected": {"arch": hw["arch"], "gpu_names": hw["gpu_names"],
                            "driver_version": hw["driver_version"]}}
    releases = [r for r in li._fetch_release_asset_sets()
                if _tag_build(r[0]) >= MIN_BUILD]
    if not releases:
        raise RuntimeError(f"no llama.cpp release >= b{MIN_BUILD} with binaries found")
    glibc = tuple(int(x) for x in hw["glibc"].split(".")) if hw.get("glibc") else None
    sel = li._choose_release_for(machine, releases, glibc=glibc,
                                 driver_version=li._driver_tuple(hw["driver_version"]))
    if sel.get("missing"):
        raise RuntimeError("release lacks " + ", ".join(sel["missing"]))
    return sel


def _tag_build(tag: str) -> int:
    m = re.match(r"b(\d+)$", str(tag or ""))
    return int(m.group(1)) if m else 0


def _download(url: str, dest: str):
    """Yields progress events while downloading url to dest (atomic)."""
    req = urllib.request.Request(url, headers={"User-Agent": "llama-farm-harness"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, last = 0, -1
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else -1
            if pct != last and (pct % 5 == 0 or pct < 0):
                last = pct
                yield {"event": "progress", "file": os.path.basename(dest),
                       "done": done, "total": total, "pct": pct}
    os.replace(tmp, dest)


def _extract(archive: str, dest: str):
    os.makedirs(dest, exist_ok=True)
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                # flatten: prebuilt zips are flat, cudart zips too
                name = m.filename.replace("\\", "/").split("/")[-1]
                if not name or m.is_dir():
                    continue
                with z.open(m) as src, open(os.path.join(dest, name), "wb") as out:
                    shutil.copyfileobj(src, out)
        return
    with tarfile.open(archive, "r:gz") as t:
        for m in t.getmembers():
            parts = m.name.split("/")
            rel = "/".join(parts[1:]) if len(parts) > 1 else parts[0]
            if not rel or rel.startswith("..") or "/../" in f"/{rel}/":
                continue
            target = os.path.join(dest, rel)
            if m.isdir():
                os.makedirs(target, exist_ok=True)
            elif m.issym():
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.lexists(target):
                    os.remove(target)
                os.symlink(m.linkname, target)
            elif m.isfile():
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with t.extractfile(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(target, (m.mode or 0o644) | 0o600)
    # llama.cpp POSIX archives put binaries under bin/ in some releases
    if not os.path.isfile(os.path.join(dest, _EXE)) and \
            os.path.isfile(os.path.join(dest, "bin", _EXE)):
        for n in os.listdir(os.path.join(dest, "bin")):
            shutil.move(os.path.join(dest, "bin", n), os.path.join(dest, n))


def install_events(force: bool = False):
    """NDJSON-ready progress. Uses an existing llama.cpp unless force."""
    global _ERR
    cur = find(fresh=True)
    if cur.get("ok") and not force:
        yield {"event": "log", "message": f"Using existing llama.cpp b{cur['build']}: {cur['exe']}"}
        yield {"event": "done", "ok": True, "already": True, "status": status()}
        return
    if cur.get("exe") and not cur.get("ok"):
        yield {"event": "log", "message": f"Found llama.cpp b{cur['build']} at {cur['exe']}, "
                                          f"but local models need b{MIN_BUILD}+; installing a private copy "
                                          "(your existing install is left alone)."}
    try:
        hw = hardware()
        gpus = ", ".join(hw["gpu_names"]) or "no GPU detected"
        yield {"event": "log", "message": f"This computer: {hw['os']} {hw['arch']}, {gpus}"}
        sel = plan(hw)
        yield {"event": "log", "message": f"Installing llama.cpp {sel['tag']}: {sel['backend']}"}
        dest = os.path.join(base_dir(), sel["tag"])
        dl = os.path.join(base_dir(), "downloads")
        os.makedirs(dl, exist_ok=True)
        for name in sel["assets"]:
            path = os.path.join(dl, name)
            if not os.path.isfile(path):
                yield {"event": "log", "message": f"Downloading {name}…"}
                yield from _download(f"{sel['base']}/{name}", path)
            yield {"event": "log", "message": f"Extracting {name}…"}
            _extract(path, dest)
        exe_path = os.path.join(dest, _EXE)
        build = _build_of(exe_path)
        if build < MIN_BUILD:
            raise RuntimeError(f"installed {exe_path} does not run (version check failed)")
        with open(os.path.join(base_dir(), "current.txt"), "w", encoding="utf-8") as f:
            f.write(dest)
        shutil.rmtree(dl, ignore_errors=True)
        _ERR = ""
        _CACHE["found"] = None
        devs = find(fresh=True).get("devices") or []
        yield {"event": "log", "message": "Devices: " + ("; ".join(devs) or "CPU only")}
        yield {"event": "done", "ok": True, "status": status()}
    except Exception as e:  # noqa: BLE001
        _ERR = str(e)
        yield {"event": "log", "message": f"Install failed: {e}"}
        yield {"event": "done", "ok": False, "error": _ERR, "status": status()}
