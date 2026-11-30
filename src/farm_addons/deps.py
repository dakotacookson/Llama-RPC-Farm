"""Generic dependency provisioning for addon MCP servers.

A server may declare ``dependencies`` — external services it needs (e.g. a
SearXNG container for searxng-mcp-server). Each dependency is a Docker
service with a user-configurable image, ports, env, volumes, health check,
and env wiring, e.g.:

    {
      "id": "searxng",
      "kind": "docker",
      "image": "searxng/searxng:latest",
      "container_port": 8080,
      "host_port": null,            # null = Docker assigns a free host port
      "env": {},
      "volumes": [],
      "healthcheck": {"path": "/search?q=test&format=json", "expect": "results"},
      "wires": [{"env": "SEARXNG_URL", "value": "http://127.0.0.1:{host_port}"}],
      "auto_start": true
    }

The hub starts/creates the container, resolves its URL, and writes the wired
env vars (encrypted) back onto the server.
"""
import asyncio
import os
import secrets
import shutil
import subprocess
import time

import httpx

from . import recipes


# ---------------- helpers that recognise known server types ----------------
def is_searxng(server: dict) -> bool:
    hay = " ".join(str(server.get(k) or "") for k in
                   ("registry_name", "namespace", "display_name",
                    "command")).lower()
    if "searxng" in hay:
        return True
    return any("searxng" in str(a).lower() for a in (server.get("args") or []))


def needs_env(server: dict) -> list:
    if is_searxng(server):
        env = server.get("env_enc") or {}
        if "SEARXNG_URL" not in env and "SEARXNG_URLS" not in env:
            return ["SEARXNG_URL"]
    return []


def needs_setup(server: dict) -> bool:
    deps = server.get("dependencies") or []
    if deps:
        state = server.get("dep_state") or {}
        return any(d.get("auto_start", True) and d.get("id") not in state
                   for d in deps if isinstance(d, dict))
    env = server.get("env_enc") or {}
    for dep in recipes.matching(server):
        wired = [w.get("env") for w in (dep.get("wires") or [])
                 if isinstance(w, dict) and w.get("env")]
        if wired and all(k in env for k in wired):
            continue
        return True
    return False

# ---------------- docker plumbing ----------------
def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True,
                              timeout=10).returncode == 0
    except Exception:
        return False


def _docker(*args, timeout=120):
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout)


async def _docker_async(*args, timeout=120):
    return await asyncio.to_thread(_docker, *args, timeout=timeout)


def _settings_path(container: str) -> str:
    from . import config
    d = os.path.join(config.config_dir(), "searxng", container)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "settings.yml")
    if not os.path.exists(path):
        secret = secrets.token_hex(32)
        with open(path, "w", encoding="utf-8") as f:
            f.write("use_default_settings: true\nserver:\n")
            f.write(f'  secret_key: "{secret}"\n')
            f.write("  limiter: false\n  image_proxy: false\n")
            f.write("search:\n  formats:\n    - html\n    - json\n")
    return path


def _norm_dep(dep: dict) -> dict:
    d = dict(dep or {})
    d.setdefault("id", "service")
    d.setdefault("kind", "docker")
    d.setdefault("image", "")
    try:
        d["container_port"] = int(d.get("container_port") or 8080)
    except Exception:
        d["container_port"] = 8080
    hp = d.get("host_port")
    try:
        d["host_port"] = int(hp) if hp not in (None, "", 0, "0") else None
    except Exception:
        d["host_port"] = None
    d["env"] = d.get("env") if isinstance(d.get("env"), dict) else {}
    d["volumes"] = d.get("volumes") if isinstance(d.get("volumes"), list) else []
    d["wires"] = d.get("wires") if isinstance(d.get("wires"), list) else []
    d["auto_start"] = bool(d.get("auto_start", True))
    return d


def _parse_port(stdout: str):
    for line in (stdout or "").splitlines():
        line = line.strip()
        if ":" in line:
            _h, port = line.rsplit(":", 1)
            if port.isdigit():
                return int(port)
    return None


