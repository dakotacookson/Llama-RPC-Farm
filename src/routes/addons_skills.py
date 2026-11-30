"""Farm Addons: Skills registry + export (/api/addons/skills/*)."""
import json

import pydantic
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

import access
from farm_addons import skills, skills_index
from routes import skills_host

router = APIRouter()


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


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


@router.get("/api/addons/skills")
async def list_skills(r: Request):
    tok = (access.request_key(r)
           or access.request_token_from_scope(r.scope) or "")
    allow = access.request_skills_allow(r)
    items = skills.list_skills()
    if allow is not None:
        items = [s for s in items
                 if (s.get("slug") or s.get("name")) in allow]
    scoped = ("/skills/k/" + skills_host.derive(tok)) if tok else None
    return {"skills": items,
            "dir": skills.store_dir(),
            "repo": skills.repo_root(),
            "skills_url": "/skills",
            "skills_scoped_url": scoped}


@router.get("/api/addons/skills/export.zip")
async def export_skills(r: Request):
    allow = access.request_skills_allow(r)
    data = skills.export_zip(allow)
    return Response(
        content=data, media_type="application/zip",
        headers={"Content-Disposition":
                 'attachment; filename="farm-addons-skills.zip"'})


@router.post("/api/addons/skills")
async def create_skill(k: CustomIn):
    _require_admin()
    try:
        slug = skills.create_skill(k.name, k.description, k.body, k.license)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "slug": slug}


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
    _require_admin()
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty upload")
    try:
        installed, errors = skills.install_zip_bytes(data)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": bool(installed), "installed": installed, "errors": errors}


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
            yield emit({"event": "error", "error": str(e)})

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


@router.get("/api/addons/skills/{slug}")
async def get_skill(slug: str, r: Request):
    allow = access.request_skills_allow(r)
    if allow is not None and slug not in allow:
        raise HTTPException(404, "not found")
    s = skills.get_skill(slug)
    if not s:
        raise HTTPException(404, "not found")
    return s


@router.put("/api/addons/skills/{slug}")
async def save_skill(slug: str, k: ContentIn):
    _require_admin()
    try:
        skills.save_skill(slug, k.content)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/api/addons/skills/{slug}")
async def delete_skill(slug: str):
    _require_admin()
    if not skills.delete_skill(slug):
        raise HTTPException(404, "not found")
    return {"ok": True}
