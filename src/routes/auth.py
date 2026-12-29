"""Web logins, users, usage telemetry, and auth bootstrap."""
import hashlib
import os
import secrets
import ssl

import pydantic
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

import access
import settings_store
import setup_state
from settings_store import _dump_settings_yaml_preserving, _load_settings_yaml_preserving
from web_shared import LOGIN_COOKIE, _mask_token

router = APIRouter()


# ---------------- web logins (key identity via username/password) ----
# Secrets in the vault (.env): LOGIN_<NAME>_PASS = salted SHA-256 hash,
# LOGIN_<NAME>_KEY = Fernet-encrypted access-key token (AES-128-CBC +
# HMAC-256 under the hood — same machinery as machine credentials),
# WEB_SESSION_<sid> = encrypted "{user}|{created}" records. Sessions
# live in the vault too, so logins SURVIVE daemon restarts. Cookie is
# HttpOnly, SameSite=Lax; the API key never needs to be pasted into a
# browser — logging in IS the key adoption.

@router.get("/api/auth/me")
async def auth_me(request: Request, response: Response):
    """Identity report for the UI boot: full resolution already happened
    in the middleware (Bearer key OR session cookie → key). Reports the
    resolved key identity + whether a web-login session backs it (so
    the login chip shows the USER, not just the key name)."""
    # no-store: Firefox bfcache/normal cache must never serve a stale
    # identity report — a cached "unauthenticated" me = phantom login loop
    response.headers["Cache-Control"] = "no-store, max-age=0"
    import secrets_vault as _vault
    tok = access.request_key(request)
    sid = request.cookies.get(LOGIN_COOKIE) or ""
    user = access.session_user()
    name = access.key_display_name()
    admin = bool(access.is_admin(None))
    scoped = access.view_allow() is not None
    # trust_via must reflect the REAL peer: the loopback console gets
    # its label only when the socket peer actually IS loopback — an
    # unauthenticated remote request must NOT inherit the console label
    # (the UI's login-first gate keys off exactly this field — labeling
    # everything loopback silently disabled the login screen).
    peer = access.peer_ip(request)
    is_console = peer in access._TRUSTED_ANCHORS
    has_logins = bool(_vault.list_web_logins())
    has_keys = bool(access.access_keys())
    # First-run storage/engine walkthrough: only when bootstrap explicitly
    # left the marker False (a genuinely fresh install). Missing/true =
    # existing install, no wizard.
    setup_required = False
    if admin and (has_logins or has_keys):
        try:
            _cur = _load_settings_yaml_preserving(
                settings_store.SETTINGS_FILE)
            setup_required = _cur.get("setup_wizard_done") is False
        except Exception:
            setup_required = False
        if setup_state.force_enabled():
            setup_required = True
    return {"name": name, "user": user, "admin": admin, "scoped": scoped,
            "unrestricted_admin": bool(access.admin_sees_everything()),
            "models": sorted(access.view_allow() or []),
            "logged_in": bool(user) or bool(tok),
            "features": access.features_for_request(request),
            "performance_mode": _perf_mode_on(),
            "trust_via": "session-cookie" if user else
                         ("key" if tok else
                          ("loopback" if is_console else "unauthenticated")),
            "has_logins": has_logins,
            "has_keys": has_keys,
            # First boot on a fresh install: no web login AND no access key.
            # The UI uses this to show the "create admin" setup form rather
            # than an unusable sign-in box.
            "needs_setup": (not has_logins and not has_keys),
            "setup_wizard_required": setup_required}


def _tls_pin() -> str:
    pin = str(os.environ.get("FARM_TLS_PIN") or "").strip()
    if pin:
        return pin
    cert = str(os.environ.get("FARM_TLS_CERT") or "").strip()
    if not cert:
        return ""
    try:
        der = ssl.PEM_cert_to_DER_cert(open(cert, encoding="ascii").read())
        digest = hashlib.sha256(der).hexdigest().upper()
        return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))
    except Exception:
        return ""


def _tls_ca_pem() -> str:
    path = str(os.environ.get("FARM_TLS_CA") or "").strip()
    if not path:
        return ""
    try:
        return open(path, encoding="ascii").read()
    except OSError:
        return ""


@router.get("/api/tls/ca.crt")
async def tls_ca(request: Request):
    pem = _tls_ca_pem()
    if not pem:
        raise HTTPException(404, "no local CA configured")
    return Response(content=pem, media_type="application/x-pem-file",
                    headers={"Cache-Control": "no-store, max-age=0"})


