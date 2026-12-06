"""Admin-only native shell on the farm host.

This is intentionally separate from the Open Terminal Docker sandbox. It runs
as the farm service user, with no privilege escalation, and is only exposed
when the caller is an admin.
"""
from __future__ import annotations

import os
import subprocess

MAX_OUTPUT = 20000


def run_command(command: str, cwd: str = "", timeout: int = 120) -> dict:
    cmd = str(command or "").strip()
    if not cmd:
        return {"ok": False, "error": "missing command"}
    workdir = str(cwd or "").strip()
    if workdir and not os.path.isdir(workdir):
        return {"ok": False, "error": f"cwd does not exist: {workdir}"}
    is_win = os.name == "nt"
    argv = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd]
            if is_win else ["/bin/bash", "-lc", cmd])
    try:
        r = subprocess.run(
            argv, cwd=workdir or None, capture_output=True, text=True,
            timeout=max(1, min(int(timeout or 120), 600)),
        )
        out = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
        return {"ok": r.returncode == 0, "exit_code": r.returncode,
                "output": out[:MAX_OUTPUT]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": 124,
                "output": f"[timeout after {max(1, min(int(timeout or 120), 600))}s]"}
    except Exception as e:
        return {"ok": False, "exit_code": 1, "output": str(e)[:2000]}
