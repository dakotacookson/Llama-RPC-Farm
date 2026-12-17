"""Single sign-on routes (see src/sso.py for the model).

Public (login screen, no session yet):
  GET /api/auth/sso/providers        enabled providers for the buttons
  GET /api/auth/sso/{id}/start       302 to the provider
  GET /api/auth/sso/{id}/callback    provider returns here; sets farm_session

Admin only:
  GET  /api/auth/sso/config          settings (secrets as set/unset flags)
  POST /api/auth/sso/config          validate + save (client secrets to vault)
  POST /api/auth/sso/{id}/test       check discovery and show the redirect URL
  GET  /api/auth/sso/users           SSO users and invites
  POST /api/auth/sso/users           invite someone by email before their first sign-in
  POST /api/auth/sso/users/{masked}  turn off/on, lock groups, set groups
  DELETE /api/auth/sso/users/{masked}  remove (signs them out everywhere)
  POST /api/auth/sso/users/cleanup   remove users of providers that were removed

Password login (/api/auth/login) is untouched; SSO only adds a second way
to obtain the same session cookie.
"""
import logging
import urllib.parse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

import access
import sso
from web_shared import LOGIN_COOKIE

router = APIRouter()
log = logging.getLogger("farm.sso")
_STATE_PATH = "/api/auth/sso/"


def _require_admin(request: Request):
    if not access.is_admin(None):
        raise HTTPException(403, "this action needs an admin access key")


def _fail(code):
    resp = RedirectResponse("/?sso_error=" + urllib.parse.quote(code),
                            status_code=303)
    resp.delete_cookie(sso.STATE_COOKIE, path=_STATE_PATH)
    return resp


@router.get("/api/auth/sso/providers")
async def sso_providers():
    return {"providers": sso.public_providers(), "errors": sso.ERRORS}


@router.get("/api/auth/sso/{pid}/start")
async def sso_start(pid: str, request: Request, next: str = "/"):
    try:
        url, state = await run_in_threadpool(sso.start, request, pid, next)
    except sso.SSOError as e:
        log.warning("sso start %s failed: %s %s", pid, e.code, e.detail)
        return _fail(e.code)
    resp = RedirectResponse(url, status_code=302)
    # Binds the one-time state to THIS browser: a callback URL replayed in
    # another browser (login CSRF / session fixation) has no matching cookie.
    resp.set_cookie(sso.STATE_COOKIE, state, max_age=sso.STATE_TTL,
                    httponly=True, samesite="lax",
                    secure=access.cookie_secure(request), path=_STATE_PATH)
    return resp


@router.get("/api/auth/sso/{pid}/callback")
async def sso_callback(pid: str, request: Request, code: str = "",
                       state: str = "", error: str = ""):
    cookie_state = request.cookies.get(sso.STATE_COOKIE) or ""
    if error:
        # consume the state so it cannot be reused, then report
        sso._pop_state(state)
        log.info("sso %s: provider returned error %s", pid, error[:80])
        sso.record_result(pid, False, "provider", error[:80])
        return _fail("provider")
    try:
        p, ident, nxt = await run_in_threadpool(
            sso.finish, request, pid, code, state, cookie_state)
        groups, admin = sso.authorize(p, ident)
        tok, changed = await run_in_threadpool(
            sso.upsert_key, p, ident, groups, admin)
        sid = await run_in_threadpool(sso.create_session, p, ident, tok,
                                      admin)
    except sso.SSOError as e:
        log.warning("sso %s sign-in refused: %s %s", pid, e.code, e.detail)
        sso.record_result(pid, False, e.code, e.detail)
        return _fail(e.code)
    sso.record_result(pid, True)
    if changed:
        try:
            from routes.views import _access_save_autopush
            _access_save_autopush()
        except Exception:
            pass
    log.info("sso %s: signed in %s (groups=%s admin=%s)", pid,
             ident.get("email") or ident["sub"][:12], groups, admin)
    resp = RedirectResponse(nxt, status_code=303)
    resp.delete_cookie(sso.STATE_COOKIE, path=_STATE_PATH)
    resp.set_cookie(LOGIN_COOKIE, sid, max_age=30 * 24 * 3600,
                    httponly=True, samesite="lax",
                    secure=access.cookie_secure(request), path="/")
    return resp


