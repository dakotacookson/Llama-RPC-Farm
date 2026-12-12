"""Companion harness broker (multi-machine).

Each desktop companion registers a stable harness id while polling. Jobs route
to the user's selected harness, falling back to any connected harness. A
harness is connected only while it polls recently.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid

# Companion harness ids are crypto.randomUUID() values. Only such an id may be
# re-selected while offline (a placeholder) so a saved machine backend
# survives a farm restart without letting arbitrary strings become backends.
_HARNESS_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I)

_STATE: dict = {}
_RESULTS: dict = {}
_JOB_EVENTS: dict = {}   # job_id -> callback(event)
_WS_SENDERS: dict = {}
_WS_CLOSERS: dict = {}

CONNECTED_WINDOW = 8.0
# The farm pings an idle WS every ~20s and the companion answers. Three missed
# pings means the socket is half-open (common after sleep/VPN loss); treat it as
# offline instead of trusting a stale ws_connected flag forever.
WS_STALE_SECONDS = 65.0
# How long a harness that stopped answering jobs is considered offline before
# it may be selected again. A successful poll/WS registration clears it early.
DEGRADED_SECONDS = 45.0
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
             "platform": "", "arch": "", "version": "",
             "backends": [],
             "degraded_until": 0.0, "last_error": ""}
        st["harnesses"][hid] = h
    return h


def _parse_backends(value) -> list:
    """Normalize the backends a companion advertises (JSON string or list)."""
    if value is None:
        return []
    if isinstance(value, str):
        txt = value.strip()
        if not txt:
            return []
        try:
            import json
            value = json.loads(txt)
        except Exception:
            return []
    if not isinstance(value, list):
        return []
    out = []
    for b in value[:32]:
        if not isinstance(b, dict):
            continue
        did = str(b.get("definition") or b.get("id") or "").strip()[:80]
        if not did:
            continue
        caps = b.get("capabilities")
        out.append({
            "definition": did,
            "version": str(b.get("version") or "")[:60],
            "auth": str(b.get("auth") or "unknown")[:40],
            "account": str(b.get("account") or "")[:200],
            "capabilities": caps if isinstance(caps, dict) else {},
            "platform": str(b.get("platform") or "")[:40],
        })
    return out


def _clear_degraded(h) -> None:
    if not h:
        return
    h["degraded_until"] = 0.0
    h["last_error"] = ""


def _connected_at(h: dict) -> bool:
    now = time.time()
    if not h:
        return False
    # A harness that timed out on a control job is offline until it proves it
    # is alive again by polling/connecting; being "recently seen" is not enough.
    if float(h.get("degraded_until") or 0) > now:
        return False
    if h.get("ws_connected"):
        return (now - float(h.get("last_poll") or 0)) < WS_STALE_SECONDS
    if float(h.get("polling_until") or 0) > now:
        return True
    return (now - float(h.get("last_poll") or 0)) < CONNECTED_WINDOW


def _sweep_stale(owner: str) -> None:
    """Close half-open WS channels so the companion's watchdog reconnects."""
    st = _STATE.get(owner) or {}
    now = time.time()
    for hid, h in list((st.get("harnesses") or {}).items()):
        if not h.get("ws_connected"):
            continue
        if now - float(h.get("last_poll") or 0) < WS_STALE_SECONDS:
            continue
        h["ws_connected"] = False
        _WS_SENDERS.pop((owner, hid), None)
        closer = _WS_CLOSERS.pop((owner, hid), None)
        if closer is not None:
            try:
                closer()
            except Exception:
                pass


def harnesses(owner: str, include_offline: bool = False) -> list:
    _sweep_stale(owner)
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
                    "version": str(h.get("version") or ""),
                    "backends": list(h.get("backends") or []),
                    "connected": live,
                    # Alias kept in sync for clients (e.g. the Go TUI) that
                    # read an ``online`` field; ``connected`` stays canonical.
                    "online": live,
                    "degraded": float(h.get("degraded_until") or 0) > time.time(),
                    "last_error": str(h.get("last_error") or ""),
                    "selected": hid == (st.get("selected") or "")})
    return out


