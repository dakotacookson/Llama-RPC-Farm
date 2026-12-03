"""Platform-aware runtime detection + registry package resolution.

Handles every registry package type the hub can launch automatically:
  npm  -> npx,  pypi -> uvx (or pipx),  oci -> docker,
  nuget -> dnx (if installed),  mcpb -> mcpb bundle runner (if installed).
Honours the registry's ``runtimeHint`` and ``packageArguments``.
"""
import os
import shutil
import subprocess
import sys

_CACHE = {}


def host_os() -> str:
    """OS of the machine running the farm app: linux | macos | windows."""
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def sandbox_available() -> dict:
    return {"bwrap": bool(which("bwrap")),
            "firejail": bool(which("firejail"))}


def _wrap_sandbox(command: str, args: list, sandbox: str):
    """Wrap a stdio launch in a best-effort sandbox (opt-in).

    Network is intentionally NOT unshared: most MCP servers must reach APIs.
    Filesystem writes are confined to HOME + /tmp via a read-only root.
    """
    want = (sandbox or "off").lower()
    if want in ("", "off", "none", "0", "false"):
        return command, list(args)
    avail = sandbox_available()
    if want == "auto":
        want = "bwrap" if avail["bwrap"] else (
            "firejail" if avail["firejail"] else "off")
    if want == "bwrap" and avail["bwrap"]:
        home = os.path.expanduser("~")
        return "bwrap", [
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--bind", home, home,
            "--unshare-pid", "--die-with-parent", "--new-session",
            "--", command, *[str(a) for a in args]]
    if want == "firejail" and avail["firejail"]:
        return "firejail", [
            "--quiet", "--private-tmp", "--", command,
            *[str(a) for a in args]]
    return command, list(args)



# label + docs URL per runtime; the install command is chosen per host OS.
_INSTALL = {
    "npx": {"label": "Node.js (npm/npx)", "url": "https://nodejs.org",
            "linux": "sudo apt install nodejs npm  # or nvm",
            "macos": "brew install node",
            "windows": "winget install OpenJS.NodeJS"},
    "node": {"label": "Node.js", "url": "https://nodejs.org",
             "linux": "sudo apt install nodejs npm  # or nvm",
             "macos": "brew install node",
             "windows": "winget install OpenJS.NodeJS"},
    "uvx": {"label": "uv / uvx", "url": "https://docs.astral.sh/uv/",
            "linux": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "macos": "brew install uv",
            "windows": "winget install --id astral-sh.uv -e  "
                       "# or: powershell -c \"irm https://astral.sh/uv/install.ps1 | iex\""},
    "pipx": {"label": "pipx", "url": "https://pipx.pypa.io/",
             "linux": "python3 -m pip install --user pipx && python3 -m pipx ensurepath",
             "macos": "brew install pipx",
             "windows": "py -m pip install --user pipx"},
    "docker": {"label": "Docker Engine",
               "url": "https://docs.docker.com/engine/install/",
               "linux": "# install Docker Engine: https://docs.docker.com/engine/install/",
               "macos": "brew install --cask docker  # or Docker Desktop",
               "windows": "winget install Docker.DockerDesktop  # or Docker Desktop"},
    "dnx": {"label": ".NET SDK (dnx)",
            "url": "https://dotnet.microsoft.com/download",
            "linux": "# install the .NET SDK: https://dotnet.microsoft.com/download",
            "macos": "brew install --cask dotnet-sdk",
            "windows": "winget install Microsoft.DotNet.SDK.8"},
    "mcpb": {"label": "mcpb bundle runner", "url": "",
             "linux": "# install the MCP bundle runner (mcpb) per its docs",
             "macos": "# install the MCP bundle runner (mcpb) per its docs",
             "windows": "# install the MCP bundle runner (mcpb) per its docs"},
}


def _hint(name: str) -> dict:
    h = _INSTALL.get(name) or {}
    return {"label": h.get("label", ""),
            "command": h.get(host_os(), h.get("linux", "")),
            "url": h.get("url", "")}


def _run_version(cmd, args):
    try:
        p = subprocess.run([cmd, *args], capture_output=True, text=True,
                           timeout=8)
        out = (p.stdout or p.stderr or "").strip().splitlines()
        return out[0][:120] if out else "ok"
    except Exception:
        return None


def which(name):
    if not name:
        return None
    return shutil.which(name)


def _first_line(path, args):
    key = (path, tuple(args))
    if key in _CACHE:
        return _CACHE[key]
    ver = _run_version(path, args)
    _CACHE[key] = ver
    return ver


def detect() -> dict:
    out = {}
    for name, args in (("npx", ["--version"]), ("node", ["--version"]),
                       ("uvx", ["--version"]), ("pipx", ["--version"]),
                       ("dnx", ["--version"]), ("mcpb", ["--version"])):
        path = which(name)
        out[name] = {"present": bool(path), "path": path,
                     "version": _first_line(path, args) if path else None,
                     "hint": _hint(name)}
    docker = which("docker")
    dver = None
    if docker:
        try:
            p = subprocess.run([docker, "version", "--format",
                                "{{.Server.Version}}"],
                               capture_output=True, text=True, timeout=8)
            dver = (p.stdout or "").strip() or None
        except Exception:
            dver = None
    out["docker"] = {"present": bool(docker), "path": docker,
                     "version": dver, "hint": _hint("docker")}
    out["sandbox"] = sandbox_available()
    out["platform"] = host_os()
    return out


