"""Swap gateway: a view-aware reverse proxy in front of llama-swap :8080.

Listens on :8090. Forwards /v1/* verbatim EXCEPT:
- /v1/models + /models: the response's data[] is filtered to the models
  the calling client's IP is allowed to see (settings.yaml views:
  allowlist, exactly the seam the farm UI's access.py uses — same file,
  same semantics, no second source of truth).
- /v1/* generate endpoints: a model outside the caller's allowlist gets
  a 404-shaped "model not found" error — never a hint that other models
  exist.
- Trusted IPs (loopback anchors + settings.yaml admin_ips:): everything
  passes through unfiltered.

Configured IPs with NO view see the FULL list (unrestricted — a foreign
IP that isn't bound to any view is treated as a farm guest; tighten by
binding their IP to an empty-models view or dropping them at the
firewall).

Streaming: responses are passed through as bytes. /v1/models bodies are
small JSON so they're buffered and rewritten.

Run:  .venv/bin/python src/swap_gateway.py   (systemd: swap-gateway.service)
"""
import asyncio
import ipaddress
import json
import os
import re
import sys

import time

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, Response, StreamingResponse

import access as farm_access
import load_balance
from runtime_paths import data_dir
BASE_DIR = data_dir()
SETTINGS_FILE = os.path.join(BASE_DIR, "config", "settings.yaml")

LISTEN_PORT = int(os.environ.get("GATEWAY_PORT", "8090"))
UPSTREAM = os.environ.get("GATEWAY_UPSTREAM", "http://127.0.0.1:8080")
_TRUSTED_ANCHORS = {"127.0.0.1", "::1"}
_EXTRA_TRUSTED_PROXIES = {
    x.strip() for x in (os.environ.get("FARM_TRUSTED_PROXIES") or "").split(",")
    if x.strip()
}
_REQUIRE_KEYS = str(os.environ.get("FARM_GATEWAY_REQUIRE_KEYS") or "").lower() in (
    "1", "true", "yes", "on")
SETTINGS_KEY = "views"
KEYS_SETTINGS_KEY = "access_keys"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# The FARM UI (served on :8199) posts its test tabs' calls to THIS
# gateway (:8090) so every generate path crosses key-auth + usage
# tracking — a browser needs CORS for the cross-origin hop.
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(CORSMiddleware,
                   allow_origin_regex=r"https?://(localhost(:\d+)?|127\.0\.0\.1(:\d+)?|10\.0\.0\.\d+(:\d+)?|100\.\d+\.\d+\.\d+(:\d+)?|\[?[a-f0-9:]+\]?(:\d+)?)",
                   allow_credentials=True,   # session cookie rides along
                   allow_methods=["GET", "POST", "OPTIONS"],
                   allow_headers=["authorization", "x-api-key",
                                  "content-type", "anthropic-version",
                                  "anthropic-beta",
                                  "anthropic-dangerous-direct-browser-access"])
# Local models on big contexts can stall for many minutes between streamed
# chunks (huge prefill, RPC backends, memory pressure). The read timeout is
# *idle-gap* based; the old 30s read surfaced as client-side "connection
# reset" during long 27B/RPC prefills, and 30 min still cut first-load crams
# that can legitimately take an hour or more. No read deadline: client
# disconnects cancel the upstream pull, and the gateway is LAN/VPN-only.
client = httpx.AsyncClient(base_url=UPSTREAM, timeout=httpx.Timeout(None, connect=30.0, read=None, write=600.0))

_swap_heal_lock = None
_swap_heal_next = 0.0


def _upstream_port_open():
    import socket
    try:
        host = UPSTREAM.split("//", 1)[1].split("/", 1)[0]
        h, _, port = host.rpartition(":")
        with socket.create_connection((h or "127.0.0.1", int(port or 80)), 0.4):
            return True
    except Exception:
        return False


async def _ensure_swap_up():
    """Bring llama-swap back once, then wait briefly for :8080."""
    global _swap_heal_lock, _swap_heal_next
    if _upstream_port_open():
        return True
    now = time.monotonic()
    if now < _swap_heal_next:
        return False
    if _swap_heal_lock is None:
        _swap_heal_lock = asyncio.Lock()
    async with _swap_heal_lock:
        if _upstream_port_open():
            return True
        try:
            import swap_manager
            await asyncio.to_thread(swap_manager.launch)
        except Exception:
            _swap_heal_next = time.monotonic() + 30
            return False
        for _ in range(40):
            if _upstream_port_open():
                _swap_heal_next = 0
                return True
            await asyncio.sleep(0.5)
    _swap_heal_next = time.monotonic() + 30
    return False


@app.on_event("startup")
async def _start_swap_watchdog():
    async def loop():
        while True:
            await asyncio.sleep(5)
            if not _upstream_port_open():
                await _ensure_swap_up()
                continue
            try:
                await _check_stuck_stops()
            except Exception as e:
                print(f"[gateway-watchdog] check failed: {e}", flush=True)
    asyncio.create_task(loop())


# ---- Stuck-stop watchdog (2026-12-29) --------------------------------------
# llama-swap v262 holds its swap lock while a model stops; a stop that never
# finishes (hung stop script / process that ignores SIGTERM) froze every load
# on 2026-12-28. When a model sits in "stopping" longer than
# FARM_GATEWAY_STUCK_STOP_SECONDS (default 180) with no direct request in
# flight, end that model's own start/stop script processes on this host so
# llama-swap sees the exit and releases. Matching is an EXACT argv element
# equal to the model's generated script path basename, so `X.sh` never
# matches `X--DAD.sh`. Linux (/proc) only; 0 disables.
_STUCK_STOP_S = float(os.environ.get("FARM_GATEWAY_STUCK_STOP_SECONDS", "180"))
_stopping_since: dict[str, float] = {}
stuck_stop_events: list[dict] = []


def _model_script_pids(model: str) -> list[int]:
    names = {f"start-{model}.sh", f"stop-{model}.sh"}
    me = os.getpid()
    pids = []
    try:
        entries = os.listdir("/proc")
    except Exception:
        return []
    for d in entries:
        if not d.isdigit() or int(d) == me:
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except Exception:
            continue
        for a in argv:
            a = a.decode("utf-8", "replace")
            if a.endswith(".sh") and os.path.basename(a) in names:
                pids.append(int(d))
                break
    return pids


def _end_pids(pids, grace_s=10.0) -> None:
    import signal
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except Exception:
            pass
    end = time.monotonic() + grace_s
    while time.monotonic() < end and any(os.path.exists(f"/proc/{p}")
                                         for p in pids):
        time.sleep(0.25)
    for p in pids:
        if os.path.exists(f"/proc/{p}"):
            try:
                os.kill(p, signal.SIGKILL)
            except Exception:
                pass


