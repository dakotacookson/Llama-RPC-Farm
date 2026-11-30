"""Tail Qdrant's HTTP access log for external activity (collection level).

Qdrant logs method/path/status/UA but not returned point IDs, so this only
records the *collection* touched (which lights the whole collection in the
viz). Calls made by the farm itself use Python-urllib and are skipped (the
farm proxy already records exact point IDs).
"""
import os
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import unquote

_started = False
_lock = threading.Lock()

_REQ = re.compile(r'"([A-Z]+)\s+(/\S*)\s+HTTP/[\d.]+"\s+(\d{3})')
_UA = re.compile(r'"([^"]*)"\s+[\d.]+$')
_SKIP_PATH = ("/dashboard", "/telemetry", "/metrics", "/healthz", "/readyz")
_OPS = {"search", "scroll", "query", "recommend", "count", "delete",
        "batch", "upsert", "facets", "groups", "consistency", "snapshots",
        "index", "vectors", "payload"}


def _handle(line):
    m = _REQ.search(line or "")
    if not m:
        return
    method, path, status = m.group(1), m.group(2), int(m.group(3))
    if status >= 400:
        return
    ua_m = _UA.search(line)
    ua = (ua_m.group(1) if ua_m else "").lower()
    if "python-urllib" in ua or "httpx" in ua or "aiohttp" in ua:
        return  # farm-originated (already tracked by the proxy)
    p = path.split("?", 1)[0]
    if any(p.startswith(x) for x in _SKIP_PATH):
        return
    parts = p.strip("/").split("/")
    if len(parts) < 2 or parts[0] != "collections":
        return
    name = unquote(parts[1])
    ids = []
    if len(parts) >= 4 and parts[2] == "points" and parts[3] not in _OPS:
        ids.append(unquote(parts[3]))
    from farm_addons import activity
    activity.record(name, ids, "log")


def _loop():
    while True:
        try:
            container = None
            try:
                from farm_addons import qdrant
                container = qdrant.settings().get("container")
            except Exception:
                container = None
            docker = shutil.which("docker") or shutil.which("docker.exe")
            if not docker or not container:
                time.sleep(10)
                continue
            proc = subprocess.Popen(
                [docker, "logs", "-f", "--tail", "0", container],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1)
            try:
                for line in proc.stdout:
                    try:
                        _handle(line)
                    except Exception:
                        pass
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(3)


def start():
    global _started
    if _started:
        return
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if (os.environ.get("FARM_QDRANT_LOGWATCH_DISABLE") or "").lower() in (
            "1", "true", "yes", "on"):
        return
    with _lock:
        if _started:
            return
        threading.Thread(target=_loop, name="qdrant-logwatch",
                         daemon=True).start()
        _started = True