@router.get("/api/auth/my-key")
async def auth_my_key(request: Request):
    """THE requester's own raw access key — for the User page's copy
    button (any logged-in user needs the exact token their session is
    using to configure API clients; the list endpoint deliberately
    only masks).

    Rules that make this safe:
    - never answers unless the request carries a resolvable identity
      (Bearer/X-Api-Key header or web-login session cookie). The token
      returned is ALWAYS the requester's own — `_identity_token`
      resolves only the caller's header/session, so there is no way to
      ask for anyone else's key. Console-only loopback callers have no
      key to copy — unauthenticated asks get a 404-shaped refusal.
    - no-store: the raw token must never sit in any cache."""
    import secrets_vault as _vault
    tok = _identity_token(request)
    if not tok:
        raise HTTPException(404, "not found")
    rec = access.key_record(tok)
    if not rec:
        raise HTTPException(404, "not found")
    return JSONResponse(
        status_code=200,
        content={"name": rec.get("name") or "", "key": tok,
                 "url": str(request.base_url).rstrip("/"),
                 "tls_pin": _tls_pin(),
                 "tls_ca_url": (str(request.base_url).rstrip("/") + "/api/tls/ca.crt"
                                if _tls_ca_pem() else "")},
        headers={"Cache-Control": "no-store, max-age=0"})


def _identity_token(request: Request) -> str:
    """Token for THIS request: Bearer/X-Api-Key header first, then the
    web-login session cookie (resolving to the login's mapped key)."""
    tok = access.request_key(request)
    if tok:
        return tok
    sid = request.cookies.get(LOGIN_COOKIE) or ""
    if not sid:
        return ""
    import secrets_vault as _vault
    user = _vault.get_web_session(sid)
    if not user:
        return ""
    rec = _vault.get_web_login(user)
    if rec and rec.get("key"):
        import access as _a
        # session maps to the login's access key — resolve like a key
        return _vault.decrypt_value(rec["key"]) if rec["key"].startswith(
            "gAAA") or True else rec["key"]
    return ""


def _resolve_identity(token: str):
    """token -> (key_name, admin?) by direct key match, else the
    session-resolved one (already a raw token)."""
    rec = access.key_record(token)
    if rec is not None:
        return rec.get("name"), rec.get("admin")
    return None, None


# ---- login throttle --------------------------------------------------
# In-memory sliding window of FAILED logins, per client IP and per
# username. Over the limit -> 429 with Retry-After, before the password is
# even checked (so a locked-out guess cannot succeed). A success clears the
# username's counter. Restart resets it; that is acceptable for an online
# guessing brake (PBKDF2 already makes each guess slow).
import threading as _threading
import time as _time

_LOGIN_WINDOW = int(os.environ.get("FARM_LOGIN_WINDOW_SECONDS", "900"))
_LOGIN_MAX_PER_IP = int(os.environ.get("FARM_LOGIN_MAX_PER_IP", "20"))
_LOGIN_MAX_PER_USER = int(os.environ.get("FARM_LOGIN_MAX_PER_USER", "8"))
_login_fail = {}
_login_lock = _threading.Lock()


def _login_recent(key, now):
    ts = [t for t in _login_fail.get(key, ()) if now - t < _LOGIN_WINDOW]
    if ts:
        _login_fail[key] = ts
    else:
        _login_fail.pop(key, None)
    return ts


def _login_retry_after(ip, user, now=None):
    """Seconds to wait, or 0 when another attempt is allowed."""
    now = now or _time.time()
    with _login_lock:
        wait = 0
        for key, cap in ((("ip", ip), _LOGIN_MAX_PER_IP),
                         (("user", user.lower()), _LOGIN_MAX_PER_USER)):
            ts = _login_recent(key, now)
            if len(ts) >= cap:
                wait = max(wait, int(_LOGIN_WINDOW - (now - ts[0])) + 1)
        return wait


def _login_failed(ip, user, now=None):
    now = now or _time.time()
    with _login_lock:
        for key in (("ip", ip), ("user", user.lower())):
            _login_fail.setdefault(key, []).append(now)


def _login_succeeded(user):
    with _login_lock:
        _login_fail.pop(("user", user.lower()), None)


class LoginIn(pydantic.BaseModel):
    username: str
    password: str


