"""Background sync worker of a standalone sidecar (phase 8, spec §9.1).

The laptop stays local-first: the Harness always talks to its own sidecar,
and this worker pushes and pulls with the paired farm whenever it can reach
it (every 30 s, on demand, and right after pairing). Offline it does
nothing and loses nothing: the outbox is derived from the sync index, so
edits made during any length of disconnect go up on the next connection.

Pairing state lives in ``<data dir>/sync.json`` (0600). The farm API key is
stored encrypted with the install's vault key, never in plaintext.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import ssl
import threading
import time

import httpx

import standalone
import sync_core

STATE_FILE = "sync.json"
INTERVAL = 30.0   # seamless local <-> farm: keep the local copy close
MAX_BACKOFF = 120.0   # offline: a returning farm is picked up within 2 min (the companion also wakes it at once)
_STATE_LOCK = threading.Lock()
_TASK = None
_WAKE: asyncio.Event | None = None


def _path() -> str:
    return os.path.join(os.environ.get("LLAMA_FARM_DATA_DIR") or "", STATE_FILE)


def load_state() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(s: dict) -> None:
    with _STATE_LOCK:
        tmp = _path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _path())


def _update_state(**fields) -> dict:
    s = load_state()
    s.update(fields)
    _save_state(s)
    return s


def local_ident() -> sync_core.Ident:
    key = standalone.profile_key()
    owner = hashlib.sha256(("assistant:" + key).encode()).hexdigest()[:16]
    return sync_core.Ident(owner, key)


def _farm_key(s: dict) -> str:
    import secrets_vault
    try:
        return secrets_vault.decrypt_value(s.get("key_enc") or "") or ""
    except Exception:  # noqa: BLE001
        return ""


# ------------------------------------------------------------------ TLS pin

class PinMismatch(ssl.SSLError):
    pass


def _pinned_context(pin: str, seen: dict) -> ssl.SSLContext:
    """Check the farm certificate's SHA-256 inside the handshake, before any
    request bytes (the API key) are sent. Without a pin the certificate must
    pass normal CA + hostname verification (a self-signed farm is paired with
    the pin the user confirmed in the companion or TUI)."""
    want = (pin or "").strip().lower().replace(":", "")
    ctx = ssl.create_default_context()
    if want:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    def check(obj):
        der = obj.getpeercert(binary_form=True) or b""
        got = hashlib.sha256(der).hexdigest()
        seen["pin"] = got
        if want and got != want:
            raise PinMismatch(f"farm certificate fingerprint changed: {got}")

    class _Obj(ssl.SSLObject):
        def do_handshake(self):
            super().do_handshake()
            check(self)

    class _Sock(ssl.SSLSocket):
        def do_handshake(self, *a, **k):
            super().do_handshake(*a, **k)
            check(self)

    ctx.sslobject_class = _Obj
    ctx.sslsocket_class = _Sock
    return ctx


def _client(url: str, pin: str, seen: dict, timeout: float = 60.0):
    verify = _pinned_context(pin, seen) if url.startswith("https://") else True
    return httpx.Client(verify=verify, timeout=httpx.Timeout(timeout, connect=10.0),
                        follow_redirects=False)


def _check_url(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ValueError("farm URL must start with http:// or https://")
    return url


# ------------------------------------------------------------------ actions

def pair(url: str, key: str, pin: str = "") -> dict:
    """Verify the farm accepts this key for sync, then store the pairing."""
    import secrets_vault
    url = _check_url(url)
    key = str(key or "").strip()
    if not key:
        raise ValueError("an API key is required")
    seen: dict = {}
    with _client(url, pin, seen, timeout=20.0) as c:
        r = c.post(url + "/api/assistant/sync",
                   headers={"Authorization": "Bearer " + key},
                   json={"v": 1, "device": sync_core.device_id(),
                         "cursor": 9e18, "now": time.time(), "changes": []})
    if r.status_code in (401, 403):
        raise PermissionError("the farm rejected this key")
    if r.status_code == 404:
        raise RuntimeError("this farm does not support sync yet; update it")
    r.raise_for_status()
    prev = load_state()
    prev = prev.get("left") or prev
    key_fp = hashlib.sha256(key.encode()).hexdigest()[:16]
    # a different farm or a different user there: adopt from scratch (§9.1)
    fresh = prev.get("farm_url") != url or prev.get("key_fp") != key_fp
    s = {"farm_url": url, "key_enc": secrets_vault.encrypt_value(key),
         "key_fp": key_fp,
         "pin": pin or "", "paired_at": time.time(),
         "farm_label": url.split("://", 1)[1]}
    if not fresh:
        s.update({k: prev[k] for k in ("last", "last_stats") if k in prev})
    _save_state(s)
    if fresh:  # a different farm: start from an empty index (first join)
        ident = local_ident()
        with sync_core.owner_lock(ident.owner):
            sync_core.save_index(ident.owner, {"records": {}, "seq": 0.0})
    wake()
    return status()


def unpair() -> dict:
    """Leave the farm: the profile stays usable locally and keeps the sync
    index, so logging in again as the same user resumes; a different user
    re-adopts (see pair)."""
    s = load_state()
    keep = {k: s[k] for k in ("farm_url", "key_fp") if k in s}
    _save_state({"left": keep} if keep else {})
    return status()


def sync_once() -> dict:
    s = load_state()
    if not s.get("farm_url"):
        raise RuntimeError("not paired")
    key = _farm_key(s)
    if not key:
        raise RuntimeError("stored farm key is unreadable; connect again")
    url = s["farm_url"]
    seen: dict = {}
    ident = local_ident()
    with _client(url, s.get("pin", ""), seen) as c:
        def post(body):
            body["v"] = 1
            r = c.post(url + "/api/assistant/sync", json=body,
                       headers={"Authorization": "Bearer " + key})
            if r.status_code in (401, 403):
                raise PermissionError("the farm rejected the stored key")
            r.raise_for_status()
            return r.json()
        auth = {"Authorization": "Bearer " + key}

        class Blobs:  # attachment bytes over the same pinned connection
            @staticmethod
            def has(sha):
                return c.head(f"{url}/api/assistant/sync/blobs/{sha}",
                              headers=auth).status_code == 200

            @staticmethod
            def put(sha, path):
                with open(path, "rb") as f:
                    r = c.put(f"{url}/api/assistant/sync/blobs/{sha}",
                              content=f.read(), headers=auth)
                r.raise_for_status()

            @staticmethod
            def get(sha):
                r = c.get(f"{url}/api/assistant/sync/blobs/{sha}", headers=auth)
                r.raise_for_status()
                return [r.content]

        stats = sync_core.run_client(ident, post, blobs=Blobs)
    _update_state(last=time.time(), last_stats=stats, last_error="",
                  failures=0)
    return stats


def status(owner: str = "", key: str = "") -> dict:
    s = load_state()
    if not s.get("farm_url"):
        return {"paired": False}
    try:
        ident = local_ident()
        pending = len(sync_core.outbox(ident))
    except Exception:  # noqa: BLE001
        pending = None
    return {"paired": True, "farm": s.get("farm_label") or s.get("farm_url"),
            "farm_url": s.get("farm_url"), "paired_at": s.get("paired_at"),
            "last": s.get("last"), "last_error": s.get("last_error", ""),
            "last_stats": s.get("last_stats") or {}, "pending": pending,
            "running": _TASK is not None and not _TASK.done()}


# ------------------------------------------------------------------ loop

def wake() -> None:
    if _WAKE is not None:
        try:
            _WAKE.set()
        except RuntimeError:
            pass


async def _loop():
    global _WAKE
    _WAKE = asyncio.Event()
    delay = 5.0
    while True:
        try:
            await asyncio.wait_for(_WAKE.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        _WAKE.clear()
        try:  # local memory edits (online or not) keep the local index fresh
            import memory_reindex
            memory_reindex.kick(local_ident())
        except Exception:  # noqa: BLE001
            pass
        if not load_state().get("farm_url"):
            delay = INTERVAL
            continue
        try:
            await asyncio.to_thread(sync_once)
            delay = INTERVAL
        except Exception as e:  # noqa: BLE001 - offline is normal
            s = load_state()
            n = int(s.get("failures") or 0) + 1
            _update_state(last_error=f"{type(e).__name__}: {e}"[:300],
                          failures=n, last_attempt=time.time())
            delay = min(MAX_BACKOFF, INTERVAL * (2 ** min(n - 1, 4)))


def start() -> None:
    """Start the worker (standalone only; idempotent)."""
    global _TASK
    if not standalone.enabled() or (_TASK is not None and not _TASK.done()):
        return
    _TASK = asyncio.get_event_loop().create_task(_loop())