def mark_unresponsive(owner: str, harness_id: str | None = None,
                      reason: str = "") -> str:
    """Take a wedged harness out of routing until it re-registers.

    Drops the live WS sender so the companion's channel actually closes and it
    reconnects, and marks the harness degraded/offline. The selection is kept:
    a transient job timeout must not silently drop the user's machine backend
    (the TUI would then lose it and fall back to the sandbox). New turns see
    the harness as offline until the next successful poll/WS clears it.
    """
    st = _owner_state(owner)
    hid = str(harness_id or st.get("selected") or DEFAULT_ID)
    h = st["harnesses"].get(hid)
    if h is None:
        return ""
    h["degraded_until"] = time.time() + DEGRADED_SECONDS
    h["last_error"] = str(reason or "companion did not answer")[:300]
    h["ws_connected"] = False
    h["polling_until"] = 0.0
    h["last_poll"] = 0.0
    _WS_SENDERS.pop((owner, hid), None)
    closer = _WS_CLOSERS.pop((owner, hid), None)
    if closer is not None:
        # Force the companion's channel closed so it reconnects and re-registers
        # instead of sitting on a half-open socket.
        try:
            closer()
        except Exception:
            pass
    return hid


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
    # Keep a placeholder for a saved-but-offline harness so a chat's machine
    # backend survives a farm restart / an offline companion and is restored
    # as soon as that harness re-registers with the same id. Only UUID-shaped
    # ids qualify; arbitrary strings still fail like before.
    if hid not in st["harnesses"]:
        if not _HARNESS_ID_RE.match(hid):
            return False
        _harness(owner, hid)
    st["selected"] = hid
    return True


def _active_harness(owner: str, harness_id: str | None = None):
    _sweep_stale(owner)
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


async def wait_connected(owner: str, harness_id: str | None = None,
                         timeout: float = 10.0) -> bool:
    """Wait briefly for a reconnecting harness instead of failing instantly."""
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        if connected(owner, harness_id):
            return True
        if time.time() >= deadline:
            return False
        await asyncio.sleep(0.5)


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
               arch: str = "", version: str = "", backends=None):
    hid = str(harness_id or DEFAULT_ID)[:120]
    st = _owner_state(owner)
    h = _harness(owner, hid)
    _clear_degraded(h)
    h["last_poll"] = time.time()
    h["polling_until"] = time.time() + max(1.0, timeout) + 2.0
    if harness_name:
        h["name"] = str(harness_name)[:120]
    if workspace is not None and not h.get("workspace_locked"):
        set_workspace(owner, workspace, hid)
    if platform:
        h["platform"] = str(platform)[:40]
        h["arch"] = str(arch or "")[:40]
    if version:
        h["version"] = str(version)[:40]
    if backends is not None:
        h["backends"] = _parse_backends(backends)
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


def register_ws(owner: str, harness_id: str, sender, closer=None) -> None:
    key = (owner, str(harness_id))
    _WS_SENDERS[key] = sender
    if closer is not None:
        _WS_CLOSERS[key] = closer


def unregister_ws(owner: str, harness_id: str) -> None:
    key = (owner, str(harness_id))
    _WS_SENDERS.pop(key, None)
    _WS_CLOSERS.pop(key, None)


async def broadcast_event(owner: str, event: dict) -> None:
    st = _STATE.get(owner) or {}
    for (own, hid), sender in list(_WS_SENDERS.items()):
        if own != owner:
            continue
        h = (st.get("harnesses") or {}).get(hid)
        if not _connected_at(h):
            continue
        try:
            await sender({"type": "event", "event": event})
        except Exception:
            pass


def connect_ws(owner: str, harness_id: str, name: str = "",
               workspace: str = "", platform: str = "",
               arch: str = "", version: str = "", backends=None) -> None:
    h = _harness(owner, harness_id)
    _clear_degraded(h)
    h["ws_connected"] = True
    h["last_poll"] = time.time()
    if name:
        h["name"] = str(name)[:120]
    if workspace is not None and not h.get("workspace_locked"):
        h["workspace"] = str(workspace or "")[:2000]
    if platform:
        h["platform"] = str(platform)[:40]
        h["arch"] = str(arch or "")[:40]
    if version:
        h["version"] = str(version)[:40]
    if backends is not None:
        h["backends"] = _parse_backends(backends)
    st = _owner_state(owner)
    if not st.get("selected"):
        st["selected"] = str(harness_id)