async def _check_stuck_stops() -> None:
    if _STUCK_STOP_S <= 0 or not os.path.isdir("/proc"):
        return
    if await _running_models() is None:
        return
    now = time.monotonic()
    stopping = {m for m, s in _states.items() if s == "stopping"}
    for m in list(_stopping_since):
        if m not in stopping:
            _stopping_since.pop(m, None)
    for m in stopping:
        since = _stopping_since.setdefault(m, now)
        if now - since < _STUCK_STOP_S or _inflight.get(m):
            continue
        pids = _model_script_pids(m)
        ev = {"model": m, "stuck_s": round(now - since), "pids": pids,
              "at": time.time()}
        stuck_stop_events.append(ev)
        del stuck_stop_events[:-50]
        print(f"[gateway-watchdog] {m} stuck in 'stopping' for "
              f"{ev['stuck_s']}s; ending its script processes {pids}",
              flush=True)
        if pids:
            await asyncio.to_thread(_end_pids, pids)
        _stopping_since[m] = now  # next try only after another full window



# Cold starts are serialized PER MODEL only: concurrent first requests for
# the same model wait for one load instead of piling onto it, while
# different models (other boxes, other serve groups) load in parallel.
# (Was one farm-wide lock to protect the old NAS link; the current NAS
# handles parallel weight reads, and the farm-wide lock made e.g. a model
# on aibox3 wait minutes behind a 33 GB load on aibox1.)
_cold_locks: dict[str, asyncio.Lock] = {}


def _cold_lock(key: str) -> asyncio.Lock:
    lock = _cold_locks.get(key)
    if lock is None:
        lock = _cold_locks[key] = asyncio.Lock()
    return lock
_warm_cache: dict[str, float] = {}
_WARM_TTL = 1.0


async def _running_models() -> set[str] | None:
    """Models llama-swap reports as ready, or None when the probe fails.

    Also refreshes `_ready_info` (model -> proxy/ttl) for the direct route
    and `_states` (model -> llama-swap state) for the stuck-stop watchdog."""
    global _ready_ts
    try:
        r = await client.get("/running", timeout=2)
        if r.status_code != 200:
            return None
        data = r.json()
        rows = [m for m in (data.get("running") or []) if m.get("model")]
        ready = {str(m.get("model")) for m in rows
                 if m.get("state") == "ready"}
        _states.clear()
        _states.update({str(m.get("model")): str(m.get("state") or "")
                        for m in rows})
        _ready_info.clear()
        _ready_info.update({str(m.get("model")): {
            "proxy": str(m.get("proxy") or ""), "ttl": m.get("ttl")}
            for m in rows if m.get("state") == "ready"})
        _ready_ts = time.monotonic()
        return ready
    except Exception:
        return None


# ---- Direct route for READY models (2026-12-29) ----------------------------
# llama-swap (v262) serializes loads and stops across ALL groups: while one
# model loads, requests for an already-ready model in another group wait
# behind the load (seen: dad's aibox3 model stalled while aibox1 loaded
# Qwen4). For a model llama-swap reports `ready` with no TTL (so llama-swap's
# idle timer can never unload it under us), the gateway sends straight to
# the model's own upstream (`proxy` from /running) with the same headers
# (incl. the model-server key). Cold/not-ready/TTL models keep going through
# llama-swap. A direct connect failure falls back to llama-swap once.
#
# Safety: llama-swap no longer sees direct requests, so before a cold load
# that would STOP other models (same swap:true group, or an exclusive group)
# the gateway marks them draining (new requests for them go via llama-swap,
# which then queues them itself) and waits until their direct in-flight
# requests finish. Off switch: FARM_GATEWAY_DIRECT=0.
_DIRECT_ON = str(os.environ.get("FARM_GATEWAY_DIRECT", "1")).strip().lower() \
    not in ("0", "false", "off", "no")
_SWAP_CONFIG = os.path.expanduser(os.environ.get(
    "GATEWAY_SWAP_CONFIG", "~/.config/llama-swap/config.yaml"))
_DRAIN_MAX_S = float(os.environ.get("FARM_GATEWAY_DRAIN_SECONDS", "1800"))
_ready_info: dict[str, dict] = {}
_ready_ts = 0.0
_states: dict[str, str] = {}
_inflight: dict[str, int] = {}
_draining: set[str] = set()
_swap_cfg_cache: dict = {"mtime": None, "cfg": None}
direct_client = httpx.AsyncClient(timeout=httpx.Timeout(
    None, connect=10.0, read=None, write=600.0))


