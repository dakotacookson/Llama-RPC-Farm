"""Docker-managed Qdrant for the RAG addon.

Cross-platform: all Docker operations go through the ``docker`` CLI (same
commands on Linux/macOS/Windows). If Docker is absent we never try to
install it ourselves -- we surface per-OS install instructions instead.

State lives in ``config/farm_addons/addons.yaml`` under ``rag.qdrant``;
the vector store itself is a bind-mounted directory under the platform
data dir so removing/recreating the container keeps the data.
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

from runtime_paths import data_dir

DEFAULT_IMAGE = "qdrant/qdrant:latest"
DEFAULT_CONTAINER = "farm-qdrant"
DEFAULT_HTTP_PORT = 6333
DEFAULT_GRPC_PORT = 6334


def _rag() -> dict:
    try:
        from farm_addons import config
        return config.load().get("rag") or {}
    except Exception:
        return {}


def settings() -> dict:
    rag = _rag()
    q = rag.get("qdrant") if isinstance(rag.get("qdrant"), dict) else {}
    http_port = int(q.get("http_port") or DEFAULT_HTTP_PORT)
    url = str(q.get("url") or rag.get("qdrant_url")
              or f"http://127.0.0.1:{http_port}").rstrip("/")
    default_storage = os.path.join(data_dir(), "generated", "qdrant",
                                   "storage")
    extra = q.get("extra_args") or []
    if isinstance(extra, str):
        import shlex
        extra = shlex.split(extra)
    env = q.get("env") if isinstance(q.get("env"), dict) else {}
    return {
        "container": str(q.get("container") or DEFAULT_CONTAINER),
        "image": str(q.get("image") or DEFAULT_IMAGE),
        "http_port": http_port,
        "grpc_port": int(q.get("grpc_port") or DEFAULT_GRPC_PORT),
        "url": url,
        "storage_dir": str(q.get("storage_dir") or "").strip()
                       or default_storage,
        "restart": str(q.get("restart") or "unless-stopped"),
        "bind_mode": str(q.get("bind_mode") or ""),
        "extra_args": [str(x) for x in extra],
        "env": {str(k): str(v) for k, v in env.items()},
    }


def save_settings(patch: dict) -> dict:
    """Merge editable Docker/Qdrant settings into addons.yaml (rag.qdrant)."""
    from farm_addons import config
    data = config.load()
    rag = data.get("rag") if isinstance(data.get("rag"), dict) else {}
    q = rag.get("qdrant") if isinstance(rag.get("qdrant"), dict) else {}
    for k in ("container", "image", "http_port", "grpc_port", "storage_dir",
              "restart", "bind_mode", "extra_args", "env", "url"):
        if k not in patch or patch[k] is None:
            continue
        if k in ("http_port", "grpc_port"):
            q[k] = int(patch[k])
        elif k == "extra_args":
            v = patch[k]
            if isinstance(v, str):
                import shlex
                v = shlex.split(v)
            q[k] = [str(x) for x in (v or [])]
        elif k == "env":
            q[k] = {str(a): str(b) for a, b in (patch[k] or {}).items()}
        else:
            q[k] = str(patch[k])
    rag["qdrant"] = q
    data["rag"] = rag
    config.save(data)
    return settings()


def storage_dir() -> str:
    return settings()["storage_dir"]


def docker_bin():
    return shutil.which("docker") or shutil.which("docker.exe")


def docker_available() -> bool:
    b = docker_bin()
    if not b:
        return False
    try:
        r = subprocess.run([b, "info"], capture_output=True, text=True,
                           timeout=15)
        return r.returncode == 0
    except Exception:
        return False


def os_name() -> str:
    return {"linux": "Linux", "darwin": "macOS", "win32": "Windows"}.get(
        sys.platform, sys.platform)


def install_hint() -> dict:
    return {
        "os": os_name(),
        "generic": "https://docs.docker.com/get-docker/",
        "linux": "https://docs.docker.com/engine/install/",
        "macos": "https://docs.docker.com/desktop/install/mac-install/",
        "windows": "https://docs.docker.com/desktop/install/windows-install/",
        "note": "Install Docker (and start Docker Desktop on macOS/Windows), "
                "then retry. The farm never installs Docker for you.",
    }


def _run(args, timeout=600) -> dict:
    b = docker_bin()
    if not b:
        return {"ok": False, "docker": False,
                "error": "Docker is not installed", "install": install_hint()}
    try:
        r = subprocess.run([b] + list(args), capture_output=True, text=True,
                           timeout=timeout)
        return {"ok": r.returncode == 0, "code": r.returncode,
                "out": (r.stdout or "").strip(), "err": (r.stderr or "").strip()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def container_state() -> dict:
    s = settings()
    r = _run(["inspect", "--format", "{{json .State}}", s["container"]],
             timeout=15)
    if not r.get("ok"):
        return {"exists": False, "running": False, "status": "absent"}
    try:
        st = json.loads(r.get("out") or "{}")
    except Exception:
        st = {}
    return {"exists": True, "running": bool(st.get("Running")),
            "status": st.get("Status") or "unknown"}


def status() -> dict:
    s = settings()
    d = docker_available()
    cs = container_state() if d else {
        "exists": False, "running": False, "status": "no-docker"}
    return {
        "docker": {"available": d, "bin": docker_bin(),
                   "install": None if d else install_hint()},
        "container": {"name": s["container"], "image": s["image"],
                      "http_port": s["http_port"],
                      "grpc_port": s["grpc_port"], **cs},
        "url": s["url"],
        "storage": storage_dir(),
        "dashboard": s["url"] + "/dashboard",
    }


def install() -> dict:
    if not docker_available():
        return {"ok": False, "docker": False,
                "error": "Docker is not installed or not running.",
                "install": install_hint()}
    s = settings()
    os.makedirs(s["storage_dir"], exist_ok=True)
    cs = container_state()
    if cs.get("exists"):
        if cs.get("running"):
            return {"ok": True, "already": True, "container": s["container"],
                    "status": "running"}
        start()
        return {"ok": True, "started": True, "container": s["container"]}
    pull = _run(["pull", s["image"]], timeout=1800)
    if not pull.get("ok"):
        return {"ok": False, "error": "docker pull failed", "detail": pull}
    bind = f"{s['storage_dir']}:/qdrant/storage"
    if s.get("bind_mode"):
        bind += ":" + s["bind_mode"]
    args = ["run", "-d", "--name", s["container"],
            "--restart", s.get("restart") or "unless-stopped",
            "-p", f"{s['http_port']}:6333",
            "-p", f"{s['grpc_port']}:6334",
            "-v", bind]
    for k, v in (s.get("env") or {}).items():
        args += ["-e", f"{k}={v}"]
    args += list(s.get("extra_args") or [])
    args.append(s["image"])
    run = _run(args, timeout=300)
    return {"ok": run.get("ok"), "detail": run, "container": s["container"]}


def start():
    return _run(["start", settings()["container"]], timeout=120)


def stop():
    return _run(["stop", settings()["container"]], timeout=120)


def restart():
    return _run(["restart", settings()["container"]], timeout=120)


def remove():
    return _run(["rm", "-f", settings()["container"]], timeout=120)


def logs(tail=200):
    return _run(["logs", "--tail", str(int(tail)), settings()["container"]],
                timeout=60)


# ---------------- Qdrant REST client ----------------
def request(method: str, path: str, body=None, timeout=20):
    """(status, json|text) against the configured Qdrant HTTP API."""
    s = settings()
    url = s["url"] + "/" + (path or "").lstrip("/")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method=(method or "GET").upper(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, (json.loads(raw) if raw else {})
            except Exception:
                return resp.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            j = json.loads(raw)
        except Exception:
            j = raw.decode("utf-8", "replace")
        return e.code, j
    except Exception as e:
        return 0, {"error": str(e)}


def collections() -> list:
    st, j = request("GET", "/collections")
    if st != 200 or not isinstance(j, dict):
        return []
    return [c.get("name") for c in
            ((j.get("result") or {}).get("collections") or [])
            if isinstance(c, dict) and c.get("name")]


def collection_info(name: str):
    return request("GET", f"/collections/{name}")


def create_collection(name: str, size: int, distance: str = "Cosine"):
    return request("PUT", f"/collections/{name}", {
        "vectors": {"size": int(size), "distance": distance}})


def delete_collection(name: str):
    return request("DELETE", f"/collections/{name}")