def _package_args(pkg):
    """Resolve registry packageArguments -> (args, needs_input)."""
    args, needs = [], []
    for a in (pkg.get("packageArguments") or []):
        if not isinstance(a, dict):
            continue
        val = a.get("value")
        if a.get("type") == "named":
            name = a.get("name") or ""
            if val is None:
                needs.append({"type": "named", "name": name,
                              "hint": a.get("valueHint") or name})
            else:
                args.append(f"{name}={val}")
        else:
            if val is None:
                needs.append({"type": "positional",
                              "hint": a.get("valueHint") or "value"})
            else:
                args.append(str(val))
    return args, needs


def _pick(pkg):
    """registry package -> (runtime, command, base_args, extra_args, needs)."""
    rt = str(pkg.get("registryType") or pkg.get("registry_type") or "").lower()
    hint = str(pkg.get("runtimeHint") or "").lower()
    ident = pkg.get("identifier") or pkg.get("name") or ""
    ver = pkg.get("version") or ""
    extra, needs = _package_args(pkg)

    if rt in ("npm", "node", "npx") or hint in ("npx", "npm", "node"):
        spec = ident if not ver or ident.endswith("@" + ver) else (
            f"{ident}@{ver}" if ver and "@" not in ident.split("/")[-1] else ident)
        return "npx", "npx", ["-y", spec] + extra, needs
    if rt in ("pypi", "python", "uv", "uvx") or hint in ("uvx", "uv", "pypi", "python"):
        spec = f"{ident}=={ver}" if ver else ident
        if which("uvx") or not which("pipx"):
            return "uvx", "uvx", [spec] + extra, needs
        return "pipx", "pipx", ["run", spec] + extra, needs
    if rt in ("oci", "docker", "container", "image") or hint in ("docker", "oci"):
        image = ident
        if ver and ":" not in image.rsplit("/", 1)[-1]:
            image = f"{image}:{ver}"
        return "docker", "docker", ["run", "-i", "--rm", image] + extra, needs
    if rt in ("nuget", "dotnet") or hint in ("dnx", "dotnet"):
        return "dnx", "dnx", [ident] + extra, needs
    if rt == "mcpb":
        return "mcpb", "mcpb", [ident] + extra, needs
    return None, None, None, needs


def package_options(packages) -> list:
    out = []
    for pkg in packages or []:
        if not isinstance(pkg, dict):
            continue
        runtime, command, args, needs = _pick(pkg)
        if not runtime:
            out.append({
                "runtime": "unsupported", "supported": False,
                "reason": f"registry type '{pkg.get('registryType')}' is not launchable here",
                "transport": None, "command": None, "args": [], "env": [],
                "runtime_present": False,
            })
            continue
        env = []
        for ev in (pkg.get("environmentVariables") or []):
            if isinstance(ev, dict) and ev.get("name"):
                env.append({"name": ev["name"],
                            "required": bool(ev.get("isRequired")),
                            "secret": bool(ev.get("isSecret")),
                            "description": ev.get("description") or "",
                            "default": ev.get("default")})
        tr = pkg.get("transport")
        if isinstance(tr, dict):
            ttype = tr.get("type")
        else:
            ttype = tr
        present = bool(which(command))
        known = runtime in ("npx", "uvx", "pipx", "docker", "dnx", "mcpb")
        out.append({
            "runtime": runtime,
            "transport": ttype or "stdio",
            "command": command,
            "args": args,
            "env": env,
            "needs_args": needs,
            "runtime_present": present,
            "supported": known,
            "reason": "" if present else f"'{command}' runtime not installed",
        })
    return out


def resolve_launch(server: dict) -> dict:
    """Validate a stored server's launch spec against this machine."""
    transport = (server.get("transport") or "stdio").lower()
    if transport in ("http", "sse", "remote"):
        url = (server.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "remote transport needs a url"}
        return {"ok": True, "runtime": "remote", "transport": transport,
                "command": None, "args": [], "url": url}
    runtime = (server.get("runtime") or "").lower()
    defaults = {"npx": "npx", "uvx": "uvx", "pipx": "pipx", "docker": "docker",
                "dnx": "dnx", "mcpb": "mcpb"}
    command = server.get("command") or defaults.get(runtime, "")
    args = server.get("args") or []
    if not isinstance(args, list):
        args = [str(args)]
    if not command:
        return {"ok": False, "error": "no command/runtime configured"}
    path = which(command)
    if not path:
        return {"ok": False, "error": f"runtime '{command}' not found on PATH",
                "command": command, "args": args}
    cmd_path = path
    cmd_args = [str(a) for a in args]
    if host_os() == "windows" and path.lower().endswith((".cmd", ".bat")):
        # npx/npm/etc. are batch shims on Windows; CreateProcess cannot run
        # them directly, so launch them through the command interpreter.
        cmd_path = os.environ.get("COMSPEC", "cmd.exe")
        cmd_args = ["/c", path, *cmd_args]
    sandbox = str(server.get("sandbox") or "").lower()
    if not sandbox:
        try:
            from . import config
            sandbox = config.sandbox_default()
        except Exception:
            sandbox = "off"
    if sandbox and sandbox not in ("off", "none", "0", "false"):
        cmd_path, cmd_args = _wrap_sandbox(cmd_path, cmd_args, sandbox)
    return {"ok": True, "runtime": runtime or command, "transport": "stdio",
            "command": cmd_path, "args": cmd_args,
            "sandbox": sandbox,
            "cwd": server.get("cwd") or None}
