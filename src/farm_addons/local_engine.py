"""Local inference engine for standalone mode: one llama.cpp per computer.

Local models that need acceleration (Local Omni first) run on llama.cpp's
llama-server instead of a per-model PyTorch stack, so a single prebuilt
matched to this computer covers NVIDIA (CUDA), AMD (ROCm), Apple (Metal),
Intel/other GPUs (Vulkan) and CPU-only machines.

An existing llama.cpp is used when it is new enough: the one the user picks
(Settings > Model providers > Local > Choose llama-server), else the usual
places (PATH, ~/llama.cpp/bin as the farm installs it, Homebrew,
~/.local/bin). No disk scanning. Otherwise the right
official prebuilt is downloaded into the local profile, picked with the
farm's own asset logic (llamacpp_installer._choose_release_for). Never
needs admin, never touches firewall rules or another install.
"""
from __future__ import annotations

import json
import os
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


# --------------------------------------------------- chosen binary

def _choice_file() -> str:
    return os.path.join(base_dir(), "binary.json")


def chosen() -> str:
    """The llama-server the user picked ("" = none)."""
    try:
        with open(_choice_file(), encoding="utf-8") as f:
            return str((json.load(f) or {}).get("exe") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def set_binary(path: str) -> dict:
    """Use this llama-server from now on. It must exist, be llama-server,
    run, and be new enough; nothing is saved otherwise."""
    p = os.path.abspath(os.path.expanduser(str(path or "").strip().strip('"')))
    if os.path.isdir(p):
        p = os.path.join(p, _EXE)
    name = os.path.basename(p).lower()
    if name not in ("llama-server", "llama-server.exe"):
        return {"ok": False, "error": "pick the llama-server program (llama-server.exe on Windows)"}
    if not os.path.isfile(p):
        return {"ok": False, "error": "not found, or this app is not allowed to read it: " + p}
    build = _build_of(p)
    if build <= 0:
        return {"ok": False, "error": "it did not run (or did not report a version): " + p}
    if build < MIN_BUILD:
        return {"ok": False, "error": f"b{build} is too old: Omni needs b{MIN_BUILD} or newer"}
    os.makedirs(base_dir(), exist_ok=True)
    tmp = _choice_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"exe": p, "build": build, "at": time.time()}, f)
    os.replace(tmp, _choice_file())
    _CACHE["found"] = None
    return {"ok": True, "found": find(fresh=True)}


def clear_binary() -> dict:
    try:
        os.remove(_choice_file())
    except OSError:
        pass
    _CACHE["found"] = None
    return {"ok": True, "found": find(fresh=True)}


_CACHE = {"at": 0.0, "found": None}


def find(fresh: bool = False) -> dict:
    """The llama-server to use: {exe, build, source, ok, devices}. The one the
    user chose wins; otherwise the usual places are checked (no scanning).
    ok means new enough for every local model (>= MIN_BUILD)."""
    now = time.time()
    if not fresh and _CACHE["found"] is not None and now - _CACHE["at"] < 120:
        return _CACHE["found"]
    best = {}
    pick = chosen()
    if pick and os.path.isfile(pick):
        best = {"exe": pick, "build": _build_of(pick), "source": "chosen"}
    else:
        prof = os.path.normcase(base_dir())
        for exe in _candidates():
            build = _build_of(exe)
            if build > (best.get("build") or -1):
                src = "profile" if os.path.normcase(exe).startswith(prof) else "existing"
                best = {"exe": exe, "build": build, "source": src}
        if pick:
            best["missing_choice"] = pick   # chosen file is gone or unreadable
    if best.get("exe"):
        best["ok"] = best["build"] >= MIN_BUILD
        best["devices"] = _devices_of(best["exe"]) if best["ok"] else []
    _CACHE.update(at=now, found=best)
    return best


def exe() -> str:
    """The llama-server to run (new enough), or "" when none is."""
    f = find()
    return f.get("exe", "") if f.get("ok") else ""


def status() -> dict:
    f = find()
    return {"installed": bool(f.get("ok")), "found": f, "min_build": MIN_BUILD,
            "dir": base_dir(), "error": _ERR, "chosen": chosen()}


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