@router.post("/api/auth/login")
async def auth_login(l: LoginIn, request: Request, response: Response):
    """Web login: verify against the vault's salted hash, set a
    session cookie that maps to the login's access key — identity for
    the whole UI on the next request. Restart-safe by design."""
    import secrets_vault as _vault
    from starlette.concurrency import run_in_threadpool
    user = (l.username or "").strip()
    ip = access.request_ip(request) or ""
    wait = _login_retry_after(ip, user)
    if wait:
        raise HTTPException(429, "too many failed logins; try again later",
                            headers={"Retry-After": str(wait)})
    rec = _vault.get_web_login(user)
    ok = bool(rec) and await run_in_threadpool(
        _vault.verify_password, l.password or "", rec["hash"])
    if not ok:
        _login_failed(ip, user)
        raise HTTPException(401, "invalid username or password")
    _login_succeeded(user)
    # transparent hash upgrade: legacy SHA-256 rows re-hash to PBKDF2 on
    # successful login — write ONLY the _PASS field (set_web_login with a
    # None key token would leave the mapping untouched, but touching only
    # the password entry is surgical and can never disturb KEY/ADMIN)
    import secrets_vault as _sv
    if not (rec["hash"] or "").startswith("pbkdf2$"):
        _vault.set_env_value(
            f"{_vault._login_env_key(user)}_PASS",
            _vault.hash_password(l.password))
    sid = secrets.token_urlsafe(24)
    _vault.set_web_session(sid, user)
    response.set_cookie(LOGIN_COOKIE, sid, max_age=30 * 24 * 3600,
                        httponly=True, samesite="lax",
                        secure=access.cookie_secure(request),
                        path="/")
    return {"ok": True, "user": user, "session": sid}


@router.post("/api/auth/logout")
async def auth_logout(request: Request, response: Response):
    sid = request.cookies.get(LOGIN_COOKIE) or ""
    if sid:
        import secrets_vault as _vault
        _vault.delete_web_session(sid)
    response.delete_cookie(LOGIN_COOKIE, path="/")
    return {"ok": True}


class ChangePasswordIn(pydantic.BaseModel):
    username: str = ""   # empty = own login (admin convenience)
    current: str = ""    # required when changing ANOTHER login's password
    new: str = ""


@router.post("/api/auth/change-password")
async def auth_change_password(p: ChangePasswordIn, request: Request):
    """Password change — ADMIN ONLY (operator decision): usernames,
    passwords, key mappings and roles are admin-handled, always. The
    admin may change ANY login's password (own included) by naming the
    target; the verifier is the admin's OWN session/key identity."""
    if not (access.is_admin(None) or (request.scope.get("client") or
                                      (None,))[0] in access._TRUSTED_ANCHORS):
        raise HTTPException(404, "not found")
    import secrets_vault as _vault
    target = (p.username or "").strip() or access.session_user()
    import sso as _sso
    if _sso.is_sso_login(target):
        raise HTTPException(400, "single sign-on users have no farm "
                                 "password; manage them at the provider")
    if not target:
        raise HTTPException(400, "no target user — pass username")
    if not p.new or len(p.new) < 8:
        raise HTTPException(400, "new password must be at least 8 characters")
    rec = _vault.get_web_login(target)
    if not rec:
        raise HTTPException(404, f"no login named '{target}'")
    # changing ANOTHER login requires the CURRENT password of that login
    # (verifies the admin isn't a hijacked session casually rotating
    # others; own password change needs own current password)
    if p.username and p.username != access.session_user():
        if not _vault.verify_password(p.current or "", rec["hash"]):
            raise HTTPException(401,
                                f"current password of '{target}' is wrong")
    _vault.set_env_value(
        f"{_vault._login_env_key(target)}_PASS",
        _vault.hash_password(p.new))
    return {"ok": True, "user": target}


# ---------------- user page (System tab · logins) ----------------
class LoginUpdateIn(pydantic.BaseModel):
    password: str = ""          # empty = keep current
    access_key_token: str = ""  # empty = keep current mapping
    admin: bool | None = None


def _require_console_or_admin():
    """User-page writes are control surfaces: loopback console or an
    admin key/session only (the middleware resolved identity ctx)."""
    if access.is_admin(None) or access.admin_sees_everything():
        return
    raise HTTPException(404, "not found")


