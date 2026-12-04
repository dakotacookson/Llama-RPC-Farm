"""Companion harness broker (multi-machine).

Each desktop companion registers a stable harness id while polling. Jobs route
to the user's selected harness, falling back to any connected harness. A
harness is connected only while it polls recently.
"""
from __future__ import annotations

import asyncio
import time
import uuid

_STATE: dict = {}
_RESULTS: dict = {}
_WS_SENDERS: dict = {}

CONNECTED_WINDOW = 8.0
MAX_QUEUE = 100
MAX_OUTPUT = 20000
DEFAULT_ID = "default"


def _owner_state(owner: str) -> dict:
    st = _STATE.get(owner)
    if st is None:
        st = {"harnesses": {}, "selected": ""}
        _STATE[owner] = st
    return st


def _harness(owner: str, harness_id: str | None = None) -> dict:
    st = _owner_state(owner)
    hid = str(harness_id or st.get("selected") or DEFAULT_ID)
    h = st["harnesses"].get(hid)
    if h is None:
        h = {"queue": asyncio.Queue(maxsize=MAX_QUEUE),
             "last_poll": 0.0, "workspace": "", "name": hid,
             "platform": "", "arch": ""}
        st["harnesses"][hid] = h
    return h


def _connected_at(h: dict) -> bool:
    now = time.time()
    if not h:
        return False
    if h.get("ws_connected"):
        return True
    if float(h.get("polling_until") or 0) > now:
        return True
    return (now - float(h.get("last_poll") or 0)) < CONNECTED_WINDOW


def harnesses(owner: str, include_offline: bool = False) -> list:
    st = _STATE.get(owner) or {}
    out = []
    for hid, h in (st.get("harnesses") or {}).items():
        live = _connected_at(h)
        if not live and not include_offline:
            continue
        out.append({"id": hid, "name": h.get("name") or hid,
                    "workspace": str(h.get("workspace") or ""),
                    "platform": str(h.get("platform") or ""),
                    "arch": str(h.get("arch") or ""),
                    "connected": live,
                    # Alias kept in sync for clients (e.g. the Go TUI) that
                    # read an ``online`` field; ``connected`` stays canonical.
                    "online": live,
                    "selected": hid == (st.get("selected") or "")})
    return out


def selected(owner: str) -> str:
    return str((_STATE.get(owner) or {}).get("selected") or "")


def remove(owner: str, harness_id: str) -> bool:
    st = _owner_state(owner)
    hid = str(harness_id or "").strip()
    if not hid or hid not in st["harnesses"]:
        return False
    st["harnesses"].pop(hid, None)
    if st.get("selected") == hid:
        st["selected"] = "none"
    return True


def select(owner: str, harness_id: str) -> bool:
    st = _owner_state(owner)
    hid = str(harness_id or "").strip()
    if hid in ("", "none"):
        st["selected"] = "none"
        return True
    if hid not in st["harnesses"]:
        return False
    st["selected"] = hid
    return True


def _active_harness(owner: str, harness_id: str | None = None):
    st = _owner_state(owner)
    if harness_id:
        h = st["harnesses"].get(str(harness_id))
        return h if _connected_at(h) else None
    sel = st.get("selected") or ""
    if sel == "none":
        return None
    if sel:
        h = st["harnesses"].get(sel)
        if _connected_at(h):
            return h
        # A selected desktop went offline; do not silently route to another.
        return None
    for h in st["harnesses"].values():
        if _connected_at(h):
            return h
    return None


def active(owner: str, harness_id: str | None = None):
    return _active_harness(owner, harness_id)


def connected(owner: str, harness_id: str | None = None) -> bool:
    return _active_harness(owner, harness_id) is not None


def set_workspace(owner: str, workspace, harness_id: str = DEFAULT_ID,
                  lock: bool | None = None) -> None:
    h = _harness(owner, harness_id)
    h["workspace"] = str(workspace or "")[:2000]
    if lock is not None:
        h["workspace_locked"] = bool(lock)