@router.get("/api/auth/sso/config")
async def sso_config_get(request: Request):
    _require_admin(request)
    out = await run_in_threadpool(sso.admin_view)
    out["redirect_base"] = sso.public_base(request)
    out["groups"] = sorted(access.access_groups().keys())
    return out


@router.post("/api/auth/sso/config")
async def sso_config_save(body: dict, request: Request):
    _require_admin(request)
    try:
        out = await run_in_threadpool(sso.save_config, body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    out["redirect_base"] = sso.public_base(request)
    out["groups"] = sorted(access.access_groups().keys())
    return out


@router.post("/api/auth/sso/{pid}/test")
async def sso_test(pid: str, request: Request):
    """Check a saved provider without signing anyone in."""
    _require_admin(request)
    try:
        p = sso.provider(pid, require_enabled=False)
    except sso.SSOError:
        raise HTTPException(404, "no such provider")
    out = {"id": pid, "redirect_uri": sso.redirect_uri(request, pid),
           "client_secret_set": bool(sso.client_secret(pid)), "ok": True,
           "checks": []}
    if p["type"] == "github":
        out["checks"].append("GitHub uses fixed endpoints; register the "
                             "redirect URI as the OAuth app callback.")
        return out
    try:
        disc = await run_in_threadpool(sso.discovery, p, True)
        out["checks"].append(f"discovery OK: issuer {disc['issuer']}")
        keys = await run_in_threadpool(sso._jwks, disc["jwks_uri"], True)
        out["checks"].append(f"signing keys OK: {len(keys)} published")
        if p["group_map"] or p["admin_groups"]:
            out["checks"].append(
                f"group mapping reads the '{p['groups_claim']}' claim; make "
                "sure the provider includes it in the ID token or userinfo")
    except sso.SSOError as e:
        out["ok"] = False
        out["checks"].append(f"{sso.ERRORS.get(e.code)} {e.detail}".strip())
    return out


def _masked_users():
    from web_shared import _mask_token
    out = []
    for u in sso.users():
        u = dict(u)
        u["id"] = _mask_token(u.pop("token"))
        out.append(u)
    return out


def _token_for(masked):
    from web_shared import _mask_token
    for u in sso.users():
        if _mask_token(u["token"]) == masked:
            return u["token"]
    raise HTTPException(404, "no such single sign-on user")


def _changed():
    try:
        from routes.views import _access_save_autopush
        _access_save_autopush()
    except Exception:
        pass


@router.get("/api/auth/sso/users")
async def sso_users(request: Request):
    _require_admin(request)
    return {"users": await run_in_threadpool(_masked_users),
            "groups": sorted(access.access_groups().keys())}


@router.post("/api/auth/sso/users")
async def sso_invite(body: dict, request: Request):
    _require_admin(request)
    try:
        await run_in_threadpool(
            sso.invite, body.get("email"), body.get("provider") or "*", body.get("groups") or [],
            bool(body.get("admin")), body.get("groups_locked", True) is not False)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _changed()
    return {"ok": True, "users": await run_in_threadpool(_masked_users)}


@router.post("/api/auth/sso/users/cleanup")
async def sso_cleanup(request: Request):
    _require_admin(request)
    out = await run_in_threadpool(lambda: sso.remove_users(sso.orphan_tokens()))
    if out["removed"]:
        _changed()
    return dict(out, users=await run_in_threadpool(_masked_users))


@router.post("/api/auth/sso/users/{masked}")
async def sso_user_update(masked: str, body: dict, request: Request):
    _require_admin(request)
    tok = await run_in_threadpool(_token_for, masked)
    if body.get("disabled") and tok == (access.request_token_from_scope(request.scope) or ""):
        raise HTTPException(400, "you cannot turn off the account you are signed in with")
    try:
        out = await run_in_threadpool(
            lambda: sso.update_user(tok, disabled=body.get("disabled"),
                                    groups_locked=body.get("groups_locked"),
                                    groups=body.get("groups"), admin=body.get("admin")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    _changed()
    return dict(out, users=await run_in_threadpool(_masked_users))


@router.delete("/api/auth/sso/users/{masked}")
async def sso_user_remove(masked: str, request: Request):
    _require_admin(request)
    tok = await run_in_threadpool(_token_for, masked)
    if tok == (access.request_token_from_scope(request.scope) or ""):
        raise HTTPException(400, "you cannot remove the account you are signed in with")
    out = await run_in_threadpool(sso.remove_users, [tok])
    _changed()
    return dict(out, users=await run_in_threadpool(_masked_users))
