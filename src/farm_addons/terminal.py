"""Docker-managed Open Terminal sandbox for Farm Addons.

One container runs Open Terminal in MULTI_USER mode: every farm user maps
to a separate Linux account + chmod-700 home inside the container. That is
workspace separation, not hard container isolation (shared kernel/packages),
so keep the container loopback-bound and resource-limited.
"""
import json
import os
import re
import shutil
import subprocess

from subprocess_hidden import hidden_kwargs
import sys
import urllib.error
import urllib.request

from runtime_paths import data_dir

DEFAULT_IMAGE = "ghcr.io/open-webui/open-terminal:latest"
DEFAULT_CONTAINER = "farm-open-terminal"
DEFAULT_PORT = 8100
CONTAINER_PORT = 8000


def _cfg() -> dict:
    try:
        from farm_addons import config
        return (config.load().get("terminals") or {}).get("open_terminal") or {}
    except Exception:
        return {}


# Standalone must not run commands in the farm's Open Terminal sandbox.
STANDALONE_CONTAINER = "llama-farm-standalone-terminal"
STANDALONE_PORT = 8110


def _standalone() -> bool:
    try:
        import standalone
        return standalone.enabled()
    except Exception:  # noqa: BLE001
        return False


def settings() -> dict:
    t = _cfg()
    if _standalone():
        # seeded farm defaults count as unset (see qdrant.settings)
        t = dict(t)
        if str(t.get("container") or DEFAULT_CONTAINER) == DEFAULT_CONTAINER:
            t["container"] = STANDALONE_CONTAINER
        if int(t.get("port") or DEFAULT_PORT) == DEFAULT_PORT:
            t["port"] = STANDALONE_PORT
    default_storage = os.path.join(data_dir(), "generated", "terminal",
                                   "open-terminal")
    extra = t.get("extra_args") or []
    if isinstance(extra, str):
        import shlex
        extra = shlex.split(extra)
    key = ""
    try:
        from farm_addons import config
        if t.get("api_key_enc"):
            key = config.decrypt_secret(t["api_key_enc"])
        elif t.get("api_key"):
            key = str(t["api_key"])
    except Exception:
        key = str(t.get("api_key") or "")
    return {
        "container": str(t.get("container") or DEFAULT_CONTAINER),
        "image": str(t.get("image") or DEFAULT_IMAGE),
        "port": int(t.get("port") or DEFAULT_PORT),
        "bind_host": str(t.get("bind_host") or "127.0.0.1"),
        "storage_dir": str(t.get("storage_dir") or "").strip()
                       or default_storage,
        "restart": str(t.get("restart") or "unless-stopped"),
        "memory": str(t.get("memory") or "2g"),
        "cpus": str(t.get("cpus") or "1.0"),
        "pids_limit": int(t.get("pids_limit") or 256),
        "allowed_domains": [str(x) for x in (t.get("allowed_domains") or [])],
        "extra_args": [str(x) for x in extra],
        "api_key": key,
        "url": f"http://127.0.0.1:{int(t.get('port') or DEFAULT_PORT)}",
    }


def save_settings(patch: dict) -> dict:
    from farm_addons import config
    data = config.load()
    terms = data.get("terminals") if isinstance(data.get("terminals"), dict) else {}
    ot = terms.get("open_terminal") if isinstance(terms.get("open_terminal"), dict) else {}
    for k in ("container", "image", "port", "bind_host", "storage_dir",
              "restart", "memory", "cpus", "pids_limit", "extra_args",
              "allowed_domains"):
        if k not in patch or patch[k] is None:
            continue
        if k in ("port", "pids_limit"):
            ot[k] = int(patch[k])
        elif k in ("extra_args", "allowed_domains"):
            v = patch[k]
            if isinstance(v, str):
                v = v.replace(",", " ").split()
            ot[k] = [str(x).strip() for x in (v or []) if str(x).strip()]
        else:
            ot[k] = str(patch[k])
    if patch.get("api_key"):
        ot.pop("api_key", None)
        ot["api_key_enc"] = config.encrypt_secret(str(patch["api_key"]))
    terms["open_terminal"] = ot
    data["terminals"] = terms
    config.save(data)
    return settings()


def ensure_api_key() -> str:
    s = settings()
    if s.get("api_key"):
        return s["api_key"]
    import secrets
    key = secrets.token_urlsafe(32)
    save_settings({"api_key": key})
    return key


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


def install_hint() -> dict:
    return {
        "generic": "https://docs.docker.com/get-docker/",
        "linux": "https://docs.docker.com/engine/install/",
        "macos": "https://docs.docker.com/desktop/install/mac-install/",
        "windows": "https://docs.docker.com/desktop/install/windows-install/",
        "note": "Install Docker (and start Docker Desktop on macOS/Windows), then retry.",
    }