def _swap_config():
    """llama-swap's pushed config ({models, groups}), cached by mtime.
    None when it cannot be read: the direct route then stays off, because
    the gateway could not tell which busy models a load would stop."""
    try:
        mt = os.path.getmtime(_SWAP_CONFIG)
        if _swap_cfg_cache["mtime"] == mt:
            return _swap_cfg_cache["cfg"]
        import yaml
        with open(_SWAP_CONFIG, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        cfg = {"models": set((raw.get("models") or {}).keys()),
               "groups": dict(raw.get("groups") or {})}
        _swap_cfg_cache.update(mtime=mt, cfg=cfg)
        return cfg
    except Exception:
        _swap_cfg_cache.update(mtime=None, cfg=None)
        return None


def _swap_victims(key: str, cfg=None):
    """Models llama-swap would stop to load `key` (its defaults: a group is
    swap:true + exclusive:true unless set; ungrouped models share one
    implicit swap+exclusive group; persistent groups are never stopped by
    another group's exclusive load). None when the config is unreadable."""
    cfg = cfg if cfg is not None else _swap_config()
    if cfg is None:
        return None
    groups = cfg["groups"]
    grouped = set()
    for g in groups.values():
        grouped |= set((g or {}).get("members") or [])
    default = {"swap": True, "exclusive": True, "persistent": False,
               "members": sorted(cfg["models"] - grouped)}
    allg = dict(groups)
    allg["(default)"] = default
    mine = [n for n, g in allg.items()
            if key in ((g or {}).get("members") or [])]
    victims: set[str] = set()
    for n in mine:
        g = allg[n] or {}
        if g.get("swap", True):
            victims |= set(g.get("members") or [])
        if g.get("exclusive", True):
            for on, og in allg.items():
                og = og or {}
                if on != n and not og.get("persistent", False):
                    victims |= set(og.get("members") or [])
    victims.discard(key)
    return victims


async def _direct_target(key: str) -> str:
    """The ready model's own base URL, or "" to go through llama-swap."""
    if not (_DIRECT_ON and key) or key in _draining:
        return ""
    if _swap_config() is None:
        return ""
    if time.monotonic() - _ready_ts >= _WARM_TTL:
        await _running_models()
    info = _ready_info.get(key)
    if not info or info.get("ttl") not in (0, None, "0"):
        return ""
    proxy = (info.get("proxy") or "").rstrip("/")
    try:
        u = httpx.URL(proxy)
    except Exception:
        return ""
    if u.scheme not in ("http", "https") or not u.host \
            or u.path not in ("", "/"):
        return ""
    return proxy


def _track_inflight(resp, key: str):
    """Count a direct request as in flight until its response closes
    (httpx closes on full read, on aclose, and at stream end) OR is
    garbage-collected. The GC path matters: on ASGI spec >= 2.4 Starlette
    raises ClientDisconnect without running the response's background
    close, so a caller hanging up mid-stream would otherwise leak a count
    and make the next load's drain wait the full FARM_GATEWAY_DRAIN_SECONDS.
    No strong self-reference is created, so CPython frees `resp` (and
    fires the finalizer) as soon as the request handling drops it."""
    import weakref
    _inflight[key] = _inflight.get(key, 0) + 1
    state = {"done": False}

    def release():
        if state["done"]:
            return
        state["done"] = True
        n = _inflight.get(key, 1) - 1
        if n <= 0:
            _inflight.pop(key, None)
        else:
            _inflight[key] = n

    cls_aclose = type(resp).aclose
    ref = weakref.ref(resp)

    async def aclose():
        r = ref()
        try:
            if r is not None:
                await cls_aclose(r)
        finally:
            release()
    resp.aclose = aclose
    weakref.finalize(resp, release)
    return resp


async def _direct_send(upstream_req, key: str, base: str):
    """Send to the model's own server. None on a connect failure (caller
    falls back to llama-swap)."""
    try:
        target = httpx.URL(base)
        url = upstream_req.url.copy_with(scheme=target.scheme,
                                         host=target.host, port=target.port)
        hdrs = [(k, v) for k, v in upstream_req.headers.multi_items()
                if k.lower() not in ("host", "content-length")]
        req = direct_client.build_request(
            upstream_req.method, url, headers=hdrs,
            content=upstream_req.content or None)
        resp = await direct_client.send(req, stream=True)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _ready_info.pop(key, None)
        return None
    return _track_inflight(resp, key)


async def _drain(victims) -> None:
    """Wait until no direct request to `victims` is in flight (bounded)."""
    deadline = time.monotonic() + _DRAIN_MAX_S
    while any(_inflight.get(v) for v in victims):
        if time.monotonic() >= deadline:
            busy = sorted(v for v in victims if _inflight.get(v))
            print(f"[gateway-direct] drain timeout, loading anyway; "
                  f"still busy: {busy}", flush=True)
            return
        await asyncio.sleep(0.25)


async def _is_warm(key: str) -> bool:
    if not key:
        return True
    now = time.monotonic()
    ts = _warm_cache.get(key)
    if ts is not None and now - ts < _WARM_TTL:
        return True
    ready = await _running_models()
    if ready is None:
        return True  # blind probe: don't serialize on uncertainty
    for m in ready:
        _warm_cache[m] = now
    return key in ready


async def _cold_send(upstream_req, key: str):
    """Send upstream, serializing COLD starts of the same model only.

    The per-model lock is held until llama-swap answers (model loaded), then
    released before the body streams. Different models load in parallel;
    inference never waits.
    A 5xx is not cached as warm: the caller may retry a still-starting model.
    """
    async def _send(req):
        try:
            return await client.send(req, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError):
            if await _ensure_swap_up():
                return await client.send(req, stream=True)
            raise
    if key:
        base = await _direct_target(key)
        if base:
            resp = await _direct_send(upstream_req, key, base)
            if resp is not None:
                return resp
    if not key or await _is_warm(key):
        return await _send(upstream_req)
    async with _cold_lock(key):
        if await _is_warm(key):
            return await _send(upstream_req)
        # this load may stop other models: hold new direct traffic for them
        # and let their in-flight direct requests finish first
        victims = set()
        if _DIRECT_ON:
            v = _swap_victims(key)
            victims = set(_inflight) if v is None else v
        added = victims - _draining
        _draining.update(added)
        try:
            await _drain(victims)
            resp = await _send(upstream_req)
        finally:
            _draining.difference_update(added)
        for v in victims:
            _ready_info.pop(v, None)
            _warm_cache.pop(v, None)
        if resp.status_code < 500:
            _warm_cache[key] = time.monotonic()
        return resp


def _ip_or_net(value):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        pass
    try:
        return ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None


def _load_settings():
    import yaml
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}



