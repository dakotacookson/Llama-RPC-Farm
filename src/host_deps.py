"""Host dependency detection + provisioning for the machine running the farm.

The main machine (the one serving the UI/API) is its own dependency target:
Python/uv, Docker, Node/npm, git, and friends must be resolved for the *host*
OS/distro/arch. That is deliberately separate from per-peer engine installs,
which go out over the peer agent (``routes/tools_install.py`` /
``routes/install.py``).

This module is the single source of truth for "what does the host need, is it
installed, and how do I install it on this OS?". ``routes/host_deps.py`` exposes
it, and ``farm_addons.compat`` reads its Docker probe instead of duplicating it.

Everything here is stdlib-only and does no work at import time; detection and
install commands are pure functions of the host OS/distro/arch so they are
cheap to unit-test by monkeypatching ``host_os`` / ``_linux_family`` /
``resolve_arch`` / ``_detect``. Install recipes are static strings (no user
input is ever interpolated into a command), so the streaming runner does not
open an injection surface.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys

from subprocess_hidden import hidden_kwargs

# ---------------------------------------------------------------------------
# host facts
# ---------------------------------------------------------------------------

def host_os() -> str:
    """OS of the machine running the farm app: linux | macos | windows."""
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def resolve_arch() -> str:
    m = (platform.machine() or "").lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m.startswith("arm"):
        return "arm"
    return m or "unknown"


def _os_release() -> dict:
    data = {}
    try:
        with open("/etc/os-release", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                data[key.strip().lower()] = val.strip().strip('"').strip("'")
    except OSError:
        pass
    return data


def _linux_family() -> str:
    """Map the host distro to the package-manager family we install with.

    Returns one of: debian | fedora | rhel | arch | suse | linux (fallback).
    """
    rel = _os_release()
    ident = (rel.get("ID") or "").lower()
    like = (rel.get("ID_LIKE") or "").lower()
    hay = f"{ident} {like}"

    if ident in ("debian", "ubuntu") or "debian" in like or "ubuntu" in like:
        return "debian"
    if ident in ("fedora", "rhel", "centos", "rocky", "almalinux") or \
            any(x in hay for x in ("fedora", "rhel", "centos")):
        return "fedora" if ident == "fedora" or "fedora" in like else "rhel"
    if ident == "arch" or "arch" in like:
        return "arch"
    if "suse" in ident or "suse" in like:
        return "suse"
    return "linux"


_WINDOWS_PATHS = {
    "docker": [r"{ProgramFiles}\Docker\Docker\resources\bin\docker.exe"],
    "docker.exe": [r"{ProgramFiles}\Docker\Docker\resources\bin\docker.exe"],
    "node": [r"{ProgramFiles}\nodejs\node.exe"],
    "uv": [r"{USERPROFILE}\.local\bin\uv.exe"],
    "uvx": [r"{USERPROFILE}\.local\bin\uvx.exe"],
    "pipx": [r"{APPDATA}\Python\Python313\Scripts\pipx.exe",
             r"{APPDATA}\Python\Python312\Scripts\pipx.exe",
             r"{LOCALAPPDATA}\Programs\Python\Python313\Scripts\pipx.exe",
             r"{LOCALAPPDATA}\Programs\Python\Python312\Scripts\pipx.exe"],
    "git": [r"{ProgramFiles}\Git\cmd\git.exe"],
    "git.exe": [r"{ProgramFiles}\Git\cmd\git.exe"],
}


def _which(*names):
    for name in names:
        if not name:
            continue
        if os.name == "nt":
            for tmpl in _WINDOWS_PATHS.get(name.lower(), ()):
                try:
                    cand = tmpl
                    for var in ("APPDATA", "LOCALAPPDATA", "USERPROFILE",
                                "ProgramFiles", "ProgramFiles(x86)"):
                        cand = cand.replace("{" + var + "}",
                                            os.environ.get(var, ""))
                    cand = os.path.expandvars(cand)
                except Exception:  # noqa: BLE001
                    continue
                if os.path.isfile(cand):
                    return cand
        path = shutil.which(name)
        if path and os.path.isfile(path):
            return path
    return None


def _run(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           **hidden_kwargs())
        return p.returncode, (p.stdout or p.stderr or "").strip()
    except Exception:
        return 1, ""


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------
# Each dependency is a host-level piece the farm can detect and (on most
# platforms) install. ``required_by`` explains *why* a feature is hidden/gated
# so the UI can show "Install Docker" next to Memory/Terminals instead of just
# failing. ``install`` is keyed by windows | macos | <linux family> | linux.

_REGISTRY = {
    "python": {
        "name": "Python 3.11+",
        "required_by": ["core", "engines", "addons"],
        "url": "https://www.python.org/downloads/",
        "install": {},  # the app is already running on it; installer owns this
        "note": "The app is running on this interpreter.",
    },
    "docker": {
        "name": "Docker",
        "required_by": ["memory", "terminals", "mcp (docker runtime)"],
        "url": "https://docs.docker.com/engine/install/",
        "install": {
            "debian": ("sudo apt-get update && sudo apt-get install -y docker.io "
                       "&& (sudo systemctl enable --now docker 2>/dev/null "
                       "|| sudo service docker start)"),
            "fedora": ("sudo dnf install -y docker && "
                       "(sudo systemctl enable --now docker 2>/dev/null "
                       "|| sudo service docker start)"),
            "rhel": ("sudo dnf install -y docker-ce docker-ce-cli containerd.io "
                     "&& sudo systemctl enable --now docker"),
            "arch": ("sudo pacman -S --noconfirm docker && "
                     "sudo systemctl enable --now docker"),
            "suse": ("sudo zypper install -y docker && "
                     "sudo systemctl enable --now docker"),
            "linux": "See https://docs.docker.com/engine/install/",
            "macos": "brew install --cask docker",
            "windows": "winget install -e --id Docker.DockerDesktop",
        },
        "note": ("Docker Desktop on Windows/macOS may require a first-run "
                 "sign-in and a reboot. Linux needs a running daemon."),
    },
    "node": {
        "name": "Node.js (node/npm/npx)",
        "required_by": ["mcp (npm runtime)", "companion plugins"],
        "url": "https://nodejs.org",
        "install": {
            "debian": "sudo apt-get install -y nodejs npm",
            "fedora": "sudo dnf install -y nodejs npm",
            "rhel": "sudo dnf install -y nodejs npm",
            "arch": "sudo pacman -S --noconfirm nodejs npm",
            "suse": "sudo zypper install -y nodejs npm",
            "linux": "Install Node.js from https://nodejs.org",
            "macos": "brew install node",
            "windows": "winget install OpenJS.NodeJS",
        },
    },
    "uv": {
        "name": "uv / uvx",
        "required_by": ["mcp (pypi runtime)"],
        "url": "https://docs.astral.sh/uv/",
        "install": {
            "debian": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "fedora": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "rhel": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "arch": "sudo pacman -S --noconfirm uv",
            "suse": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "linux": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "macos": "brew install uv",
            "windows": ("powershell -c \"irm https://astral.sh/uv/install.ps1 | iex\""),
        },
    },
    "pipx": {
        "name": "pipx",
        "required_by": ["mcp (pypi fallback)"],
        "url": "https://pipx.pypa.io/",
        "install": {
            "debian": ("python3 -m pip install --user pipx && "
                       "python3 -m pipx ensurepath"),
            "fedora": ("python3 -m pip install --user pipx && "
                       "python3 -m pipx ensurepath"),
            "rhel": ("python3 -m pip install --user pipx && "
                     "python3 -m pipx ensurepath"),
            "arch": "sudo pacman -S --noconfirm python-pipx",
            "suse": ("python3 -m pip install --user pipx && "
                     "python3 -m pipx ensurepath"),
            "linux": ("python3 -m pip install --user pipx && "
                      "python3 -m pipx ensurepath"),
            "macos": "brew install pipx",
            "windows": "py -m pip install --user pipx",
        },
    },
    "git": {
        "name": "Git",
        "required_by": ["source installs", "model/engine updates"],
        "url": "https://git-scm.com/downloads",
        "install": {
            "debian": "sudo apt-get install -y git",
            "fedora": "sudo dnf install -y git",
            "rhel": "sudo dnf install -y git",
            "arch": "sudo pacman -S --noconfirm git",
            "suse": "sudo zypper install -y git",
            "linux": "Install git with your package manager",
            "macos": "brew install git",
            "windows": "winget install Git.Git",
        },
    },
}

_ORDER = ["python", "docker", "node", "uv", "pipx", "git"]


def dependency_ids() -> list:
    return list(_ORDER)


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------

def _detect(dep_id: str) -> dict:
    """Probe one dependency on this host. Returns
    ``{present, ready, path, version}``.

    ``present`` = the binary exists; ``ready`` = it is usable right now
    (Docker's daemon reachable, others same as present)."""
    if dep_id == "python":
        return {"present": True, "ready": True, "path": sys.executable,
                "version": platform.python_version()}

    if dep_id == "docker":
        binary = _which("docker", "docker.exe")
        ready, version = False, None
        if binary:
            rc, _ = _run([binary, "info"])
            ready = rc == 0
            rc2, out = _run([binary, "version", "--format",
                             "{{.Server.Version}}"])
            version = out or None if rc2 == 0 else None
        return {"present": bool(binary), "ready": bool(binary) and ready,
                "path": binary, "version": version}

    if dep_id == "node":
        binary = _which("node")
        rc, out = (_run([binary, "--version"]) if binary else (1, ""))
        return {"present": bool(binary), "ready": bool(binary),
                "path": binary, "version": out or None if rc == 0 else None}

    if dep_id == "uv":
        binary = _which("uvx", "uv")
        rc, out = (_run([binary, "--version"]) if binary else (1, ""))
        return {"present": bool(binary), "ready": bool(binary),
                "path": binary, "version": out or None if rc == 0 else None}

    if dep_id == "pipx":
        binary = _which("pipx")
        rc, out = (_run([binary, "--version"]) if binary else (1, ""))
        if binary and rc != 0:
            # Windows launcher can fail from a non-interactive process while
            # `python -m pipx` still works; probe that before declaring it bad.
            py = _which("py", "python")
            if py:
                rc2, out2 = _run([py, "-m", "pipx", "--version"])
                if rc2 == 0:
                    rc, out = rc2, out2
        return {"present": bool(binary), "ready": rc == 0,
                "path": binary, "version": out or None if rc == 0 else None}

    if dep_id == "git":
        binary = _which("git", "git.exe")
        rc, out = (_run([binary, "--version"]) if binary else (1, ""))
        return {"present": bool(binary), "ready": bool(binary),
                "path": binary, "version": out or None if rc == 0 else None}

    raise KeyError(dep_id)


def docker_available() -> bool:
    """Single source of truth for 'Docker is usable right now'."""
    return bool(_detect("docker")["ready"])


# ---------------------------------------------------------------------------
# install recipes
# ---------------------------------------------------------------------------

def install_command(dep_id: str):
    """Return the OS/distro-specific install command for a dependency.

    ``None`` means "no safe automatic installer here" (e.g. Python, or an
    unknown Linux family) — the caller should show ``url`` instead."""
    if dep_id not in _REGISTRY:
        raise KeyError(dep_id)
    table = _REGISTRY[dep_id].get("install") or {}
    os_name = host_os()
    if os_name == "windows":
        return table.get("windows")
    if os_name == "macos":
        return table.get("macos")
    return table.get(_linux_family()) or table.get("linux")


def _dep_status(dep_id: str) -> dict:
    meta = _REGISTRY[dep_id]
    info = _detect(dep_id)
    os_name = host_os()
    family = _linux_family() if os_name == "linux" else os_name
    cmd = install_command(dep_id)
    present = bool(info.get("present"))
    ready = bool(info.get("ready"))
    satisfied = ready
    if satisfied:
        reason = ""
    elif present and not ready:
        reason = (f"{meta['name']} is installed but not usable yet "
                  f"(is the daemon running?)")
    else:
        reason = f"{meta['name']} is not installed."
    return {
        "id": dep_id,
        "name": meta["name"],
        "required_by": list(meta.get("required_by") or []),
        "present": present,
        "ready": ready,
        "satisfied": satisfied,
        "path": info.get("path"),
        "version": info.get("version"),
        "installable": bool(cmd),
        "install_command": cmd,
        "url": meta.get("url", ""),
        "reason": reason,
        "note": meta.get("note", ""),
    }


def dep_status(dep_id: str) -> dict:
    if dep_id not in _REGISTRY:
        raise KeyError(dep_id)
    return _dep_status(dep_id)


def status() -> dict:
    """Full host dependency report for the main machine."""
    os_name = host_os()
    deps = [_dep_status(dep_id) for dep_id in _ORDER]
    missing = [d["id"] for d in deps if not d["satisfied"]]
    return {
        "platform": os_name,
        "distro": _linux_family() if os_name == "linux" else os_name,
        "arch": resolve_arch(),
        "deps": deps,
        "missing": missing,
        "satisfied": not missing,
    }


# ---------------------------------------------------------------------------
# install execution (streamed)
# ---------------------------------------------------------------------------

def _popen(cmd: str, os_name: str):
    if os_name == "windows":
        return subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1,
                                **hidden_kwargs())
    return subprocess.Popen(["bash", "-lc", cmd], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)


