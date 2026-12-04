"""Addon availability by host OS/architecture.

The matrix is intentionally conservative: an addon is "unsupported" only
when the farm cannot provide it at all on this host. "manual" means the
user can install the external app/runtime themselves.
"""
import platform
import shutil
import subprocess

from . import runtimes


def _arch() -> str:
    m = (platform.machine() or "").lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m.startswith("arm"):
        return "arm"
    return m or "unknown"


def _docker() -> bool:
    # Single source of truth for "Docker is usable" lives in host_deps so the
    # compatibility matrix and the host-dependency panel cannot disagree.
    try:
        import host_deps
        return host_deps.docker_available()
    except Exception:
        b = shutil.which("docker") or shutil.which("docker.exe")
        if not b:
            return False
        try:
            return subprocess.run([b, "info"], capture_output=True,
                                  timeout=10).returncode == 0
        except Exception:
            return False


def matrix() -> dict:
    plat = runtimes.host_os()
    arch = _arch()
    docker = _docker()
    arm = arch in ("arm64", "arm")
    addons = []

    addons.append({
        "id": "mcp", "name": "MCP servers", "mode": "auto",
        "supported": True, "platforms": ["linux", "macos", "windows"],
        "reason": ("Package runtimes are detected per server; unsupported "
                   "or missing runtimes are shown when adding one."),
    })
    addons.append({
        "id": "skills", "name": "Skills", "mode": "auto",
        "supported": True, "platforms": ["linux", "macos", "windows"],
        "reason": "Filesystem-based; no platform-specific runtime.",
    })
    addons.append({
        "id": "memory", "name": "Memory (Qdrant/RAG)", "mode": "auto",
        "supported": docker, "platforms": ["linux", "macos", "windows"],
        "reason": ("" if docker else
                   "Docker is required. Install it from the host-dependencies "
                   "panel (Setup → Engines, or Farm Addons), then start it."),
    })
    addons.append({
        "id": "terminals", "name": "Open Terminal sandbox", "mode": "auto",
        "supported": bool(docker and not arm),
        "platforms": ["linux", "macos", "windows"],
        "reason": ("" if docker and not arm else
                   ("Docker is required. Install it from the host-dependencies "
                    "panel, then start it." if not docker else
                    "The Open Terminal image is not officially supported on "
                    "ARM; use an amd64 Docker host.")),
    })
    addons.append({
        "id": "obsidian", "name": "Obsidian graph", "mode": "manual",
        "supported": plat in ("linux", "macos", "windows") and not arm,
        "platforms": ["linux", "macos", "windows"],
        "reason": ("Automatic AppImage install is Linux x86_64 only; "
                   "macOS/Windows require the desktop app and Local REST API "
                   "plugin." if not arm else
                   "Official Obsidian AppImage is x86_64; ARM Linux is not "
                   "supported by the automatic installer."),
    })
    addons.append({
        "id": "agent-terminal", "name": "Agent terminal (PTY)",
        "mode": "auto", "supported": plat in ("linux", "macos"),
        "platforms": ["linux", "macos"],
        "reason": ("" if plat in ("linux", "macos") else
                   "The built-in PTY terminal is POSIX-only; use the "
                   "Docker-backed Open Terminal addon on Windows."),
    })
    addons.append({
        "id": "backup", "name": "Backup/restore", "mode": "auto",
        "supported": True, "platforms": ["linux", "macos", "windows"],
        "reason": "Zip/file based; no platform-specific runtime.",
    })
    addons.append({
        "id": "updates", "name": "Component updates", "mode": "auto",
        "supported": True, "platforms": ["linux", "macos", "windows"],
        "reason": "Platform-specific installers are used where available.",
    })
    return {"platform": plat, "arch": arch, "docker": docker,
            "arm": arm, "addons": addons}