def disconnect_ws(owner: str, harness_id: str) -> None:
    h = _harness(owner, harness_id)
    h["ws_connected"] = False
    h["last_poll"] = time.time()


def touch_ws(owner: str, harness_id: str) -> None:
    h = _harness(owner, harness_id)
    # A live ping proves the socket recovered; clear a transient
    # "unresponsive" mark without waiting for a full reconnect.
    _clear_degraded(h)
    h["last_poll"] = time.time()


async def next_ws_job(owner: str, harness_id: str, timeout: float = 20.0):
    h = _harness(owner, harness_id)
    try:
        job = await asyncio.wait_for(h["queue"].get(), timeout=max(1.0, timeout))
    except asyncio.TimeoutError:
        return None
    _clear_degraded(h)
    h["last_poll"] = time.time()
    return job


def register_job_events(job_id: str, cb) -> None:
    if job_id and callable(cb):
        _JOB_EVENTS[str(job_id)] = cb


def unregister_job_events(job_id: str) -> None:
    _JOB_EVENTS.pop(str(job_id or ""), None)


async def dispatch_job_event(owner: str, job_id: str, event) -> None:
    """Deliver a streamed companion/job event (e.g. an ACP frame) to the
    waiter registered for that job id."""
    cb = _JOB_EVENTS.get(str(job_id or ""))
    if cb is None:
        return
    try:
        out = cb(event)
        if asyncio.iscoroutine(out):
            await out
    except Exception:
        pass


async def enqueue_job(owner: str, job: dict, timeout: int = 60,
                      harness_id: str | None = None,
                      wait: float | None = None,
                      on_event=None) -> dict:
    h = _active_harness(owner, harness_id)
    if h is None:
        return {"ok": False, "executed": False,
                "error": ("Companion harness is not connected. "
                          "Open the companion app with the harness enabled.")}
    st = _owner_state(owner)
    hid = next((k for k, v in st["harnesses"].items() if v is h), "")
    job_id = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _RESULTS[job_id] = (owner, fut, hid)
    if on_event is not None:
        register_job_events(job_id, on_event)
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
        return {"ok": False, "executed": False,
                "error": "Companion harness queue is full",
                "harness_id": hid}
    wait_s = (float(wait) if wait is not None
              else float(max(2, int(timeout)) + 15))
    try:
        res = await asyncio.wait_for(fut, timeout=max(0.2, wait_s))
    except asyncio.TimeoutError:
        mark_unresponsive(owner, hid, "job timed out; harness reset")
        return {"ok": False, "executed": False,
                "error": "Companion harness timed out",
                "harness_id": hid, "retryable": True}
    finally:
        _RESULTS.pop(job_id, None)
        unregister_job_events(job_id)
    _clear_degraded(h)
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
    job_owner, fut = ent[0], ent[1]
    hid = ent[2] if len(ent) > 2 else ""
    if job_owner != owner:
        return False
    if not fut.done():
        code = int(exit_code or 0)
        err = ""
        if isinstance(data, dict):
            err = str(data.get("error") or "")
        # ``ok`` means the command exited 0 (kept for existing callers).
        # ``executed`` means the harness actually ran the job and returned a
        # result — a non-zero exit is a command failure, not a harness
        # failure. Callers that talk to a human must use ``executed`` to tell
        # "the companion is broken" apart from "your command failed".
        fut.set_result({
            "ok": code == 0,
            "success": code == 0,
            "executed": True,
            "exit_code": code,
            "output": str(output or "")[:MAX_OUTPUT],
            "data": data,
            "error": err,
        })
    if hid:
        _clear_degraded(_owner_state(owner)["harnesses"].get(hid))
    return True
