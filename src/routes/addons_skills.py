"""Farm Addons: Skills registry + export (/api/addons/skills/*)."""
import json

import pydantic
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

import access
from farm_addons import builtin_skills, plain_http, skill_curator, skills, skills_index
from routes import skills_host
from public_errors import public_error

router = APIRouter()

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB per skill zip


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


def _actor(r: Request):
    """Resolve the caller's key. Admin/console may manage everything; a
    normal key may only touch skills it owns."""
    tok = (access.request_key(r)
           or access.request_token_from_scope(r.scope) or "")
    rec = access.key_record(tok) if tok else None
    if tok and not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    admin = bool(rec and rec.get("admin")) or (
        not tok and (access.first_run() or access.is_admin(None)))
    return {"token": tok, "admin": admin,
            "name": str((rec or {}).get("name") or "")}


def _guard(actor):
    """Reject overwriting shared skills or another user's private skill."""
    oid = skills.owner_id(actor["token"]) if actor["token"] else ""

    def check(slug):
        if builtin_skills.is_builtin(slug):
            return "built-in skill is read-only"
        if actor["admin"]:
            return None
        if slug not in skills.installed_slugs():
            return None
        owner = skills.owner_of(slug)
        if owner and owner.get("owner") == oid:
            return None
        if not owner:
            return "slug already exists as a shared skill"
        return "slug is owned by another user"
    return check


def _claim(actor, slugs):
    if actor["admin"]:
        return
    for slug in slugs:
        skills.set_owner(slug, actor["token"], actor["name"])


class CustomIn(pydantic.BaseModel):
    name: str
    description: str
    body: str = ""
    license: str = ""


class InstallIn(pydantic.BaseModel):
    url: str = ""
    path: str = ""


class ContentIn(pydantic.BaseModel):
    content: str


class DescriptionIn(pydantic.BaseModel):
    description: str = ""


@router.get("/api/addons/skills")
async def list_skills(r: Request):
    tok = (access.request_key(r)
           or access.request_token_from_scope(r.scope) or "")
    allow = skills_host.allowed_for_request(r)
    items = skills.list_skills()
    if allow is not None:
        items = [s for s in items
                 if (s.get("slug") or s.get("name")) in allow]
    items = builtin_skills.entries() + items
    scoped = ("/skills/k/" + skills_host.derive(tok)) if tok else None
    plain = plain_http.base_url(r) if plain_http.enabled() else ""
    return {"skills": items,
            "dir": skills.store_dir(),
            "repo": skills.repo_root(),
            "skills_url": "/skills",
            "skills_scoped_url": scoped,
            "skills_plain_url": (plain + "/skills") if plain else "",
            "skills_plain_scoped_url": (plain + scoped) if (plain and scoped) else ""}


@router.get("/api/addons/skills/export.zip")
async def export_skills(r: Request):
    allow = skills_host.allowed_for_request(r)
    tok = (access.request_key(r)
           or access.request_token_from_scope(r.scope) or "")
    data = skills.export_zip(allow, extras=builtin_skills.zip_entries(r, tok))
    return Response(
        content=data, media_type="application/zip",
        headers={"Content-Disposition":
                 'attachment; filename="farm-addons-skills.zip"'})


@router.post("/api/addons/skills")
async def create_skill(k: CustomIn, r: Request):
    actor = _actor(r)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        slug = skills.create_skill(k.name, k.description, k.body, k.license,
                                   guard=_guard(actor))
    except Exception as e:
        raise HTTPException(400, str(e))
    _claim(actor, [slug])
    return {"ok": True, "slug": slug, "owner": None if actor["admin"]
            else (actor["name"] or "key")}


@router.post("/api/addons/skills/install")
async def install_skill(k: InstallIn):
    _require_admin()
    try:
        if k.path:
            installed, errors = skills.install_path(k.path)
        else:
            installed, errors = await skills.install_url(k.url)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": bool(installed), "installed": installed, "errors": errors}


@router.post("/api/addons/skills/upload")
async def upload_skill(request: Request, filename: str = ""):
    actor = _actor(request)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "skill zip is too large (max 25 MiB)")
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty upload")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "skill zip is too large (max 25 MiB)")
    try:
        installed, errors = skills.install_zip_bytes(
            data, guard=_guard(actor))
    except Exception as e:
        raise HTTPException(400, str(e))
    _claim(actor, installed)
    return {"ok": bool(installed), "installed": installed, "errors": errors,
            "owner": None if actor["admin"] else (actor["name"] or "key")}


@router.get("/api/addons/skills/catalog/stream")
async def catalog_stream(refresh: bool = False):
    def emit(obj):
        return json.dumps(obj, default=str) + "\n"

    async def gen():
        fetched = 0
        pages = 0
        try:
            async for chunk in skills.iter_catalog(force=refresh):
                pages += 1
                fetched += len(chunk)
                yield emit({"event": "page", "pages": pages,
                            "fetched": fetched, "items": chunk})
            yield emit({"event": "done", "fetched": fetched,
                        "complete": skills.catalog_complete()})
        except Exception as e:
            yield emit({"event": "error", "error": public_error(e, "catalog fetch failed")})

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.get("/api/addons/skills/catalog")
async def catalog(refresh: bool = False):
    try:
        items = await skills.fetch_catalog(force=refresh)
    except Exception as e:
        raise HTTPException(502, f"catalog unavailable: {e}")
    return {"skills": items, "count": len(items)}