def _run(args, timeout=600) -> dict:
    b = docker_bin()
    if not b:
        return {"ok": False, "docker": False, "error": "Docker is not installed",
                "install": install_hint()}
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
    r = _run(["inspect", "--format", "{{json .State}}", s["container"]], timeout=15)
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
    cs = container_state() if d else {"exists": False, "running": False,
                                      "status": "no-docker"}
    healthy = False
    if cs.get("running"):
        try:
            with urllib.request.urlopen(s["url"] + "/openapi.json", timeout=3) as r:
                healthy = r.status == 200
        except Exception:
            healthy = False
    return {
        "docker": {"available": d, "bin": docker_bin(),
                   "install": None if d else install_hint()},
        "container": {"name": s["container"], "image": s["image"],
                      "port": s["port"], **cs},
        "url": s["url"],
        "storage": s["storage_dir"],
        "bind_host": s["bind_host"],
        "api_key_set": bool(s.get("api_key")),
        "multi_user": True,
        "healthy": healthy,
        "limits": {"memory": s["memory"], "cpus": s["cpus"],
                   "pids": s["pids_limit"]},
        "allowed_domains": s["allowed_domains"],
    }


def install() -> dict:
    if not docker_available():
        return {"ok": False, "docker": False,
                "error": "Docker is not installed or not running.",
                "install": install_hint()}
    s = settings()
    try:
        os.makedirs(s["storage_dir"], exist_ok=True)
    except Exception as e:
        return {"ok": False, "error": f"cannot create storage dir: {e}"}
    key = s.get("api_key") or ensure_api_key()
    s = settings()
    cs = container_state()
    if cs.get("exists"):
        if not cs.get("running"):
            start()
        return {"ok": True, "already": True, "container": s["container"]}
    pull = _run(["pull", s["image"]], timeout=1800)
    if not pull.get("ok"):
        return {"ok": False, "error": "docker pull failed", "detail": pull}
    host_path = os.path.abspath(os.path.expanduser(s["storage_dir"]))
    host = s["bind_host"]
    prefix = "" if host in ("", "0.0.0.0") else host + ":"
    args = ["run", "-d", "--name", s["container"], "--init",
            "--restart", s["restart"],
            "--memory", s["memory"], "--cpus", s["cpus"],
            "--pids-limit", str(s["pids_limit"]),
            "-p", f"{prefix}{s['port']}:{CONTAINER_PORT}",
            "-v", f"{host_path}:/home",
            "-e", f"OPEN_TERMINAL_API_KEY={key}",
            "-e", "OPEN_TERMINAL_MULTI_USER=true",
            "-e", "OPEN_TERMINAL_BROWSER_NO_SANDBOX=true"]
    domains = s.get("allowed_domains") or []
    if domains:
        args += ["--cap-add", "NET_ADMIN",
                 "-e", "OPEN_TERMINAL_ALLOWED_DOMAINS=" + ",".join(domains)]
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


def remove(purge: bool = False) -> dict:
    out = _run(["rm", "-f", settings()["container"]], timeout=120)
    if purge:
        try:
            shutil.rmtree(settings()["storage_dir"], ignore_errors=True)
        except Exception:
            pass
    return out


def logs(tail=200):
    return _run(["logs", "--tail", str(int(tail)), settings()["container"]],
                timeout=60)


