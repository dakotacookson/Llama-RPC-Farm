"""Platform-aware runtime detection + registry package resolution.

Handles every registry package type the hub can launch automatically:
  npm  -> npx,  pypi -> uvx (or pipx),  oci -> docker,
  nuget -> dnx (if installed),  mcpb -> mcpb bundle runner (if installed).
Honours the registry's ``runtimeHint`` and ``packageArguments``.
"""
import os
import shutil
import subprocess

_CACHE = {}

INSTALL_HINTS = {
    "npx": {"label": "Node.js (npm/npx)",
            "command": "# install Node.js 18+ (nvm or nodejs.org)",
            "url": "https://nodejs.org"},
    "node": {"label": "Node.js",
             "command": "# install Node.js 18+ (nvm or nodejs.org)",
             "url": "https://nodejs.org"},
    "uvx": {"label": "uv / uvx",
            "command": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "url": "https://docs.astral.sh/uv/"},
    "pipx": {"label": "pipx",
             "command": "python3 -m pip install --user pipx && python3 -m pipx ensurepath",
             "url": "https://pipx.pypa.io/"},
    "docker": {"label": "Docker Engine",
               "command": "# install Docker Engine: https://docs.docker.com/engine/install/",
               "url": "https://docs.docker.com/engine/install/"},
    "dnx": {"label": ".NET SDK (dnx)",
            "command": "# install the .NET SDK: https://dotnet.microsoft.com/download",
            "url": "https://dotnet.microsoft.com/download"},
    "mcpb": {"label": "mcpb bundle runner",
             "command": "# install the MCP bundle runner (mcpb) per its docs",
             "url": ""},
}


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
                     "hint": INSTALL_HINTS.get(name, {})}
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
                     "version": dver, "hint": INSTALL_HINTS.get("docker", {})}
    out["platform"] = os.uname().sysname if hasattr(os, "uname") else os.name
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
    return {"ok": True, "runtime": runtime or command, "transport": "stdio",
            "command": path, "args": [str(a) for a in args],
            "cwd": server.get("cwd") or None}