def workspace(owner: str, harness_id: str | None = None) -> str:
    h = _active_harness(owner, harness_id)
    return str(h.get("workspace") or "") if h else ""


async def poll(owner: str, timeout: float = 25.0, workspace=None,
               harness_id: str | None = None,
               harness_name: str | None = None, platform: str = "",
               arch: str = ""):
    hid = str(harness_id or DEFAULT_ID)[:120]
    st = _owner_state(owner)
    h = _harness(owner, hid)
    h["last_poll"] = time.time()
    h["polling_until"] = time.time() + max(1.0, timeout) + 2.0
    if harness_name:
        h["name"] = str(harness_name)[:120]
    if workspace is not None and not h.get("workspace_locked"):
        set_workspace(owner, workspace, hid)
    if platform:
        h["platform"] = str(platform)[:40]
        h["arch"] = str(arch or "")[:40]
    if not st.get("selected"):
        st["selected"] = hid
    try:
        job = await asyncio.wait_for(h["queue"].get(), timeout=max(1.0, timeout))
    except asyncio.TimeoutError:
        h["polling_until"] = 0.0
        h["last_poll"] = time.time()
        return None
    h["polling_until"] = 0.0
    h["last_poll"] = time.time()
    return job


def register_ws(owner: str, harness_id: str, sender) -> None:
    _WS_SENDERS[(owner, str(harness_id))] = sender


def unregister_ws(owner: str, harness_id: str) -> None:
    _WS_SENDERS.pop((owner, str(harness_id)), None)


async def broadcast_event(owner: str, event: dict) -> None:
    for (own, _hid), sender in list(_WS_SENDERS.items()):
        if own != owner:
            continue
        try:
            await sender({"type": "event", "event": event})
        except Exception:
            pass


def connect_ws(owner: str, harness_id: str, name: str = "",
               workspace: str = "", platform: str = "",
               arch: str = "") -> None:
    h = _harness(owner, harness_id)
    h["ws_connected"] = True
    h["last_poll"] = time.time()
    if name:
        h["name"] = str(name)[:120]
    if workspace is not None and not h.get("workspace_locked"):
        h["workspace"] = str(workspace or "")[:2000]
    if platform:
        h["platform"] = str(platform)[:40]
        h["arch"] = str(arch or "")[:40]
    st = _owner_state(owner)
    if not st.get("selected"):
        st["selected"] = str(harness_id)


def disconnect_ws(owner: str, harness_id: str) -> None:
    h = _harness(owner, harness_id)
    h["ws_connected"] = False
    h["last_poll"] = time.time()


def touch_ws(owner: str, harness_id: str) -> None:
    h = _harness(owner, harness_id)
    h["last_poll"] = time.time()


async def next_ws_job(owner: str, harness_id: str, timeout: float = 20.0):
    h = _harness(owner, harness_id)
    try:
        job = await asyncio.wait_for(h["queue"].get(), timeout=max(1.0, timeout))
    except asyncio.TimeoutError:
        return None
    h["last_poll"] = time.time()
    return job


async def enqueue_job(owner: str, job: dict, timeout: int = 60,
                      harness_id: str | None = None) -> dict:
    h = _active_harness(owner, harness_id)
    if h is None:
        return {"ok": False,
                "error": ("Companion harness is not connected. "
                          "Open the companion app with the harness enabled.")}
    job_id = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _RESULTS[job_id] = (owner, fut)
    payload = dict(job or {})
    payload["id"] = job_id
    ws = str(h.get("workspace") or "")
    if not payload.get("workspace"):
        payload["workspace"] = ws
    payload["timeout"] = max(1, int(timeout))
    try:
        h["queue"].put_nowait(payload)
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
                  timeout: int = 60, harness_id: str | None = None) -> dict:
    return await enqueue_job(owner, {
        "kind": "terminal", "command": str(command)[:20000],
        "cwd": str(cwd or "")[:1000],
    }, timeout, harness_id=harness_id)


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
