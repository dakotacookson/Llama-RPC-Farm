"""Skills catalog for remote clients — scoped per access key.

Serves the local skills store (default ``.skills``) as an OpenCode-compatible
remote catalog::

    GET /skills                   -> {"skills": [{name, version?, files: [...]}]}
    GET /skills/index.json        -> same
    GET /skills/<path>            -> raw skill file (SKILL.md, references, ...)

Auth mirrors the per-key MCP allowlist: a key record may carry a ``skills``
list (``None`` = all skills). The key is read from ``Authorization: Bearer`` /
``X-Api-Key`` / the web session cookie. Because OpenCode sends no auth header,
the same catalog is also reachable under a key-in-path base::

    /skills/k/<key>/index.json
    /skills/k/<key>/<slug>/SKILL.md

Point OpenCode at ``http://hub:8199/skills/k/<derived-token>`` (see
``/api/addons/skills`` for the scoped URL). The derived token is an HMAC of
the access key, not the key itself; raw keys in the URL are REJECTED. Prefer
header auth (Authorization: Bearer <key>) where the client supports it.
"""
import hashlib
import hmac
import io
import mimetypes
import os
import secrets
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

import access
from farm_addons import builtin_skills, skills
from public_errors import public_error
from safe_paths import under

router = APIRouter()

_BLOCKED = {".git", ".hg", ".svn"}


def _root() -> str:
    return os.path.realpath(skills.store_dir())


def _token(request: Request) -> str:
    return (access.request_key(request)
            or access.request_token_from_scope(request.scope) or "")


def _secret() -> str:
    import settings_store  # local: avoids an import cycle
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        try:
            import settings_store
            st = settings_store._load_settings_yaml_preserving(
                settings_store.SETTINGS_FILE)
            sec = st.get("skills_token_secret")
            if not sec:
                sec = secrets.token_hex(32)
                st["skills_token_secret"] = sec
                settings_store._dump_settings_yaml_preserving(
                    st, settings_store.SETTINGS_FILE)
            return str(sec)
        except Exception:
            return os.environ.get("FARM_SECRET_KEY") or "farm-skills-fallback"


def derive(key: str) -> str:
    """Stable, non-reversible token for a key (safe to put in a URL)."""
    sec = _secret().encode("utf-8")
    return hmac.new(sec, ("skills:" + (key or "")).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


def _resolve_token(token: str) -> str:
    """Map a URL token (derived) or a raw key to an access-key token."""
    tok = (token or "").strip()
    if not tok:
        return ""
    try:
        for k in access.access_keys():
            if hmac.compare_digest(derive(k), tok):
                return k
    except Exception:
        pass
    return ""


def _scope(token: str):
    """(allowed_or_None, key_record). None = every skill.

    Non-admin keys see shared/global skills plus their own private uploads
    (and any explicitly granted slugs). Other users' private skills stay
    hidden unless an admin grants them explicitly.
    """
    token = (token or "").strip()
    if not token:
        if access.first_run():
            return None, {}
        raise HTTPException(401, "access key required",
                            headers={"WWW-Authenticate": "Bearer"})
    rec = access.key_record(token)
    if not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    return skills.scope_for_record(rec, token), rec


def _allowed(token: str):
    return _scope(token)[0]


def allowed_for_request(request: Request):
    """Effective skill allowlist for this request (None = all)."""
    return _scope(_token(request))[0]


def build_manifest(allowed=None) -> dict:
    root = _root()
    out = []
    for slug in sorted(os.listdir(root)):
        if allowed is not None and slug not in allowed:
            continue
        base = os.path.join(root, slug)
        skill_md = os.path.join(base, "SKILL.md")
        if not os.path.isdir(base) or not os.path.isfile(skill_md):
            continue
        try:
            meta, _ = skills._frontmatter(
                open(skill_md, encoding="utf-8").read())
        except Exception:
            continue
        files = []
        for dirpath, dirnames, fs in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _BLOCKED]
            for f in fs:
                # opencode fetches <base>/<name>/<file> and requires the
                # literal "SKILL.md" entry, so list paths relative to the
                # SKILL DIR (not the store root).
                rel = os.path.relpath(os.path.join(dirpath, f), base)
                files.append(rel.replace(os.sep, "/"))
        entry = {"name": slug, "files": sorted(files)}
        metadata = meta.get("metadata")
        if isinstance(metadata, dict) and metadata.get("version"):
            entry["version"] = str(metadata["version"])
        out.append(entry)
    # Built-ins are always visible and read-only.
    for e in builtin_skills.entries():
        out.append({"name": e["slug"], "files": ["SKILL.md"],
                    "version": e["version"], "builtin": True})
    return {"skills": out}