def views_table():
    raw = _load_settings().get(SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name, ent in raw.items():
        if not isinstance(ent, dict):
            continue
        ips = ent.get("ips") or []
        models = ent.get("models") or []
        if isinstance(ips, str):
            ips = [ips]
        if isinstance(models, str):
            models = [models]
        ips = {str(i).strip() for i in ips if str(i).strip()}
        models = {str(m).strip() for m in models if str(m).strip()}
        if ips:
            out[str(name).strip()] = {"ips": ips, "models": models}
    return out


def _trusted_proxy(ip: str) -> bool:
    if not ip:
        return False
    if ip in _TRUSTED_ANCHORS or ip in _EXTRA_TRUSTED_PROXIES:
        return True
    try:
        import ipaddress
        addr = ipaddress.ip_address(ip)
        for item in _EXTRA_TRUSTED_PROXIES:
            try:
                if addr in ipaddress.ip_network(item, strict=False):
                    return True
            except ValueError:
                pass
    except ValueError:
        pass
    return False


def client_ip(request: Request) -> str:
    """Real client IP; forwarded headers are trusted only from a proxy."""
    c = getattr(request, "client", None)
    actual = (c.host if c and c.host else "") or ""
    if not _trusted_proxy(actual):
        return actual
    for header in ("x-forwarded-for", "x-real-ip"):
        val = (request.headers.get(header) or "").strip()
        if val:
            return val.split(",")[0].strip()
    return actual


def request_key(request: Request) -> str:
    """Access key from Authorization: Bearer / X-Api-Key (first found).
    NOTE: llama-swap ALSO validates this key against its own apiKeys —
    the gateway consumes the identity BEFORE forwarding; unknown keys
    still pass llama-swap's own check when it lists the same key."""
    hdr = (request.headers.get("authorization") or "").strip()
    if hdr.lower().startswith("bearer "):
        hdr = hdr[7:].strip()
    if not hdr:
        hdr = (request.headers.get("x-api-key") or "").strip()
    if not hdr:
        # Starlette's query_params reads scope["query_string"], which
        # minimal test scopes omit; treat that as "no query key".
        try:
            qp = request.query_params
        except KeyError:
            qp = {}
        hdr = (qp.get("api_key") or qp.get("key")
               or qp.get("token") or "").strip()
    if not hdr:
        hdr = (request.cookies.get("farm_swap_key") or "").strip()
    return hdr


def request_key_name(request: Request) -> str | None:
    """Identity NAME for usage tracking / attribution — never the raw
    token. Header AND login-session identities resolve to the access-key
    record name, so quotas/usage stay consistent for browser users."""
    tok = request_token(request)
    if tok:
        rec = _live(access_keys().get(tok))
        return rec["name"] if rec else None
    user = _session_user(request)
    if user:
        return user
    if client_ip(request) in _TRUSTED_ANCHORS:
        return "console"
    return None


def request_key_record(request: Request):
    tok = request_token(request)
    return _live(access_keys().get(tok)) if tok else None


def request_token(request: Request) -> str:
    """The EFFECTIVE access-key token for this request: header first,
    else the login-session cookie's mapped key. The gateway needs the
    TOKEN (not just the name) for model-allowlist checks — a cookie
    login must carry the same grants as its key."""
    tok = request_key(request)
    if tok:
        return tok
    import secrets_vault as _v
    user = _session_user(request)
    if not user:
        return ""
    rec = _v.get_web_login(user)
    if rec and rec.get("key"):
        try:
            return _v.decrypt_value(rec["key"])
        except Exception:
            return ""
    return ""


def _session_user(request: Request) -> str | None:
    """Farm login user from the session cookie, or None."""
    sid = request.cookies.get("farm_session") or ""
    if not sid:
        return None
    try:
        import secrets_vault as _v
        u = _v.get_web_session(sid)
        return u or None
    except Exception:
        return None


def _live(rec):
    """a key record, or None for a missing or disabled key"""
    return None if not rec or rec.get("disabled") else rec


def access_keys():
    raw = _load_settings().get(KEYS_SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for tok, ent in raw.items():
        tok = str(tok).strip()
        if not tok:
            continue
        if not isinstance(ent, dict):
            ent = {}
        models = ent.get("models") or []
        if isinstance(models, str):
            models = [models]
        models = {str(m).strip() for m in models if str(m).strip()}
        if ent.get("disabled"):
            # switched off by an admin: listed so "keys exist" holds, never accepted
            out[tok] = {"name": str(ent.get("name") or tok), "models": set(), "admin": False,
                        "limits": {}, "disabled": True}
            continue
        out[tok] = {"name": str(ent.get("name") or tok),
                    "models": models,
                    "admin": bool(ent.get("admin", False)),
                    "limits": farm_access.normalize_limits(
                        ent.get("limits"))}
    return out



def _unauthorized():
    from fastapi import HTTPException
    return HTTPException(401, "invalid or missing API key")


def allow_for_ip(request: Request):
    """Identity-by-key: allowlist for the presented key. None =
    unrestricted (no keys configured, unscoped key, admin key without
    model grants, loopback console). IP-allow args kept for compat.

    STRICT mode (operator decision): once keys exist, a request without
    a resolvable VALID key gets (models=[], generate=401) — farm parity
    with :8199. Unknown/malformed keys are refusals, not "lists open". """
    keys = access_keys()
    if not keys:
        if _REQUIRE_KEYS and request_key_name(request) != "console":
            return set()
        return None  # pre-Access farm state: open
    tok = request_token(request)
    rec = _live(keys.get(tok)) if tok else None
    if rec is not None and not rec.get("models"):
        # known key with no model grants = unscoped: unrestricted, the
        # same rule as access.restrict_scope_from_key on :8199. The
        # first-run admin key is created exactly like this
        # (models: [], admin_unrestricted: true).
        return None
    if rec is None:
        # loopback console (the farm itself proxying server-side) stays
        # unrestricted: the FARM's embeddings/audio/vision proxies cross
        # this gateway without a key by design — tracking attributes
        # them to "console"
        if request_key_name(request) == "console":
            return None
        # any OTHER keyless/unknown caller: zero models + 401
        return set()
    return rec["models"]


GATEWAY_PATHS = ("v1/", "models", "health", "upstream")


def expose_swap_ui() -> bool:
    """Proxy llama-swap's own web UI through the keyed gateway.

    Default ON when the app is serving HTTPS (FARM_TLS_CERT/KEY set); override
    with FARM_EXPOSE_SWAP_UI=1/0. The UI and its asset/API paths are still
    key-gated (header, ?api_key=, or the farm_swap_key cookie)."""
    v = (os.environ.get("FARM_EXPOSE_SWAP_UI") or "").strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return bool(os.environ.get("FARM_TLS_CERT")
                and os.environ.get("FARM_TLS_KEY"))
GENERATE_PATHS = ("/v1/chat/completions", "/v1/completions",
                  "/v1/embeddings", "/v1/responses", "/v1/rerank",
                  "/v1/audio/", "/v1/images/", "/v1/systemone",
                  "/v1/messages")
# count_tokens is model-scoped (same key/allowlist gate) but not a
# generation: no usage row.
MODEL_PATHS = GENERATE_PATHS + ("/v1/messages/count_tokens",)


def _is_model_path(req_path: str) -> bool:
    """Key/allowlist scope applies to this request."""
    p = (req_path or "").rstrip("/")
    for pref in MODEL_PATHS:
        if p == pref.rstrip("/"):
            return True
        if pref.endswith("/") and p.startswith(pref):
            return True
        if not pref.endswith("/") and p.startswith(pref + "/"):
            return True
    return False


def _is_generate_path(req_path: str) -> bool:
    """Request produces (or would produce) generated tokens for usage."""
    p = (req_path or "").rstrip("/")
    if p == "/v1/messages/count_tokens":
        return False
    for pref in GENERATE_PATHS:
        if p == pref.rstrip("/"):
            return True
        if pref.endswith("/") and p.startswith(pref):
            return True
        if not pref.endswith("/") and p.startswith(pref + "/"):
            return True
    return False


def _mid_allowed(mid: str, allow) -> bool:
    """EXACT token match. A bare mid grants ONLY the base entry; a
    variant ("mid--label") appears iff its own token is granted. Peer-
    qualified names ("peer/model") compare their tail. (Legacy behavior
    admitted a base's whole variant family with one bare token — that
    leaked variants the operator never selected.)"""
    if mid in allow:
        return True
    if "/" in mid:
        tail = mid.rsplit("/", 1)[1]
        return _mid_allowed(tail, allow)
    return False


def _anthropic_usage(u) -> dict:
    """Anthropic usage -> {prompt_tokens, completion_tokens}.

    Anthropic's `input_tokens` EXCLUDES cache-read/cache-creation tokens
    (llama.cpp reports e.g. input_tokens=4, cache_read_input_tokens=12
    for the same prompt OpenAI counts as ~17). Sum them so farm usage is
    comparable across protocols.
    """
    if not isinstance(u, dict):
        return {}
    prompt = (int(u.get("input_tokens") or 0)
              + int(u.get("cache_read_input_tokens") or 0)
              + int(u.get("cache_creation_input_tokens") or 0))
    out = int(u.get("output_tokens") or 0)
    return {"prompt_tokens": prompt, "completion_tokens": out}


def _quota_error(req_path: str, blocked: dict):
    """429 in the caller's protocol shape, with retry/limit headers."""
    period = blocked.get("period") or "quota"
    used = blocked.get("used") or 0
    limit = blocked.get("limit") or 0
    retry = max(1, int(blocked.get("reset_in") or 60))
    msg = (f"{period} request limit reached ({used}/{limit}); "
           f"retry after {retry}s")
    headers = {
        "Retry-After": str(retry),
        "X-RateLimit-Limit-Requests": str(limit),
        "X-RateLimit-Remaining-Requests": "0",
        "X-RateLimit-Reset-Requests": str(int(blocked.get("reset_at") or 0)),
    }
    if (req_path or "").startswith("/v1/messages"):
        return JSONResponse(status_code=429, headers=headers, content={
            "type": "error",
            "error": {"type": "rate_limit_error", "message": msg}})
    from fastapi import HTTPException
    raise HTTPException(status_code=429, detail=msg, headers=headers)


def _gate_error(req_path: str, status: int, message: str):
    """401/404 in the caller's protocol shape.

    Anthropic SDKs parse `{"type":"error","error":{...}}`; OpenAI clients
    already get the FastAPI `{"detail": ...}` shape from every other farm
    endpoint. Returns a JSONResponse for Anthropic, raises otherwise.
    """
    if (req_path or "").startswith("/v1/messages"):
        etype = {401: "authentication_error",
                 404: "not_found_error"}.get(status, "api_error")
        return JSONResponse(status_code=status, content={
            "type": "error",
            "error": {"type": etype, "message": message}})
    from fastapi import HTTPException
    raise HTTPException(status_code=status, detail=message)



_CANON_MODELS: list = []
_CANON_TS: float = 0.0

# bounded repeats: each search attempt does a fixed amount of work, so a body
# full of 'name="model"' without a blank line cannot make the scan quadratic
_RE_MULTIPART_MODEL = re.compile(
    rb'(?i)(name="model"[^\r\n]{0,1024}\r\n(?:[^\r\n]{1,4096}\r\n){0,32}\r\n)([^\r\n]{0,4096})')


def _form_model(body: bytes, content_type: str) -> str:
    """`model` from a form body: urlencoded or multipart (OpenAI audio).

    The gateway used to JSON-parse every model path, so multipart
    /v1/audio/transcriptions requests reached the allowlist with an empty
    model and got 404 even when the caller sent one.
    """
    ct = (content_type or "").lower()
    if not body:
        return ""
    if "application/x-www-form-urlencoded" in ct:
        from urllib.parse import parse_qs
        try:
            vals = parse_qs(body.decode("utf-8", "replace")).get("model") or []
        except Exception:
            return ""
        return str(vals[0]).strip() if vals else ""
    if "multipart/form-data" not in ct:
        return ""
    try:
        from email.parser import BytesParser
        from email.policy import default
        raw = (b"Content-Type: " + content_type.encode("latin-1")
               + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
        msg = BytesParser(policy=default).parsebytes(raw)
        for part in msg.walk():
            if part.get_content_disposition() != "form-data":
                continue
            if (part.get_param("name", header="content-disposition")
                    or "") != "model":
                continue
            return (part.get_payload(decode=True) or b"").decode(
                "utf-8", "replace").strip()
    except Exception:
        return ""
    return ""


def _rewrite_form_model(body: bytes, new_model: str) -> bytes:
    """Replace the multipart `model` value in place (load balancing)."""
    m = _RE_MULTIPART_MODEL.search(body or b"")
    if not m:
        return body
    return (body[:m.start(2)] + str(new_model).encode("utf-8")
            + body[m.end(2):])


async def canonical_model(mid: str) -> str:
    """Full canonical model id for a caller-provided string. The farm's
    rule: usage buckets carry the FULL deployment name, never a client
    shorthand — llama-swap's /v1/models is the authority (exact id first,
    case-insensitive fallback). Unresolvable strings pass through
    unchanged (still recorded — a request happened)."""
    global _CANON_MODELS, _CANON_TS
    mid = (mid or "").strip()
    if not mid:
        return mid
    # A load-balanced public id is not in llama-swap's model list; returning
    # a replica id here would bypass the gateway's replica selection.
    if load_balance.replica_keys(mid):
        return mid
    now = time.time()
    if not _CANON_MODELS or now - _CANON_TS > 30:
        try:
            data = await client.get("/v1/models", timeout=4)
            _CANON_MODELS = [m.get("id") or "" for m in
                             (data.json().get("data") or [])]
            _CANON_TS = now
        except Exception:
            pass
    for c in _CANON_MODELS:
        if c and c == mid:
            return c
    lm = mid.lower()
    for c in _CANON_MODELS:
        if c and c.lower() == lm:
            return c
    # partial match (client sent a prefix / short alias)
    for c in _CANON_MODELS:
        if c and (c.lower().startswith(lm) or lm in c.lower()):
            return c
    return mid


# Reasoning-effort fallback. Clients pick an effort level (Claude Code
# always sends output_config.effort, e.g. "high"); llama-server hands it to
# the model's chat template, and some templates accept only a subset
# ("supported levels: low, medium, xhigh") and answer 400. The gateway
# resends once with the nearest supported level and remembers the choice
# per (model, requested level), so the next request skips the failed hop.
_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_EFFORT_ERR_RE = re.compile(
    r'reasoning_effort\W+([a-z]+)\W+is not supported.*?'
    r'supported levels:\s*([a-z][a-z ,]*)', re.I | re.S)
_EFFORT_FIX: dict = {}


def _payload_effort(payload) -> str:
    """The effort level a request asks for, whatever protocol shape."""
    if not isinstance(payload, dict):
        return ""
    oc = payload.get("output_config")
    if isinstance(oc, dict) and oc.get("effort"):
        return str(oc["effort"]).lower()
    if payload.get("reasoning_effort"):
        return str(payload["reasoning_effort"]).lower()
    rs = payload.get("reasoning")
    if isinstance(rs, dict) and rs.get("effort"):
        return str(rs["effort"]).lower()
    return ""


def _payload_with_effort(payload: dict, level: str) -> dict:
    """Copy of payload with every effort field it carries set to level."""
    p = dict(payload)
    if isinstance(p.get("output_config"), dict) \
            and p["output_config"].get("effort"):
        p["output_config"] = dict(p["output_config"], effort=level)
    if p.get("reasoning_effort"):
        p["reasoning_effort"] = level
    if isinstance(p.get("reasoning"), dict) and p["reasoning"].get("effort"):
        p["reasoning"] = dict(p["reasoning"], effort=level)
    return p


def _nearest_effort(want: str, levels) -> str:
    """Supported level closest to want on the effort scale; ties go up.
    Unknown words fall back to the first supported level."""
    levels = [lv for lv in levels if lv]
    if not levels:
        return ""
    rank = {lv: i for i, lv in enumerate(_EFFORT_ORDER)}
    if want not in rank:
        return levels[0]
    known = [lv for lv in levels if lv in rank]
    if not known:
        return levels[0]
    return min(known, key=lambda lv: (abs(rank[lv] - rank[want]),
                                      -rank[lv]))


def _effort_retry_level(err_text: str, payload) -> str:
    """Level to retry with when err_text is a template effort rejection,
    else ''."""
    m = _EFFORT_ERR_RE.search(err_text or "")
    if not m:
        return ""
    want = (m.group(1) or _payload_effort(payload)).lower()
    levels = [x.strip().lower() for x in m.group(2).split(",")]
    level = _nearest_effort(want, levels)
    return "" if level == want else level


# Mid-conversation system messages. Claude Code (beta
# "mid-conversation-system") can put {"role": "system"} entries inside
# `messages`. llama-server passes them to the chat template in place, and
# most templates (Qwen's included) raise "System message must be at the
# beginning". Fold each one into the user turn before it as extra text
# blocks (or turn it into a user turn), leaving the top-level `system`
# untouched so the cached prompt prefix stays stable.
def _has_mid_system(payload) -> bool:
    msgs = payload.get("messages") if isinstance(payload, dict) else None
    return isinstance(msgs, list) and any(
        isinstance(m, dict) and m.get("role") == "system" for m in msgs)


def _as_blocks(content) -> list:
    if isinstance(content, list):
        return [b for b in content if b is not None]
    if content is None or content == "":
        return []
    return [{"type": "text", "text": str(content)}]


def _fold_mid_system(payload: dict) -> dict:
    out = []
    for m in payload.get("messages") or []:
        if not (isinstance(m, dict) and m.get("role") == "system"):
            out.append(m)
            continue
        blocks = [b for b in _as_blocks(m.get("content"))
                  if not isinstance(b, dict) or b.get("type") == "text"]
        if not blocks:
            continue
        prev = out[-1] if out else None
        if isinstance(prev, dict) and prev.get("role") == "user":
            out[-1] = dict(prev, content=_as_blocks(prev.get("content"))
                           + blocks)
        else:
            out.append({"role": "user", "content": blocks})
    return dict(payload, messages=out)


async def _model_lookup(raw_id: str, allow):
    """One model from the caller's /v1/models view, in a shape both the
    Anthropic (type/display_name/created_at) and OpenAI (object/created/
    owned_by) clients accept. Unknown or not-granted ids get a 404 in the
    Anthropic error shape, which OpenAI clients also surface cleanly."""
    from urllib.parse import unquote
    want = unquote(raw_id or "").strip()
    try:
        parsed = (await client.get("/v1/models", timeout=5)).json()
        parsed = load_balance.rewrite_model_list(
            parsed, allow if allow is not None else None, _mid_allowed)
        items = {str(m.get("id") or ""): m
                 for m in (parsed.get("data") or []) if isinstance(m, dict)}
    except Exception:  # noqa: BLE001
        items = {}
    hit = items.get(want)
    if hit is None:
        lw = want.lower()
        hit = next((m for i, m in items.items() if i.lower() == lw), None)
    if hit is None:
        return _gate_error("/v1/messages", 404, f"model '{want}' not found")
    mid = str(hit.get("id") or want)
    created = int(hit.get("created") or 0)
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created))
    return JSONResponse(content={
        "type": "model", "id": mid, "display_name": mid,
        "created_at": created_at,
        "object": "model", "created": created,
        "owned_by": hit.get("owned_by") or "llama-swap"})


@app.middleware("http")
async def _persist_swap_ui_key(request: Request, call_next):
    resp = await call_next(request)
    try:
        qk = (request.query_params.get("api_key")
              or request.query_params.get("key") or "").strip()
        if qk and _live(access_keys().get(qk)):
            resp.set_cookie(
                "farm_swap_key", qk, httponly=True, samesite="lax",
                secure=(request.url.scheme == "https"), max_age=86400)
    except Exception:
        pass
    return resp


# never sent on to llama-swap / the model servers: transport headers, and the caller's credentials
# (their farm key, session cookie), which the model servers have no use for and must not receive.
_NOT_FORWARDED = frozenset({"host", "content-length", "connection", "authorization", "x-api-key",
                            "proxy-authorization", "cookie"})


def _fwd_params(request):
    """the query string without a key given as ?api_key= (accepted by the gateway, never sent on)"""
    return [(k, v) for k, v in request.query_params.multi_items() if k.lower() not in ("api_key", "key")]


def _upstream_key() -> str:
    try:
        import secrets_vault
        return secrets_vault.upstream_key()
    except Exception:
        return ""


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE",
                                         "PATCH", "OPTIONS", "HEAD"])
