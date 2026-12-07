"""Local Omni (standalone mode): LiquidAI LFM3-Omni-2B on the local engine.

One small model for local vision and audio: text, image, video and 16 kHz
audio in; text out (speech out comes with llama.cpp's /v1/realtime and
llama-tts). It runs as a loopback llama-server on the shared local engine
(local_engine: an existing llama.cpp or a hardware-matched prebuilt), so
NVIDIA/AMD/Apple/Intel acceleration needs no per-model GPU stack.

Optional and off by default. Weights: Q4_K_M (1.10 GB) + Q8_0 projector
(0.51 GB) from LiquidAI/LFM3-Omni-2B-GGUF. License: LFM Open License v1.0
(free below USD 10M annual revenue); the UI states it before install.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.request

from . import config, local_engine

REPO = "LiquidAI/LFM3-Omni-2B-GGUF"
MODEL_FILE = "LFM3-Omni-2B-Q4_K_M.gguf"
MMPROJ_FILE = "mmproj-LFM3-Omni-2B-Q8_0.gguf"
MODEL_ID = "lfm3-omni-2b"
PROVIDER_ID = "local-omni"
SIZE_NOTE = "about 1.6 GB (Q4_K_M model + Q8_0 vision/audio projector)"
LICENSE_NOTE = ("LFM Open License v1.0: free for individuals and organizations "
                "under USD 10M annual revenue.")
_LOCK = threading.Lock()
_PROC = None
_ERR = ""


def base_dir() -> str:
    return os.path.join(config.config_dir(), "omni")


def _path(name: str) -> str:
    return os.path.join(base_dir(), name)


def _state() -> dict:
    try:
        with open(_path("state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(st: dict):
    os.makedirs(base_dir(), exist_ok=True)
    tmp = _path("state.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, _path("state.json"))


def installed() -> bool:
    return all(os.path.isfile(_path(n)) for n in (MODEL_FILE, MMPROJ_FILE))


def _free_port(prefer: int = 0) -> int:
    for port in ([prefer] if prefer else []) + [0]:
        with socket.socket() as s:
            # keep the saved port across restarts: a just-closed server leaves
            # it in TIME_WAIT, which blocks a plain bind on POSIX (llama-server
            # itself binds with SO_REUSEADDR). Windows does not need this.
            if os.name != "nt":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free loopback port")


def _healthy(port: int, key: str, timeout=2.0) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/health",
                                 headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def running() -> bool:
    st = _state()
    return bool(_PROC is not None and _PROC.poll() is None
                and _healthy(st.get("port", 0), st.get("key", "")))


def base_url() -> str:
    st = _state()
    return f"http://127.0.0.1:{st['port']}/v1" if st.get("port") else ""


def machine_name() -> str:
    try:
        import local_node
        name = local_node.local_hostname()
    except Exception:  # noqa: BLE001
        name = ""
    return (name or socket.gethostname() or "this computer").split(".")[0]


def provider() -> dict:
    """The chat provider entry for the assistant store (OpenAI-compatible)."""
    st = _state()
    # named after the machine: providers sync to the farm account, and a
    # loopback URL only works on the computer that runs the server
    return {"id": PROVIDER_ID, "name": f"Local Omni · {machine_name()}",
            "base_url": base_url(), "api_key": st.get("key", ""),
            "models": [MODEL_ID], "vision_models": [MODEL_ID],
            "model_contexts": {MODEL_ID: 32768}, "kind": "openai",
            "context": 32768}


def status() -> dict:
    eng = local_engine.status()
    return {"installed": installed(), "running": running(),
            "enabled": bool(_state().get("enabled")), "model": MODEL_ID,
            "base_url": base_url(), "machine": machine_name(),
            "engine": eng, "size": SIZE_NOTE,
            "license": LICENSE_NOTE, "error": _ERR}


def start(timeout: float = 180.0) -> dict:
    """Start (or adopt) the loopback llama-server for Omni."""
    global _PROC, _ERR
    with _LOCK:
        if not installed():
            return {"ok": False, "error": "Local Omni is not installed"}
        st = _state()
        if _PROC is not None and _PROC.poll() is None and \
                _healthy(st.get("port", 0), st.get("key", "")):
            return {"ok": True, "already": True}
        exe = local_engine.exe()
        if not exe:
            _ERR = f"needs llama.cpp b{local_engine.MIN_BUILD}+ (install the local engine)"
            return {"ok": False, "error": _ERR}
        st["key"] = st.get("key") or secrets.token_urlsafe(24)
        st["port"] = _free_port(int(st.get("port") or 0))
        st["enabled"] = True
        _save_state(st)
        cmd = [exe, "-m", _path(MODEL_FILE), "--mmproj", _path(MMPROJ_FILE),
               "--host", "127.0.0.1", "--port", str(st["port"]),
               "--api-key", st["key"], "--alias", MODEL_ID,
               "--reasoning", "off", "--no-webui", "-c", "32768"]
        log = open(_path("server.log"), "ab")
        _PROC = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, cwd=os.path.dirname(exe),
                                 **local_engine._hidden())
        log.close()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _PROC.poll() is not None:
                _ERR = f"llama-server exited ({_PROC.returncode}); see {_path('server.log')}"
                return {"ok": False, "error": _ERR}
            if _healthy(st["port"], st["key"]):
                _ERR = ""
                return {"ok": True, "port": st["port"]}
            time.sleep(0.5)
        stop()
        _ERR = f"llama-server did not become ready in {int(timeout)}s"
        return {"ok": False, "error": _ERR}


def stop(disable: bool = False):
    global _PROC
    p, _PROC = _PROC, None
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            p.kill()
    if disable:
        st = _state()
        st["enabled"] = False
        _save_state(st)


def autostart():
    """Sidecar startup: bring Omni back if the user had it on."""
    if installed() and _state().get("enabled"):
        threading.Thread(target=start, name="local-omni", daemon=True).start()


def install_events():
    """NDJSON-ready progress: engine (if needed), weights, then start."""
    global _ERR
    os.makedirs(base_dir(), exist_ok=True)
    try:
        if not local_engine.exe():
            yield {"event": "log", "message": "Setting up the local engine (llama.cpp) first…"}
            last = {}
            for ev in local_engine.install_events():
                last = ev
                if ev.get("event") != "done":
                    yield ev
            if not last.get("ok"):
                raise RuntimeError(last.get("error") or "local engine install failed")
        else:
            f = local_engine.find()
            yield {"event": "log", "message": f"Using llama.cpp b{f['build']} ({f['source']}): {f['exe']}"}
        for name in (MODEL_FILE, MMPROJ_FILE):
            if os.path.isfile(_path(name)):
                yield {"event": "log", "message": f"{name} already downloaded"}
                continue
            yield {"event": "log", "message": f"Downloading {name}…"}
            url = f"https://huggingface.co/{REPO}/resolve/main/{name}"
            yield from local_engine._download(url, _path(name))
        yield {"event": "log", "message": "Starting Local Omni…"}
        r = start()
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "start failed")
        _ERR = ""
        yield {"event": "log", "message": f"Local Omni is running at {base_url()}"}
        yield {"event": "done", "ok": True, "status": status()}
    except Exception as e:  # noqa: BLE001
        _ERR = str(e)
        yield {"event": "log", "message": f"Install failed: {e}"}
        yield {"event": "done", "ok": False, "error": _ERR, "status": status()}
