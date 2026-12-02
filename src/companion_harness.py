"""Companion terminal harness broker.

The desktop companion app long-polls the farm for terminal jobs and executes
them on the user's own machine, returning stdout/stderr. When the companion
registers this harness, the farm uses it instead of the Docker Open Terminal
sandbox for that user's Assistant sessions.

Owner = the assistant identity (same hash used by routes/assistant._owner).
Jobs are scoped to the owner that polled; results cannot resolve another
owner's job. A harness is considered connected only while it polls recently.
"""
from __future__ import annotations

import asyncio
import time
import uuid

_QUEUES: dict = {}
_STATE: dict = {}
# job_id -> (owner, asyncio.Future)
_RESULTS: dict = {}

CONNECTED_WINDOW = 45.0
MAX_QUEUE = 100
MAX_OUTPUT = 20000


def _state(owner: str) -> dict:
    st = _STATE.get(owner)
    if st is None:
        st = {"queue": asyncio.Queue(maxsize=MAX_QUEUE), "last_poll": 0.0}
        _STATE[owner] = st
    return st


def set_workspace(owner: str, workspace) -> None:
    _state(owner)["workspace"] = str(workspace or "")[:2000]


def workspace(owner: str) -> str:
    st = _STATE.get(owner)
    return str(st.get("workspace") or "") if st else ""


def connected(owner: str) -> bool:
    st = _STATE.get(owner)
    return bool(st and (time.time() - float(st.get("last_poll") or 0)) < CONNECTED_WINDOW)


async def poll(owner: str, timeout: float = 25.0, workspace=None):
    st = _state(owner)
    st["last_poll"] = time.time()
    if workspace is not None:
        set_workspace(owner, workspace)
    try:
        job = await asyncio.wait_for(st["queue"].get(), timeout=max(1.0, timeout))
    except asyncio.TimeoutError:
        return None
    st["last_poll"] = time.time()
    return job


async def enqueue_job(owner: str, job: dict, timeout: int = 60) -> dict:
    if not connected(owner):
        return {"ok": False,
                "error": ("Companion harness is not connected. "
                          "Open the companion app with the harness enabled.")}
    st = _state(owner)
    job_id = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _RESULTS[job_id] = (owner, fut)
    payload = dict(job or {})
    payload["id"] = job_id
    payload["workspace"] = workspace(owner)
    payload["timeout"] = max(1, int(timeout))
    try:
        st["queue"].put_nowait(payload)
    except asyncio.QueueFull:
        _RESULTS.pop(job_id, None)
        return {"ok": False, "error": "Companion harness queue is full"}
    try:
        res = await asyncio.wait_for(fut, timeout=max(2, int(timeout)) + 15)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "Companion harness timed out"}
    finally:
        _RESULTS.pop(job_id, None)
    return res


async def enqueue(owner: str, command: str, cwd: str = "",
                  timeout: int = 60) -> dict:
    return await enqueue_job(owner, {
        "kind": "terminal", "command": str(command)[:20000],
        "cwd": str(cwd or "")[:1000],
    }, timeout)


def submit(owner: str, job_id: str, exit_code: int, output: str,
           data=None) -> bool:
    ent = _RESULTS.get(job_id)
    if not ent:
        return False
    job_owner, fut = ent
    if job_owner != owner:
        return False
    if not fut.done():
        fut.set_result({
            "ok": True,
            "exit_code": int(exit_code or 0),
            "output": str(output or "")[:MAX_OUTPUT],
            "data": data,
        })
    return True
