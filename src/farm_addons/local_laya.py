"""Optional local Laya decision model for standalone mode.

Laya is a Python package (Apache-2.0) but pulls torch/transformers and a
0.8B reader, so it is not bundled in the sidecar. It lives in an isolated venv
under the profile data dir, downloads its checkpoint on first use, and runs as
a local worker process. Absent/failed Laya simply falls back to the chat model
or heuristics.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading

from . import config

MODEL_ID = "local:laya"
_LOCK = threading.RLock()
_PROC = None
_ERR = ""

_WORKER = r'''
import json, sys
from laya import Router
router = Router()
for line in sys.stdin:
    try:
        q = json.loads(line)
        options = [str(o) for o in q.get("options") or []][:8]
        questions = {"route": {"type": "choice",
            "instructions": str(q.get("question") or ""),
            "criteria": {o: None for o in options}}}
        res = router.predict(str(q.get("state") or ""), questions)
        ans = (res.get("answers") or {}).get("route") or {}
        probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
        confidence = ans.get("confidence")
        if confidence is None and probs:
            confidence = max(v for v in probs.values() if isinstance(v, (int, float)))
        print(json.dumps({"choice": ans.get("choice"), "confidence": confidence or 0.0,
                          "probabilities": probs, "route": res.get("routing") or {}}), flush=True)
    except Exception as e:
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
'''


def base_dir() -> str:
    return os.path.join(config.config_dir(), "laya")


def venv_dir() -> str:
    return os.path.join(base_dir(), "venv")


def _venv_python() -> str:
    if os.name == "nt":
        return os.path.join(venv_dir(), "Scripts", "python.exe")
    return os.path.join(venv_dir(), "bin", "python")


def _bootstrap() -> list:
    override = str(os.environ.get("FARM_LAYA_PYTHON") or "").strip()
    if override:
        return [override]
    if os.name == "nt":
        for name in ("py", "python"):
            p = shutil.which(name)
            if p:
                return [p, "-3.12"] if name == "py" else [p]
    for name in ("python3", "python"):
        p = shutil.which(name)
        if p:
            return [p]
    return []


def _has_laya(py: str) -> bool:
    if not py or not os.path.isfile(py):
        return False
    try:
        r = subprocess.run([py, "-c", "import laya"], capture_output=True,
                           timeout=20)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _system_python() -> str:
    boot = _bootstrap()
    return boot[0] if boot else ""


def _python() -> str:
    venv = _venv_python()
    if _has_laya(venv):
        return venv
    syspy = _system_python()
    return syspy if _has_laya(syspy) else ""


def installed() -> bool:
    return bool(_python())


def status() -> dict:
    return {"model": MODEL_ID, "installed": installed(),
            "dir": base_dir(), "error": _ERR}


def _write_worker() -> str:
    worker = os.path.join(base_dir(), "worker.py")
    os.makedirs(base_dir(), exist_ok=True)
    with open(worker, "w", encoding="utf-8") as f:
        f.write(_WORKER)
    return worker


def install_events():
    """NDJSON-ready install progress, including an existing system Laya."""
    global _ERR
    os.makedirs(base_dir(), exist_ok=True)
    existing = _python()
    if existing:
        _write_worker()
        yield {"event": "log", "message": f"Laya already installed: {existing}"}
        yield {"event": "done", "ok": True, "already": True, "status": status()}
        return
    boot = _bootstrap()
    if not boot:
        msg = "no system Python found; install Python 3.10+ first"
        _ERR = msg
        yield {"event": "log", "message": msg}
        yield {"event": "done", "ok": False, "error": msg, "status": status()}
        return
    py = _venv_python()
    if not os.path.isfile(py):
        yield {"event": "log", "message": "Creating isolated venv…"}
        proc = subprocess.Popen(boot + ["-m", "venv", venv_dir()],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
        for line in proc.stdout:
            yield {"event": "log", "message": line.rstrip()}
        if proc.wait() != 0 or not os.path.isfile(py):
            _ERR = "venv creation failed"
            yield {"event": "done", "ok": False, "error": _ERR, "status": status()}
            return
    yield {"event": "log", "message": "Installing laya + torch + transformers…"}
    proc = subprocess.Popen([py, "-m", "pip", "install",
                             "--disable-pip-version-check", "laya"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    for line in proc.stdout:
        yield {"event": "log", "message": line.rstrip()}
    if proc.wait() != 0:
        _ERR = "pip install failed"
        yield {"event": "done", "ok": False, "error": _ERR, "status": status()}
        return
    _write_worker()
    _ERR = ""
    yield {"event": "log", "message": "Local Laya installed; checkpoint downloads on first decision."}
    yield {"event": "done", "ok": True, "status": status()}


def install() -> dict:
    last = {}
    for item in install_events():
        last = item
    return last if last.get("event") == "done" else {"ok": False, "error": "install failed"}


def _ensure_worker():
    global _PROC
    if _PROC is not None and _PROC.poll() is None:
        return _PROC
    py = _python()
    worker = os.path.join(base_dir(), "worker.py")
    if not py or not os.path.isfile(worker):
        raise RuntimeError("local Laya is not installed (Harness Settings → Local)")
    _PROC = subprocess.Popen([py, worker], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, bufsize=1)
    return _PROC


def predict(state: str, question: str, options: list) -> dict:
    with _LOCK:
        proc = _ensure_worker()
        proc.stdin.write(json.dumps({"state": state, "question": question,
                                     "options": options}) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("local Laya worker exited")
        out = json.loads(line)
        if out.get("error"):
            raise RuntimeError(out["error"])
        return out
