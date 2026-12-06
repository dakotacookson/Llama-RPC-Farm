"""Run helper processes without flashing console windows on Windows."""
from __future__ import annotations

import os
import subprocess


def hidden_kwargs() -> dict:
    if os.name != "nt":
        return {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {"creationflags": flags, "startupinfo": si}