def _resolve(path: str) -> str:
    if any(seg in _BLOCKED for seg in path.replace("\\", "/").split("/")):
        raise HTTPException(404, "not found")
    try:
        target = under(_root(), path)
    except ValueError:
        raise HTTPException(404, "not found") from None
    if not os.path.isfile(target):
        raise HTTPException(404, "not found")
    return target


def _zip_bytes(allowed, request=None, key=""):
    root = _root()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if request is not None:
            for slug, text in builtin_skills.zip_entries(request, key):
                zf.writestr(f"{slug}/SKILL.md", text)
        for slug in sorted(os.listdir(root)):
            if allowed is not None and slug not in allowed:
                continue
            base = os.path.join(root, slug)
            if not os.path.isfile(os.path.join(base, "SKILL.md")):
                continue
            for dirpath, dirnames, fs in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in _BLOCKED]
                for f in fs:
                    full = os.path.join(dirpath, f)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    zf.write(full, rel)
    return buf.getvalue()


def _zip_response(allowed, request=None, key=""):
    try:
        data = _zip_bytes(allowed, request, key)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "skills store unavailable")
    return Response(
        content=data, media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="farm-skills.zip"'})


def _respond(path: str, allowed, request=None, key=""):
    if path in ("", "index.json"):
        return JSONResponse(build_manifest(allowed))
    clean = path.replace("\\", "/").strip("/")
    slug = clean.split("/")[0]
    if builtin_skills.is_builtin(slug):
        if clean != f"{slug}/SKILL.md":
            raise HTTPException(404, "not found")
        text = builtin_skills.render(slug, request, key)
        return Response(content=text, media_type="text/markdown",
                        headers={"Cache-Control": "no-store",
                                 "Vary": "Authorization"})
    if allowed is not None and slug not in allowed:
        raise HTTPException(404, "not found")
    try:
        target = _resolve(path)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "skills store unavailable")
    ctype, _ = mimetypes.guess_type(target)
    with open(target, "rb") as f:
        data = f.read()
    return Response(content=data, media_type=ctype or "application/octet-stream")


@router.get("/skills")
@router.get("/skills/index.json")
async def skills_manifest(request: Request):
    try:
        return JSONResponse(build_manifest(_allowed(_token(request))))
    except HTTPException:
        raise
    except Exception as exc:
        return JSONResponse(
            {"error": public_error(exc, "skills store unavailable")}, status_code=503)


@router.get("/skills/k/{token}")
@router.get("/skills/k/{token}/index.json")
async def skills_manifest_key(token: str):
    try:
        return JSONResponse(build_manifest(_allowed(_resolve_token(token))))
    except HTTPException:
        raise
    except Exception as exc:
        return JSONResponse(
            {"error": public_error(exc, "skills store unavailable")}, status_code=503)


@router.get("/skills/k/{token}/export.zip")
async def skills_zip_key(token: str, request: Request):
    tok = _resolve_token(token)
    return _zip_response(_allowed(tok), request, tok)


@router.get("/skills/k/{token}/{path:path}")
async def skills_file_key(token: str, path: str, request: Request):
    tok = _resolve_token(token)
    return _respond(path, _allowed(tok), request, tok)


@router.get("/skills/export.zip")
async def skills_zip(request: Request):
    tok = _token(request)
    return _zip_response(_allowed(tok), request, tok)


@router.get("/skills/{path:path}")
async def skills_file(request: Request, path: str):
    tok = _token(request)
    return _respond(path, _allowed(tok), request, tok)


@router.get("/.well-known/skills")
@router.get("/.well-known/skills/index.json")
async def well_known_manifest(request: Request):
    try:
        return JSONResponse(build_manifest(_allowed(_token(request))))
    except HTTPException:
        raise
    except Exception as exc:
        return JSONResponse(
            {"error": public_error(exc, "skills store unavailable")}, status_code=503)


@router.get("/.well-known/skills/export.zip")
async def well_known_zip(request: Request):
    tok = _token(request)
    return _zip_response(_allowed(tok), request, tok)


@router.get("/.well-known/skills/{path:path}")
async def well_known_file(request: Request, path: str):
    tok = _token(request)
    return _respond(path, _allowed(tok), request, tok)
