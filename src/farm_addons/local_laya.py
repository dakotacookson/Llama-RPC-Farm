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
                return [p, "-3"] if name == "py" else [p]
    for name in ("python3", "python"):
        p = shutil.which(name)
        if p:
            return [p]
    return []


def _hidden():
    try:
        from subprocess_hidden import hidden_kwargs
        return hidden_kwargs()
    except Exception:  # noqa: BLE001
        return {}


# Probe with find_spec, not "import laya": importing pulls in torch, which on
# a cold Windows start can take longer than the timeout and made an installed
# Laya look missing.
_PROBE = ("import importlib.util as u, importlib.metadata as m, sys\n"
          "s = u.find_spec('laya')\n"
          "v = ''\n"
          "try: v = m.version('laya')\n"
          "except Exception: pass\n"
          "print(('1' if s else '0') + '|' + v + '|' + sys.executable)")


def _probe(py: str) -> tuple:
    """(has_laya, version, interpreter) for a python, without importing laya."""
    if not py or not os.path.isfile(py):
        return False, "", ""
    try:
        r = subprocess.run([py, "-c", _PROBE], capture_output=True, text=True,
                           timeout=30, **_hidden())
        out = (r.stdout or "").strip().splitlines()
        parts = out[-1].split("|", 2) if out else []
        if r.returncode == 0 and len(parts) == 3 and parts[0] == "1":
            return True, parts[1], parts[2]
    except Exception:  # noqa: BLE001
        pass
    return False, "", ""


def _has_laya(py: str) -> bool:
    return _probe(py)[0]


def _system_python() -> str:
    boot = _bootstrap()
    return boot[0] if boot else ""


_CACHE = {"at": 0.0, "found": None}


def _find(fresh: bool = False) -> dict:
    """Where Laya is installed: {python, source, version} or {} if not.
    Cached for a minute; status polls must not spawn pythons each time."""
    import time
    now = time.time()
    if not fresh and _CACHE["found"] is not None and now - _CACHE["at"] < 60:
        return _CACHE["found"]
    found = {}
    for source, py in (("venv", _venv_python()), ("system", _system_python())):
        ok, ver, exe = _probe(py)
        if ok:
            found = {"python": exe or py, "source": source, "version": ver}
            break
    _CACHE.update(at=now, found=found)
    return found


def _python() -> str:
    return _find().get("python", "")


def installed() -> bool:
    return bool(_python())


def status() -> dict:
    f = _find()
    return {"model": MODEL_ID, "installed": bool(f), "dir": base_dir(),
            "python": f.get("python", ""), "source": f.get("source", ""),
            "version": f.get("version", ""), "error": _ERR}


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
    existing = _find(fresh=True).get("python", "")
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
                                text=True, bufsize=1, **_hidden())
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
                            text=True, bufsize=1, **_hidden())
    for line in proc.stdout:
        yield {"event": "log", "message": line.rstrip()}
    if proc.wait() != 0:
        _ERR = "pip install failed"
        yield {"event": "done", "ok": False, "error": _ERR, "status": status()}
        return
    _write_worker()
    _ERR = ""
    _CACHE["found"] = None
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
                             text=True, bufsize=1, **_hidden())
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
