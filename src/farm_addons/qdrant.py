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

from subprocess_hidden import hidden_kwargs
import sys
import urllib.error
import urllib.request

import local_tls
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


# Standalone must never share the farm's Qdrant (same Docker daemon, same
# default name/ports): its collections would mix with farm users' memory.
STANDALONE_CONTAINER = "llama-farm-standalone-qdrant"
STANDALONE_HTTP_PORT = 6433
STANDALONE_GRPC_PORT = 6434


def _standalone() -> bool:
    try:
        import standalone
        return standalone.enabled()
    except Exception:  # noqa: BLE001
        return False


def settings() -> dict:
    rag = _rag()
    q = rag.get("qdrant") if isinstance(rag.get("qdrant"), dict) else {}
    if _standalone():
        # The seeded addons.yaml spells out the farm defaults, so a farm
        # value counts as unset here; an explicitly different one is kept.
        q = dict(q)
        rag = dict(rag)
        if str(q.get("container") or DEFAULT_CONTAINER) == DEFAULT_CONTAINER:
            q["container"] = STANDALONE_CONTAINER
        if int(q.get("http_port") or DEFAULT_HTTP_PORT) == DEFAULT_HTTP_PORT:
            q["http_port"] = STANDALONE_HTTP_PORT
        if int(q.get("grpc_port") or DEFAULT_GRPC_PORT) == DEFAULT_GRPC_PORT:
            q["grpc_port"] = STANDALONE_GRPC_PORT
        farm_url = f"http://127.0.0.1:{DEFAULT_HTTP_PORT}"
        for holder, k in ((q, "url"), (rag, "qdrant_url")):
            if str(holder.get(k) or "").rstrip("/") in (farm_url,
                                                        "http://localhost:6333"):
                holder.pop(k, None)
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
        "api_key": str(q.get("api_key") or ""),
        "bind_host": str(q.get("bind_host") or "127.0.0.1"),
    }


def ensure_api_key() -> str:
    """Generate and persist a Qdrant service API key if none is set."""
    s = settings()
    if s.get("api_key"):
        return s["api_key"]
    import secrets
    key = secrets.token_urlsafe(32)
    save_settings({"api_key": key})
    return key


def save_settings(patch: dict) -> dict:
    """Merge editable Docker/Qdrant settings into addons.yaml (rag.qdrant)."""
    from farm_addons import config
    data = config.load()
    rag = data.get("rag") if isinstance(data.get("rag"), dict) else {}
    q = rag.get("qdrant") if isinstance(rag.get("qdrant"), dict) else {}
    for k in ("container", "image", "http_port", "grpc_port", "storage_dir",
              "restart", "bind_mode", "extra_args", "env", "url",
              "api_key", "bind_host"):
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
                           encoding="utf-8", errors="replace", timeout=25)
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
                           encoding="utf-8", errors="replace", timeout=timeout,
                           **hidden_kwargs())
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


def _probe(url: str, api_key: str = "") -> int:
    """Status from an existing Qdrant at url (0 = no answer)."""
    try:
        req = urllib.request.Request(
            str(url).rstrip("/") + "/collections",
            headers={"api-key": api_key} if api_key else {})
        with urllib.request.urlopen(req, timeout=2) as r:
            return int(r.status)
    except urllib.error.HTTPError as e:
        return int(e.code)
    except Exception:  # noqa: BLE001
        return 0


def status() -> dict:
    s = settings()
    d = docker_available()
    cs = container_state() if d else {
        "exists": False, "running": False, "status": "no-docker"}
    # Hook into an existing Qdrant (a normal 6333 container/service, or the
    # configured URL) instead of installing a second copy.
    detected, code = "", 0
    urls = [s["url"]]
    if _standalone() and DEFAULT_HTTP_PORT not in (s["http_port"],):
        urls.append(f"http://127.0.0.1:{DEFAULT_HTTP_PORT}")
    for url in dict.fromkeys(u for u in urls if u):
        code = _probe(url, s.get("api_key") or "")
        if code in (200, 401, 403):
            detected = url
            break
    if detected and detected != s["url"]:
        save_settings({"url": detected})
        s = settings()
    return {
        "docker": {"available": d, "bin": docker_bin(),
                   "install": None if d else install_hint()},
        "container": {"name": s["container"], "image": s["image"],
                      "http_port": s["http_port"],
                      "grpc_port": s["grpc_port"], **cs},
        "url": s["url"],
        "external": bool(detected and not cs.get("running")),
        "detected_url": detected,
        "detected_status": code,
        "auth_required": code in (401, 403),
        "storage": storage_dir(),
        "bind_host": s.get("bind_host") or "127.0.0.1",
        "api_key_set": bool(s.get("api_key")),
        "dashboard": s["url"] + "/dashboard",
    }