async def proxy(request: Request, path: str):
    _is_api = path.startswith(GATEWAY_PATHS) or path in (
        "", "docs", "ui")
    _ui = expose_swap_ui()
    if not _is_api and not _ui:
        # non-API paths (UI, logs stream etc.) are a farm-facing surface —
        # gateway only exposes the OpenAI API + health probes unless the
        # swap UI proxy is enabled.
        raise _not_found()
    if _ui and not _is_api and request_key_name(request) is None:
        return _gate_error("/" + path, 401, "invalid or missing API key")
    allow = allow_for_ip(request)

    body = await request.body()
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in _NOT_FORWARDED}
    _up = _upstream_key()
    if _up:
        # the caller's own farm key stays here: model servers get the farm's model-server key
        headers["authorization"] = f"Bearer {_up}"

    req_path = "/" + path
    _scope = _is_model_path(req_path)
    _gen = _is_generate_path(req_path)
    # STRICT key gate: once keys exist, no valid key means model-scoped
    # paths answer 401 outright (never a forwarded 500) and model lists
    # come back empty — the caller learns the protocol, not the farm.
    if allow is not None and not allow:
        if _scope:
            return _gate_error(req_path, 401,
                               "invalid or missing API key")
        if req_path.rstrip("/") in ("/v1/models", "/models"):
            return JSONResponse(status_code=200, content={
                "object": "list", "data": []})
        # other GETs (health etc.) still pass through — cheap, harmless

    # Single-model lookup (GET /v1/models/{id}). llama-swap only serves the
    # list, so answer here from the caller's filtered list view. Claude Code
    # (and the Anthropic/OpenAI SDKs' models.retrieve) validate a custom
    # model name this way; a bare upstream 404 reads as "model may not exist".
    _mp = req_path.rstrip("/")
    if (request.method in ("GET", "HEAD")
            and _mp.startswith(("/v1/models/", "/models/"))):
        return await _model_lookup(_mp.split("/models/", 1)[1], allow)

    # TRUTH 1: usage tracking rides the IDENTITY on every generate path
    # (console included) — independent of scoping/enforcement.
    # TRUTH 2: enforcement (401 / model gate) applies ONLY to scoped keys.
    if _scope and allow is not None and len(allow) == 0:
        return _gate_error(req_path, 401, "invalid or missing API key")
    payload = {}
    mid = ""
    _ctype = request.headers.get("content-type") or ""
    _json_body = bool(
        "application/json" in _ctype.lower()
        or (body or b"").lstrip().startswith(b"{"))
    if _scope:
        if _json_body:
            try:
                payload = json.loads(body or b"{}")
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            mid = str(payload.get("model") or "").strip()
        else:
            mid = _form_model(body, _ctype)
        if not mid:
            mid = (request.query_params.get("model") or "").strip()
        mid = await canonical_model(mid)
        if allow is not None and not _mid_allowed(mid, allow):
            return _gate_error(req_path, 404,
                               f"model '{mid}' not found")

    # usage tracking identity (key NAME) — resolve BEFORE the hop; the
    # collector never sees raw tokens
    _orig_payload = dict(payload) if (_scope and _json_body) else None
    if (_orig_payload is not None and req_path.startswith("/v1/messages")
            and _has_mid_system(_orig_payload)):
        _orig_payload = _fold_mid_system(_orig_payload)
        body = json.dumps(_orig_payload, separators=(",", ":")).encode()
    import usage_collector as _uc
    _urec = request_key_record(request)
    _uname = request_key_name(request)
    if _gen and _urec:
        blocked = _uc.check_quota(_urec["name"], _urec.get("limits"))
        if blocked:
            return _quota_error(req_path, blocked)
    _t0 = time.monotonic()

    _lb_choice = None
    _attempt = 0
    _want_effort = _payload_effort(_orig_payload) if _gen else ""
    _effort = _EFFORT_FIX.get((mid, _want_effort), "") if _want_effort else ""
    _effort_retried = False
    while True:
        _lb_choice = load_balance.choose(mid) if (_scope and mid) else None
        _body = body
        if _orig_payload is not None and (_lb_choice or _effort):
            _p = (_payload_with_effort(_orig_payload, _effort) if _effort
                  else dict(_orig_payload))
            if _lb_choice:
                _p["model"] = _lb_choice["key"]
            _body = json.dumps(_p, separators=(",", ":")).encode()
        elif _lb_choice and _scope:
            _body = _rewrite_form_model(body, _lb_choice["key"])
        upstream_req = client.build_request(
            request.method, f"/{path}", content=_body or None,
            headers=headers, params=_fwd_params(request))
        _cold_key = ((_lb_choice["key"] if _lb_choice else mid)
                     if _scope else "")
        try:
            upstream_resp = await _cold_send(upstream_req, _cold_key)
        except Exception:
            load_balance.release(_lb_choice)
            raise
        # Retry transient 5xx for ANY model (not just load-balanced replicas):
        # llama-swap returns "group is shutting down" / "upstream exited
        # prematurely" while a --watch-config reload stops and restarts the
        # upstream. A single/remote-local model hit by a config reload should
        # retry into the reloaded group instead of surfacing a 500.
        if upstream_resp.status_code in (500, 502, 503):
            _ct = upstream_resp.headers.get("content-type", "")
            if _ct.startswith("application/json"):
                _err = await upstream_resp.aread()
                _txt = _err.decode("utf-8", "replace").lower()
                _transient = any(x in _txt for x in (
                    "group is shutting down", "exited prematurely",
                    "starting", "upstream process exited",
                    "connection refused", "temporarily unavailable",
                    "shutting down"))
                if _transient and _attempt < 4:
                    await upstream_resp.aclose()
                    load_balance.release(_lb_choice)
                    if _cold_key:
                        _warm_cache.pop(_cold_key, None)
                    await asyncio.sleep(1.5 * (_attempt + 1))
                    _attempt += 1
                    continue
                await upstream_resp.aclose()
                load_balance.release(_lb_choice)
                _headers = {k: v for k, v in upstream_resp.headers.items()
                            if k.lower() not in (
                                "content-length", "transfer-encoding",
                                "connection")}
                return Response(content=_err,
                                status_code=upstream_resp.status_code,
                                headers=_headers,
                                media_type="application/json")
        # Template rejected the requested effort level: resend once with
        # the nearest level it supports (see _effort_retry_level).
        if (upstream_resp.status_code == 400 and _want_effort
                and not _effort_retried and _orig_payload is not None):
            _err = await upstream_resp.aread()
            _level = _effort_retry_level(
                _err.decode("utf-8", "replace"), _orig_payload)
            await upstream_resp.aclose()
            load_balance.release(_lb_choice)
            if _level:
                _EFFORT_FIX[(mid, _want_effort)] = _level
                _effort = _level
                _effort_retried = True
                continue
            if _uname:
                _uc.record(_uname, path, mid, upstream_resp.status_code,
                           time.monotonic() - _t0, None, estimated=True)
            _headers = {k: v for k, v in upstream_resp.headers.items()
                        if k.lower() not in (
                            "content-length", "transfer-encoding",
                            "connection")}
            return Response(content=_err,
                            status_code=upstream_resp.status_code,
                            headers=_headers,
                            media_type=upstream_resp.headers.get(
                                "content-type") or "application/json")
        break
    _dur = time.monotonic() - _t0

    # record usage for generate paths: tokens when the response carries
    # the OpenAI usage block (buffered JSON); streams are estimated from
    # content length as they stream past (see counting below)
    if _gen and _uname:
        _ct = upstream_resp.headers.get("content-type", "")
        if _ct.startswith("application/json"):
            try:
                data = await upstream_resp.aread()
                j = json.loads(data)
                u = j.get("usage") or {}
                tm = j.get("timings") or {}
                if tm and (tm.get("predicted_per_second") or 0) > 0:
                    # exact server-measured decode (prefill excluded)
                    _toks = {"prompt_tokens": tm.get("prompt_n")
                             or u.get("prompt_tokens") or 0,
                             "completion_tokens": tm.get("predicted_n")
                             or u.get("completion_tokens") or 0}
                    _dur = round((tm.get("predicted_n") or 0) /
                                 (tm.get("predicted_per_second") or 1), 3)
                else:
                    _toks = {"prompt_tokens": (u.get("prompt_tokens")
                                               or u.get("input_tokens") or 0),
                             "completion_tokens": (
                                 u.get("completion_tokens")
                                 or u.get("output_tokens") or 0)}
                _uc.record(_uname, path, mid,
                           upstream_resp.status_code, _dur, _toks)
                # rebuild the response (already buffered)
                from fastapi.responses import Response as _Resp
                out_headers = {k.decode() if isinstance(k, bytes) else k:
                               v.decode() if isinstance(v, bytes) else v
                               for k, v in upstream_resp.headers.items()
                               if k.lower() not in (
                                   "content-length", "transfer-encoding",
                                   "connection")}
                await upstream_resp.aclose()
                load_balance.release(_lb_choice)
                _lb_choice = None
                return _Resp(content=data,
                             status_code=upstream_resp.status_code,
                             headers=out_headers,
                             media_type="application/json")
            except Exception:
                pass
        elif _ct.startswith("text/event-stream"):
            # streaming: count content deltas in the background closer
            return StreamingResponse(
                _counting_stream(upstream_resp, {
                    "name": _uname, "path": path, "model": mid,
                    "status": upstream_resp.status_code, "dur": _dur,
                    "lb_choice": _lb_choice}),
                status_code=upstream_resp.status_code,
                headers={k: v for k, v in upstream_resp.headers.items()
                         if k.lower() not in (
                             "content-length", "transfer-encoding",
                             "connection")},
                background=_CloseBg(upstream_resp, _lb_choice))
        else:
            # BINARY body (audio/speech WAV, generated images): the SSE
            # counter would scan the payload as text and record a bogus
            # token row. Record one tokenless row here; the body streams
            # through verbatim at the tail below.
            _uc.record(_uname, path, mid, upstream_resp.status_code,
                       _dur, None, estimated=True)

    # model list: rewrite the JSON body to the caller's view and hide
    # load-balancing replica ids behind their public model
    if req_path.rstrip("/") in ("/v1/models", "/models"):
        data = await upstream_resp.aread()
        try:
            parsed = json.loads(data)
            parsed = load_balance.rewrite_model_list(
                parsed, allow if allow is not None else None,
                _mid_allowed)
            payload = (json.dumps(parsed, separators=(",", ":")) + "\n")\
                .encode()
            out_headers = {k.decode() if isinstance(k, bytes) else k:
                           v.decode() if isinstance(v, bytes) else v
                           for k, v in upstream_resp.headers.items()
                           if k.lower() not in (
                               "content-length", "transfer-encoding",
                               "connection")}
            await upstream_resp.aclose()
            return Response(content=payload, status_code=upstream_resp.status_code,
                            headers=out_headers, media_type="application/json")
        except Exception:
            pass  # non-JSON upstream body falls through verbatim

    return StreamingResponse(
        upstream_resp.aiter_bytes(),
        status_code=upstream_resp.status_code,
        headers={k: v for k, v in upstream_resp.headers.items()
                 if k.lower() not in ("content-length", "transfer-encoding",
                                      "connection")},
        background=_CloseBg(upstream_resp, _lb_choice))