def run_install(dep_id: str, dry_run: bool = False):
    """Yield NDJSON-ready events while installing one host dependency.

    Events: ``{"event": "log", "message": ...}`` then a final
    ``{"event": "done", "ok": bool, ...}``. ``dry_run`` only prints the
    command. Commands are static registry strings (no user input), so the
    shell invocation does not introduce an injection surface.
    """
    if dep_id not in _REGISTRY:
        raise KeyError(dep_id)
    meta = _REGISTRY[dep_id]
    os_name = host_os()
    family = _linux_family() if os_name == "linux" else os_name
    cmd = install_command(dep_id)
    name = meta["name"]

    yield {"event": "log",
           "message": f"{name}: preparing on {os_name}/{family}/{resolve_arch()}"}
    if not cmd:
        yield {"event": "done", "ok": False, "id": dep_id, "dry_run": dry_run,
               "reason": "no automatic installer for this platform; use the "
                         "documented steps at the project URL",
               "status": _dep_status(dep_id)}
        return
    yield {"event": "log", "message": f"$ {cmd}"}
    if dry_run:
        yield {"event": "done", "ok": False, "id": dep_id, "dry_run": True,
               "status": _dep_status(dep_id)}
        return

    try:
        proc = _popen(cmd, os_name)
    except Exception as exc:  # noqa: BLE001
        yield {"event": "log", "message": f"failed to start: {exc}"}
        yield {"event": "done", "ok": False, "id": dep_id, "dry_run": False,
               "status": _dep_status(dep_id)}
        return

    assert proc.stdout is not None
    for line in proc.stdout:
        yield {"event": "log", "message": line.rstrip("\n")}
    rc = proc.wait()
    st = _dep_status(dep_id)
    if os_name == "windows" and dep_id == "docker" and not st["ready"]:
        exe = os.path.expandvars(
            r"{ProgramFiles}\Docker\Docker\Docker Desktop.exe")
        if os.path.isfile(exe):
            yield {"event": "log",
                   "message": "Starting Docker Desktop; first run may ask for "
                              "EULA acceptance, sign-in, or a reboot."}
            try:
                subprocess.Popen([exe], **hidden_kwargs())
            except Exception as exc:  # noqa: BLE001
                yield {"event": "log", "message": f"could not start Docker Desktop: {exc}"}
            import time as _time
            for _ in range(45):
                _time.sleep(2)
                st = _dep_status(dep_id)
                if st["ready"]:
                    break
    ok = bool(st["satisfied"])
    if not ok:
        yield {"event": "log",
               "message": (f"installer exited {rc}; {name} is still not usable. "
                           f"If this needs elevation/reboot, run it manually: "
                           f"{cmd}")}
    yield {"event": "done", "ok": ok, "id": dep_id, "returncode": rc,
           "dry_run": False, "status": st}