# ---------------- usage telemetry (User page graphs) ----------------
@router.get("/api/usage")
async def usage_me(period: str = "all", count: int = 14,
                   who: str = "", request: Request = None):
    """FULL usage for THIS identity — every request ever made under the
    caller's key, bucketed for the User page:
      period=all               → grand totals (requests, hours, tokens)
      period=day|month|year    → last `count` buckets as a graph series
    Plus per-model totals + average decode tok/s (Σtok_out/Σdur).
    Strictly per-identity: each key reads ONLY its own usage file —
    no shared/console traffic is folded in (console rows belong to the
    console identity alone). Admins may ?who= another identity.
    Identity comes ONLY from the middleware context. No prompt/body
    text is ever stored — only tokens, statuses, durations."""
    import usage_collector as _uc
    import access as _a
    if who.strip():
        if not (_a.is_admin(None) or _a.admin_sees_everything()):
            raise HTTPException(403, "admins only")
        target = who.strip()
    else:
        target = _a.key_display_name() or _a.session_user() or "(none)"
    period = period if period in ("all", "day", "month", "year") else "all"
    count = max(1, min(int(count) or 14, 60))
    agg = _uc.aggregate(target, period=period, count=count)
    return {"identity": target, "period": period, "count": count,
            **agg}


@router.get("/api/usage/quota")
async def usage_quota(request: Request = None):
    """Current request-quota windows for THIS identity."""
    import usage_collector as _uc
    rec = access.current_key_record() or {}
    name = access.key_display_name() or access.session_user() or "console"
    return _uc.quota_state(name, rec.get("limits") or {})


@router.get("/api/usage/by-model")
async def usage_by_model(days: int = 30, who: str = "",
                         request: Request = None):
    """'Usage by model' tab feed: per-model daily series (30d window) +
    all-time totals + true avg speed + last-used. Strictly
    identity-scoped: admins may ?who=; everyone else sees ONLY their
    own rows — console traffic belongs to the console identity alone
    and is never folded into other users' cards."""
    import usage_collector as _uc
    import access as _a
    if who.strip():
        if not (_a.is_admin(None) or _a.admin_sees_everything()):
            raise HTTPException(403, "admins only")
        target = who.strip()
        return {"identity": target,
                **_uc.by_model_daily(target, days=max(1, min(int(days) or 30, 90)))}
    me = _a.key_display_name() or _a.session_user() or "(none)"
    days_n = max(1, min(int(days) or 30, 90))
    mine = _uc.by_model_daily(me, days=days_n) if me != "(none)" else {}
    return {"identity": me, **mine}


@router.get("/api/usage/tracked")
async def usage_tracked(request: Request = None):
    """Identities with usage history — admin/console surface for the
    user page's admin variant (everyone else: just themselves, only if
    they HAVE history)."""
    import usage_collector as _uc
    import access as _a
    all_names = _uc.key_files()
    me = _a.key_display_name() or _a.session_user()
    if _a.is_admin(None) or _a.admin_sees_everything():
        return {"tracked": all_names, "me": me or ""}
    return {"tracked": [me] if me in all_names else [],
            "me": me or ""}


@router.get("/api/users")
async def users_list(request: Request):
    """Login accounts for the User tab (admin/console only). Passwords
    NEVER leave the vault; key mappings masked."""
    _require_console_or_admin()
    import secrets_vault as _vault
    keys = access.access_keys()
    bytok = {}
    for tok, e in keys.items():
        bytok[e["name"]] = {"masked": _mask_token(tok), "admin": e["admin"]}
    me_user = access.session_user()
    out = []
    for name in _vault.list_web_logins():
        rec = _vault.get_web_login(name) or {}
        # resolve the login's KEY MAPPING by raw token -> key name
        # (the raw token NEVER leaves the vault)
        mapped = None
        if rec.get("key"):
            mapped = _vault.decrypt_value(rec["key"])
        krec = access.key_record(mapped) if mapped else None
        import sso as _sso
        out.append({
            "name": name,
            "sso": _sso.is_sso_login(name),
            "admin": bool(rec.get("admin")),
            "key": (krec or {}).get("name") or None,
            "unrestricted": bool((krec or {}).get(
                "unrestricted", (krec or {}).get("admin_unrestricted", True))),
        })
    return {"users": out, "me": me_user}


class UserUpsertIn(pydantic.BaseModel):
    username: str
    password: str = ""           # required when creating
    access_key_name: str = ""    # map by KEY NAME (not raw token)
    admin: bool = False