async def _counting_stream(resp, meta):
    """Wrap the upstream byte stream: count generated output and record
    ONE usage row when the stream closes.

    Handles OpenAI SSE (`choices[].delta.content` / `reasoning_content`),
    llama.cpp's final `timings` block, and Anthropic Messages SSE
    (`message_start` / `content_block_delta` / `message_delta`). Exact
    token counts come from the server when it reports them; otherwise the
    row is estimate-flagged.
    """
    chars = 0
    saw_usage = None
    saw_anthropic = {}
    saw_timings = None
    final_status = meta["status"]
    _t_first = None    # first CONTENT/reasoning delta = decode start
    _t_last = None     # last chunk = decode end (excludes prefill)

    def _mark(text):
        nonlocal chars, _t_first
        if not text:
            return
        if _t_first is None:
            _t_first = time.monotonic()
        chars += len(text)

    async for chunk in resp.aiter_bytes():
        _t_last = time.monotonic()
        try:
            for line in chunk.decode("utf-8", "replace").splitlines():
                line = line.strip()
                if not line.startswith("data: "):
                    continue
                raw = line[6:]
                if raw == "[DONE]":
                    continue
                try:
                    j = json.loads(raw)
                    # llama.cpp streams a FINAL chunk carrying per-run
                    # TIMINGS (predicted_per_second etc.) — the true
                    # decode rate for THAT run, prefill excluded.
                    tm = j.get("timings") or {}
                    if tm:
                        saw_timings = tm
                    u = j.get("usage")
                    if u and u.get("completion_tokens"):
                        saw_usage = u
                    typ = j.get("type")
                    if typ == "message_start":
                        au = _anthropic_usage(
                            (j.get("message") or {}).get("usage"))
                        if au.get("prompt_tokens"):
                            saw_anthropic["prompt_tokens"] = au["prompt_tokens"]
                        if au.get("completion_tokens"):
                            saw_anthropic["completion_tokens"] = \
                                au["completion_tokens"]
                    elif typ == "message_delta":
                        au = _anthropic_usage(j.get("usage"))
                        if au.get("prompt_tokens"):
                            saw_anthropic["prompt_tokens"] = au["prompt_tokens"]
                        if au.get("completion_tokens"):
                            saw_anthropic["completion_tokens"] = \
                                au["completion_tokens"]
                    elif typ == "content_block_start":
                        cb = j.get("content_block") or {}
                        _mark(cb.get("text") or cb.get("thinking") or "")
                    elif typ == "content_block_delta":
                        dlt = j.get("delta") or {}
                        if dlt.get("type") in ("text_delta",
                                               "thinking_delta"):
                            _mark(dlt.get("text")
                                  or dlt.get("thinking") or "")
                    # OpenAI-style chunks (and llama.cpp's mixed shape)
                    for ch in (j.get("choices") or []):
                        d = ch.get("delta") or {}
                        _mark(d.get("content") or "")
                        _mark(d.get("reasoning_content") or "")
                except Exception:
                    chars += max(0, len(raw) - 80)
        except Exception:
            pass
        yield chunk

    tokens = None
    est = True
    if saw_timings and (saw_timings.get("predicted_per_second") or 0) > 0:
        # server-reported per-run decode rate beats every estimate:
        # predicted_n / predicted_per_second give the EXACT tokens and
        # decode seconds that llama.cpp measured (prefill excluded)
        tokens = {
            "prompt_tokens": (saw_timings.get("prompt_n") or 0),
            "completion_tokens": (saw_timings.get("predicted_n") or 0)}
        _dur_decode = (saw_timings.get("predicted_n") or 0) / \
            (saw_timings.get("predicted_per_second") or 1)
        est = False
    elif saw_anthropic:
        tokens = {
            "prompt_tokens": saw_anthropic.get("prompt_tokens") or 0,
            "completion_tokens": (
                saw_anthropic.get("completion_tokens")
                or max(0, chars // 4))}
        # output_tokens from message_delta is exact; a stream cut before
        # that event falls back to the character estimate.
        est = not bool(saw_anthropic.get("completion_tokens"))
        _dur_decode = round((_t_last - _t_first), 3) if (
            _t_first and _t_last and _t_last > _t_first) else 0.0
    elif saw_usage:
        tokens = {"prompt_tokens": (saw_usage.get("prompt_tokens")
                                    or saw_usage.get("input_tokens") or 0),
                  "completion_tokens": (
                      saw_usage.get("completion_tokens")
                      or saw_usage.get("output_tokens") or 0)}
        est = False
        _dur_decode = round((_t_last - _t_first), 3) if (
            _t_first and _t_last and _t_last > _t_first) else 0.0
    else:
        tokens = {"prompt_tokens": 0,
                  "completion_tokens": max(0, chars // 4)}
        _dur_decode = round((_t_last - _t_first), 3) if (
            _t_first and _t_last and _t_last > _t_first) else 0.0
    try:
        import usage_collector as _uc
        _uc.record(meta["name"], meta["path"], meta["model"],
                   final_status, _dur_decode, tokens, estimated=est)
        print(f"[usage-close] {meta['name']}/{meta['model']} "
              f"chars={chars} tok={tokens}", flush=True)
    except Exception as e:
        print(f"[usage-close-ERR] {e}", flush=True)


class _CloseBg:
    """Ensure the streamed upstream response and LB slot are released."""
    def __init__(self, resp, lb_choice=None):
        self._resp = resp
        self._lb_choice = lb_choice
        self._released = False

    async def __call__(self):
        try:
            await self._resp.aclose()
        except Exception:
            pass
        if not self._released:
            self._released = True
            load_balance.release(self._lb_choice)


def _not_found():
    from fastapi import HTTPException
    return HTTPException(404, "not found")


def _model_not_found(mid: str):
    from fastapi import HTTPException
    label = mid or "(missing)"
    return HTTPException(404, f"model '{label}' not found")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=LISTEN_PORT, reload=False)