async def _wait_url(url: str, expect: str = "", timeout: int = 150) -> bool:
    deadline = time.time() + timeout
    async with httpx.AsyncClient(timeout=5) as client:
        while time.time() < deadline:
            try:
                r = await client.get(url)
                if r.status_code == 200 and (not expect or expect in (r.text or "")):
                    return True
            except Exception:
                pass
            await asyncio.sleep(1.5)
    return False


async def provision_docker(dep: dict, server_id: str) -> dict:
    dep = _norm_dep(dep)
    if not dep["image"]:
        raise RuntimeError("dependency has no image")
    name = dep.get("container_name") or \
        f"farm-addons-{server_id}-{dep['id']}"
    insp = await _docker_async("inspect", "-f", "{{.State.Running}}", name,
                               timeout=20)
    running = None if insp.returncode != 0 else (insp.stdout.strip() == "true")
    if running is None:
        bind = (f"127.0.0.1:{dep['host_port']}:{dep['container_port']}"
                if dep["host_port"]
                else f"127.0.0.1::{dep['container_port']}")
        args = ["run", "-d", "--name", name, "--restart", "unless-stopped",
                "-p", bind]
        for k, v in dep["env"].items():
            args += ["-e", f"{k}={v}"]
        vols = list(dep["volumes"])
        if "searxng" in dep["image"].lower() and not any(
                "settings.yml" in str(v) for v in vols):
            vols.append(f"{_settings_path(name)}:/etc/searxng/settings.yml:ro")
        for v in vols:
            args += ["-v", v]
        args.append(dep["image"])
        r = await _docker_async(*args, timeout=300)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "docker run failed")[:400])
    elif running is False:
        r = await _docker_async("start", name, timeout=60)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "docker start failed")[:300])

    port = dep["host_port"]
    if not port:
        r = await _docker_async("port", name, f"{dep['container_port']}/tcp",
                                timeout=20)
        port = _parse_port(r.stdout)
        if not port:
            await asyncio.sleep(2)
            r = await _docker_async("port", name, f"{dep['container_port']}/tcp",
                                    timeout=20)
            port = _parse_port(r.stdout)
    if not port:
        raise RuntimeError("could not determine container host port")
    url = f"http://127.0.0.1:{port}"
    hc = dep.get("healthcheck") or {}
    if hc.get("path"):
        ok = await _wait_url(url + hc["path"], hc.get("expect") or "",
                             timeout=150)
        if not ok:
            raise RuntimeError(f"{dep['id']} not ready at {url}")
    return {"url": url, "container": name, "host_port": int(port),
            "container_port": dep["container_port"]}


async def setup_server(server: dict, force: bool = False) -> dict:
    """Provision all declared dependencies and wire their env vars."""
    from . import config
    deps = server.get("dependencies")
    if not isinstance(deps, list):
        deps = []
    if not deps:
        deps = recipes.matching(server)
        if deps:
            server["dependencies"] = deps
    state = dict(server.get("dep_state") or {})
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        if not dep.get("auto_start", True) and not force:
            continue
        info = await provision_docker(dep, str(server.get("id") or ""))
        state[dep.get("id") or "service"] = info
    server["dep_state"] = state

    enc = server.get("env_enc") if isinstance(server.get("env_enc"), dict) else {}
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        info = state.get(dep.get("id") or "service")
        if not info:
            continue
        for w in (dep.get("wires") or []):
            if not isinstance(w, dict):
                continue
            key = w.get("env")
            if not key:
                continue
            val = (w.get("value") or "").replace("{url}", info["url"]).replace(
                "{host_port}", str(info["host_port"]))
            if force or key not in enc:
                enc[key] = config.encrypt_secret(val)
    server["env_enc"] = enc
    return state


def remove_containers(server: dict) -> None:
    for info in (server.get("dep_state") or {}).values():
        c = (info or {}).get("container")
        if c:
            try:
                _docker("rm", "-f", c, timeout=60)
            except Exception:
                pass