@router.get("/api/addons/skills/index/status")
async def index_status():
    return skills_index.status()


@router.post("/api/addons/skills/index/build")
async def index_build(force: bool = False):
    _require_admin()
    return skills_index.build(force=force)


@router.get("/api/addons/skills/index/categories")
async def index_categories():
    return {"categories": skills_index.categories()}


@router.get("/api/addons/skills/index")
async def index_query(q: str = "", page: int = 1, per_page: int = 20,
                      verified: bool = False, category: str = ""):
    return skills_index.query(q, page, per_page, verified, category)


@router.get("/api/addons/skills/registry")
async def search_registry(q: str = "", limit: int = 0):
    if not q.strip():
        return {"results": []}
    try:
        results = await skills.registry_search(q, limit)
    except Exception as e:
        raise HTTPException(502, f"registry unavailable: {e}")
    return {"results": results}


@router.get("/api/addons/skills/curator")
async def curator(r: Request):
    allow = skills_host.allowed_for_request(r)
    data = skill_curator.scan()
    if allow is not None:
        data["proposals"] = [p for p in data["proposals"]
                             if all(s in allow for s in p.get("slugs", []))]
        data["count"] = len(data["proposals"])
    return data


@router.post("/api/addons/skills/curator/scan")
async def curator_scan(r: Request, stale_days: int = 90):
    allow = skills_host.allowed_for_request(r)
    data = skill_curator.scan(stale_days=stale_days)
    if allow is not None:
        data["proposals"] = [p for p in data["proposals"]
                             if all(s in allow for s in p.get("slugs", []))]
        data["count"] = len(data["proposals"])
    return data


@router.get("/api/addons/skills/{slug}")
async def get_skill(slug: str, r: Request):
    allow = skills_host.allowed_for_request(r)
    if builtin_skills.is_builtin(slug):
        tok = (access.request_key(r)
               or access.request_token_from_scope(r.scope) or "")
        return {"slug": slug, "content": builtin_skills.render(slug, r, tok),
                "meta": {"name": slug},
                "files": ["SKILL.md"], "builtin": True, "readonly": True}
    if allow is not None and slug not in allow:
        raise HTTPException(404, "not found")
    s = skills.get_skill(slug)
    if not s:
        raise HTTPException(404, "not found")
    return s


@router.put("/api/addons/skills/{slug}")
async def save_skill(slug: str, k: ContentIn, r: Request):
    if builtin_skills.is_builtin(slug):
        raise HTTPException(403, "built-in skill is read-only")
    actor = _actor(r)
    if not actor["admin"]:
        if not actor["token"]:
            raise HTTPException(401, "access key required")
        owner = skills.owner_of(slug)
        if slug not in skills.installed_slugs():
            raise HTTPException(404, "not found")
        if not owner or owner.get("owner") != skills.owner_id(actor["token"]):
            raise HTTPException(403, "you can only edit your own skills")
    try:
        skills.save_skill(slug, k.content)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


def _assert_can_write(slug: str, r: Request):
    if builtin_skills.is_builtin(slug):
        raise HTTPException(403, "built-in skill is read-only")
    actor = _actor(r)
    if not actor["admin"]:
        if not actor["token"]:
            raise HTTPException(401, "access key required")
        owner = skills.owner_of(slug)
        if slug not in skills.installed_slugs():
            raise HTTPException(404, "not found")
        if not owner or owner.get("owner") != skills.owner_id(actor["token"]):
            raise HTTPException(403, "you can only edit your own skills")
    return actor


@router.post("/api/addons/skills/{slug}/description")
async def update_skill_description(slug: str, k: DescriptionIn, r: Request):
    """Apply a curator-suggested description to an owned skill."""
    _assert_can_write(slug, r)
    try:
        skills.update_description(slug, k.description)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/api/addons/skills/{slug}/touch")
async def touch_skill(slug: str, r: Request):
    """Mark an owned skill reviewed (updates its mtime; content unchanged)."""
    _assert_can_write(slug, r)
    try:
        skills.touch_skill(slug)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/api/addons/skills/{slug}")
async def delete_skill(slug: str, r: Request):
    if builtin_skills.is_builtin(slug):
        raise HTTPException(403, "built-in skill is read-only")
    actor = _actor(r)
    if not actor["admin"]:
        if not actor["token"]:
            raise HTTPException(401, "access key required")
        owner = skills.owner_of(slug)
        if not owner or owner.get("owner") != skills.owner_id(actor["token"]):
            raise HTTPException(403, "you can only delete your own skills")
    if not skills.delete_skill(slug):
        raise HTTPException(404, "not found")
    return {"ok": True}