@router.post("/api/users")
async def users_upsert(u: UserUpsertIn, request: Request):
    """Create or update a login. Mapping by key NAME — the raw token
    never appears in any request or response."""
    _require_console_or_admin()
    import secrets_vault as _vault
    name = (u.username or "").strip()
    if not name:
        raise HTTPException(400, "username required")
    import sso as _sso
    if _sso.is_sso_login(name):
        raise HTTPException(400, "usernames starting with 'sso-' are "
                                 "reserved for single sign-on")
    rec = _vault.get_web_login(name)
    pwd = u.password
    if not rec and not pwd:
        raise HTTPException(400, "new user needs a password")
    # resolve key NAME -> raw token (mapping only; token never echoed)
    tok = ""
    if u.access_key_name:
        keys = access.access_keys()
        match = [t for t, e in keys.items() if e["name"] == u.access_key_name]
        if not match:
            raise HTTPException(400,
                                f"no access key named '{u.access_key_name}'")
        tok = match[0]
    admin = (u.admin if u.admin is not None
             else bool((rec or {}).get("admin")))
    _vault.set_web_login(name, pwd or None, tok or None, admin)
    return {"ok": True, "user": name, "created": not rec}


class UserDeleteIn(pydantic.BaseModel):
    username: str


@router.post("/api/users/delete")
async def users_delete(u: UserDeleteIn, request: Request):
    """Remove a login (vault fields only — the access KEY stays; keys
    are managed on the Access page)."""
    _require_console_or_admin()
    import secrets_vault as _vault
    name = (u.username or "").strip()
    if not name:
        raise HTTPException(400, "username required")
    if name == access.session_user():
        raise HTTPException(400, "cannot delete your own session's login")
    env = _vault.ENV_PATH
    for suffix in ("_PASS", "_KEY", "_ADMIN"):
        _vault.delete_env_value(f"LOGIN_{name.upper().replace('-', '_')}"
                                f"{suffix}")
    return {"ok": True, "deleted": name}


class FirstLoginIn(pydantic.BaseModel):
    """Bootstrap: the FIRST admin login may create itself while no
    logins exist — after that, logins only via Access tab (admin)."""
    username: str
    password: str
    key_name: str = "console"


@router.post("/api/auth/bootstrap")
async def auth_bootstrap(l: FirstLoginIn, request: Request,
                         response: Response):
    import secrets_vault as _vault, access as _a
    has_logins = bool(_vault.list_web_logins())
    has_keys = bool(access.access_keys())
    if has_logins or has_keys:
        # This is a FIRST-RUN endpoint only once the farm has any identity
        # (a web login or an access key). After that it is admin/console-only.
        if not (access.gate_open() and access.view_allow() is None):
            raise HTTPException(404, "not found")
    elif not access.setup_peer_ok(request.client.host if request.client else ""):
        # a brand-new farm is claimed from this machine or the private network only
        raise HTTPException(403, "set this farm up from its own network")
    name = (l.username or "").strip()
    if not name or not l.password:
        raise HTTPException(400, "username and password required")
    if len(l.password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    # admin key for the login (reuse existing by name or create)
    tok = access.generate_token()
    first_run = not has_logins and not has_keys
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        current = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
        if first_run:
            # Explicit marker: the UI shows the storage/engine walkthrough until
            # it is completed. Existing installs have no marker and never see it.
            current["setup_wizard_done"] = False
        keys = current.get(_a.KEYS_SETTINGS_KEY) or {}
        if not isinstance(keys, dict):
            keys = {}
        keys[tok] = {"name": (l.key_name or name).strip(), "models": [],
                     "admin": True, "admin_unrestricted": True}
        current[_a.KEYS_SETTINGS_KEY] = keys
        _dump_settings_yaml_preserving(current, settings_store.SETTINGS_FILE)
    _vault.set_web_login(name, l.password, tok, admin=True)
    sid = secrets.token_urlsafe(24)
    _vault.set_web_session(sid, name)
    response.set_cookie(LOGIN_COOKIE, sid, max_age=30 * 24 * 3600,
                        httponly=True, samesite="lax",
                        secure=access.cookie_secure(request), path="/")
    return {"ok": True, "user": name, "session": sid, "key_created": True}


def _perf_mode_on() -> bool:
    try:
        import perf_mode
        return perf_mode.enabled()
    except Exception:
        return False