def install() -> dict:
    st = status()
    if st.get("external"):
        return {"ok": True, "already": True, "external": True,
                "url": st.get("detected_url"), "status": "running"}
    if not docker_available():
        return {"ok": False, "docker": False,
                "error": "Docker is not installed or not running.",
                "install": install_hint()}
    s = settings()
    try:
        os.makedirs(s["storage_dir"], exist_ok=True)
    except Exception as e:
        return {"ok": False, "error": f"cannot create storage dir: {e}"}
    api_key = s.get("api_key") or ensure_api_key()
    s = settings()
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
    host_path = os.path.abspath(os.path.expanduser(s["storage_dir"]))
    if os.name == "nt":
        host_path = host_path.replace(os.sep, "/")
    bind = f"{host_path}:/qdrant/storage"
    # SELinux :z applies to Linux only
    if s.get("bind_mode") and sys.platform.startswith("linux"):
        bind += ":" + s["bind_mode"]
    host = s.get("bind_host") or "127.0.0.1"
    prefix = "" if host in ("", "0.0.0.0") else host + ":"
    env = dict(s.get("env") or {})
    if api_key and "QDRANT__SERVICE__API_KEY" not in env:
        env["QDRANT__SERVICE__API_KEY"] = api_key
    args = ["run", "-d", "--name", s["container"],
            "--restart", s.get("restart") or "unless-stopped",
            "-p", f"{prefix}{s['http_port']}:6333",
            "-p", f"{prefix}{s['grpc_port']}:6334",
            "-v", bind]
    for k, v in env.items():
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
def _proxy_headers() -> dict:
    """Auth headers of the CURRENT request, for the farm Qdrant proxy."""
    try:
        import access
        return dict(access.request_auth_headers() or {})
    except Exception:
        return {}


def request(method: str, path: str, body=None, timeout=20, track=True):
    """(status, json|text) against Qdrant.

    When the app is serving and the caller has credentials, this goes
    through the PUBLIC proxy endpoint (:8199 /api/addons/qdrant/proxy) with
    the caller's own auth — the same path external services use. Direct
    Qdrant is only the fallback for CLI/tests/no-auth background work.
    """
    proxy_url = os.environ.get("FARM_QDRANT_PROXY_URL")
    auth = _proxy_headers()
    if not proxy_url and auth:
        # Running app: default to its loopback API even if the env was
        # not exported by the launcher.
        port = (os.environ.get("FARM_UI_PORT")
                or os.environ.get("LLAMA_FARM_PORT") or "8199")
        proxy_url = local_tls.loopback_base(port)
    if proxy_url and auth and track and "/points" in (path or ""):
        payload = {"method": method, "path": path, "body": body,
                   "track": bool(track)}
        req = urllib.request.Request(
            proxy_url.rstrip("/") + "/api/addons/qdrant/proxy",
            data=json.dumps(payload).encode("utf-8"),
            headers={**auth, "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout,
                                        **local_tls.urlopen_kwargs()) as resp:
                raw = resp.read()
                try:
                    return resp.status, (json.loads(raw) if raw else {})
                except Exception:
                    return resp.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, raw.decode("utf-8", "replace")
        except Exception:
            pass  # app not reachable: fall back to direct Qdrant
    s = settings()
    url = s["url"] + "/" + (path or "").lstrip("/")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if s.get("api_key"):
        headers["api-key"] = s["api_key"]
    req = urllib.request.Request(
        url, data=data, method=(method or "GET").upper(),
        headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                parsed = (json.loads(raw) if raw else {})
            except Exception:
                parsed = raw.decode("utf-8", "replace")
            return resp.status, parsed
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


def request_raw(method: str, path: str, body=None, params=None, headers=None,
                timeout=60):
    """(status, headers, bytes) passthrough for ANY Qdrant API endpoint."""
    from urllib.parse import urlencode
    s = settings()
    url = s["url"] + "/" + (path or "").lstrip("/")
    if params:
        url += ("&" if "?" in url else "?") + urlencode(
            {k: v for k, v in params.items() if v is not None}, doseq=True)
    data = None
    hdrs = {"Content-Type": "application/json"}
    if s.get("api_key"):
        hdrs["api-key"] = s["api_key"]
    for k, v in (headers or {}).items():
        if k.lower() in ("content-type", "accept"):
            hdrs[k] = v
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 method=(method or "GET").upper(),
                                 headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except Exception as e:
        return 0, {}, str(e).encode("utf-8", "replace")