# ---------------- per-user API client ----------------
def username(user_id: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", str(user_id or "").lower()).strip("-_")
    s = ("u-" + s)[:30] if s else "u-user"
    return s


def _request(method, path, body=None, user_id="", session_id="",
             timeout=60):
    s = settings()
    if not s.get("api_key"):
        raise RuntimeError("Open Terminal is not installed (no API key)")
    headers = {"Authorization": "Bearer " + s["api_key"],
               "Content-Type": "application/json"}
    if user_id:
        headers["X-User-Id"] = username(user_id)
    if session_id:
        headers["X-Session-Id"] = str(session_id)[:128]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(s["url"] + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw) if raw else {}
            except Exception:
                return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw.decode("utf-8", "replace")


def exec_command(user_id: str, command: str, cwd: str = "",
                 session_id: str = "assistant", wait: int = 30,
                 tail: int = 400) -> dict:
    body = {"command": str(command)}
    if cwd:
        body["cwd"] = str(cwd)
    path = f"/execute?wait={max(0, min(int(wait), 300))}&tail={max(1, int(tail))}"
    st, out = _request("POST", path, body, user_id=user_id,
                       session_id=session_id,
                       timeout=max(20, int(wait) + 20))
    return {"status": st, "result": out}


def user_output(user_id: str, session_id: str = "") -> dict:
    st, out = _request("GET", "/api/terminals/user/output", user_id=user_id,
                       session_id=session_id, timeout=15)
    return {"status": st, "result": out}


def user_input(user_id: str, text: str, session_id: str = "") -> dict:
    st, out = _request("POST", "/api/terminals/user/input", {"input": text},
                       user_id=user_id, session_id=session_id, timeout=15)
    return {"status": st, "result": out}


ARTIFACTS_DIR = "artifacts"
MAX_ARTIFACT_BYTES = 25 * 1024 * 1024


def _safe_artifact_path(path: str) -> str:
    rel = str(path or "").replace("\\", "/").strip()
    rel = rel.lstrip("/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("invalid artifact path")
    return "/".join(parts)


def _output_data(result: dict) -> str:
    r = result.get("result") if isinstance(result, dict) else result
    if not isinstance(r, dict):
        return str(r or "")
    out = []
    for item in (r.get("output") or []):
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            out.append(str(item.get("data") or item.get("text") or ""))
    return "".join(out)


def artifacts_list(user_id: str) -> list:
    cmd = ("mkdir -p " + ARTIFACTS_DIR +
           " && find " + ARTIFACTS_DIR +
           " -type f -printf '%P\\t%s\\t%T@\\n' 2>/dev/null")
    res = exec_command(user_id, cmd, "", "artifacts", 30, 1000)
    text = _output_data(res).replace("\r", "")
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        try:
            size = int(parts[1])
            mtime = float(parts[2])
        except ValueError:
            continue
        rel = _safe_artifact_path(parts[0])
        rows.append({"path": rel, "size": size, "modified": mtime})
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows[:500]


def artifact_download(user_id: str, path: str) -> bytes:
    rel = _safe_artifact_path(path)
    import shlex
    for row in artifacts_list(user_id):
        if row["path"] == rel:
            if row["size"] > MAX_ARTIFACT_BYTES:
                raise ValueError("artifact is too large to download here")
            break
    cmd = "base64 -w0 -- " + shlex.quote(ARTIFACTS_DIR + "/" + rel)
    res = exec_command(user_id, cmd, "", "artifacts", 30, 5000)
    text = "".join((_output_data(res) or "").split())
    if not text:
        raise ValueError("artifact not found")
    try:
        import base64
        return base64.b64decode(text, validate=True)
    except Exception as e:
        raise ValueError(f"could not read artifact: {e}")


MAX_ARTIFACT_ZIP_FILES = 200
MAX_ARTIFACT_ZIP_BYTES = 200 * 1024 * 1024


def artifacts_zip(user_id: str, paths: list) -> bytes:
    """Zip selected artifacts (relative paths preserved) for one download."""
    import io
    import zipfile

    wanted = []
    seen = set()
    for p in (paths or []):
        rel = _safe_artifact_path(p)
        if rel not in seen:
            seen.add(rel)
            wanted.append(rel)
    if not wanted:
        raise ValueError("no artifacts selected")
    if len(wanted) > MAX_ARTIFACT_ZIP_FILES:
        raise ValueError("too many artifacts selected")

    total = 0
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in wanted:
            data = artifact_download(user_id, rel)
            total += len(data)
            if total > MAX_ARTIFACT_ZIP_BYTES:
                raise ValueError("selected artifacts are too large to zip")
            zf.writestr(rel, data)
    return buf.getvalue()


def artifact_delete(user_id: str, path: str) -> dict:
    rel = _safe_artifact_path(path)
    import shlex
    cmd = "rm -f -- " + shlex.quote(ARTIFACTS_DIR + "/" + rel)
    res = exec_command(user_id, cmd, "", "artifacts", 30, 100)
    r = res.get("result") if isinstance(res, dict) else {}
    if isinstance(r, dict) and r.get("exit_code") not in (None, 0):
        raise ValueError(f"delete failed (exit {r.get('exit_code')})")
    return {"ok": True, "path": rel}


def client_config() -> str:
    s = settings()
    base = s["url"]
    return (
        "# Open Terminal sandbox (Farm Addon)\n\n"
        f"Endpoint: {base}\n"
        "Auth: Authorization: Bearer <open-terminal-api-key>\n"
        "Farm users: X-User-Id: <farm-user>\n"
        "Assistants: X-Session-Id: <conversation-id>\n\n"
        "Run a command:\n"
        f"POST {base}/execute?wait=30&tail=400\n"
        '  {"command":"pwd && ls -la"}\n\n'
        "Read shell: GET /api/terminals/user/output\n"
        "Send shell input: POST /api/terminals/user/input {\"input\":\"...\\n\"}\n\n"
        "Notes:\n"
        "- MULTI_USER=true: each farm user is a separate Linux account with a 0700 home.\n"
        "- This is workspace separation, not a hard isolation boundary.\n"
        "- Commands run inside the container, not on the farm host.\n"
    )
