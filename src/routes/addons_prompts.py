"""Farm Addons: Prompt library (/api/addons/prompts/*)."""
from __future__ import annotations

import pydantic
from fastapi import APIRouter, HTTPException, Request, Response

import access
from farm_addons import plain_http, prompts

router = APIRouter()
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _token(r: Request) -> str:
    return (access.request_key(r)
            or access.request_token_from_scope(r.scope) or "")


def _actor(r: Request):
    tok = _token(r)
    rec = access.key_record(tok) if tok else None
    if tok and not rec:
        raise HTTPException(401, "invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
    admin = bool(rec and rec.get("admin")) or (
        not tok and (access.first_run() or access.is_admin(None)))
    return {"token": tok, "admin": admin,
            "name": str((rec or {}).get("name") or "")}


def _guard(actor):
    oid = prompts.owner_id(actor["token"]) if actor["token"] else ""

    def check(slug):
        if actor["admin"]:
            return None
        if slug not in {p["slug"] for p in prompts.list_prompts()}:
            return None
        own = prompts.owner_of(slug)
        if own and own.get("owner") == oid:
            return None
        if not own:
            return "slug already exists as a shared prompt"
        return "slug is owned by another user"
    return check


def _claim(actor, slugs):
    if actor["admin"]:
        return
    for slug in slugs:
        prompts.set_owner(slug, actor["token"], actor["name"])


def _allowed_for_request(r: Request):
    tok = _token(r)
    if not tok:
        return None if (access.first_run() or access.is_admin(None)) else set()
    rec = access.key_record(tok)
    if not rec:
        return set()
    return prompts.scope_for_record(rec, tok)


class PromptIn(pydantic.BaseModel):
    name: str
    description: str = ""
    body: str = ""
    tags: list[str] = []
    model: str = ""
    agent: str = ""


class ContentIn(pydantic.BaseModel):
    content: str


class InstallIn(pydantic.BaseModel):
    url: str = ""
    id: str = ""


@router.get("/api/addons/prompts")
async def list_prompts(r: Request):
    allow = _allowed_for_request(r)
    items = [p for p in prompts.list_prompts()
             if allow is None or p["slug"] in allow]
    tok = _token(r)
    plain = plain_http.base_url(r) if plain_http.enabled() else ""
    scoped = ""
    if tok:
        from routes.prompts_host import derive
        scoped = "/prompts/k/" + derive(tok)
    return {"prompts": items, "dir": prompts.store_dir(),
            "prompts_plain_url": (plain + "/prompts") if plain else "",
            "prompts_plain_scoped_url": (plain + scoped) if (plain and scoped) else ""}


@router.post("/api/addons/prompts")
async def create_prompt(k: PromptIn, r: Request):
    actor = _actor(r)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        slug = prompts.create_prompt(k.name, k.description, k.body, k.tags,
                                     k.model, k.agent, guard=_guard(actor))
    except Exception as e:
        raise HTTPException(400, str(e))
    _claim(actor, [slug])
    return {"ok": True, "slug": slug, "owner": None if actor["admin"]
            else (actor["name"] or "key")}


@router.get("/api/addons/prompts/catalog")
async def catalog(refresh: bool = False, q: str = "", page: int = 1,
                  per_page: int = 20, category: str = "",
                  industry: str = "", usecase: str = "",
                  sort: str = "new"):
    items = await prompts.fetch_catalog(force=refresh)
    return prompts.catalog_page(items, q, page, per_page, category,
                                industry, usecase, sort)


@router.post("/api/addons/prompts/install")
async def install(k: InstallIn, r: Request):
    actor = _actor(r)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    try:
        if k.id:
            items = await prompts.fetch_catalog()
            item = next((x for x in items if str(x.get("id")) == k.id), None)
            if not item:
                raise ValueError("catalog prompt not found")
            slug = prompts.create_prompt(
                str(item.get("name") or item.get("id")),
                str(item.get("description") or ""),
                str(item.get("body") or item.get("prompt") or ""),
                item.get("tags") if isinstance(item.get("tags"), list) else [],
                str(item.get("model") or ""), str(item.get("agent") or ""),
                source=str(k.id), guard=_guard(actor))
            installed, errors = [slug], []
        elif k.url:
            installed, errors = await prompts.install_url(
                k.url, guard=_guard(actor))
        else:
            raise ValueError("url or catalog id is required")
        _claim(actor, installed)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": bool(installed), "installed": installed, "errors": errors}


@router.post("/api/addons/prompts/upload")
async def upload_prompt(request: Request, filename: str = ""):
    actor = _actor(request)
    if not (actor["admin"] or actor["token"]):
        raise HTTPException(401, "access key required")
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty upload")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "prompt upload is too large")
    installed, errors = prompts.install_zip_bytes(data, guard=_guard(actor))
    _claim(actor, installed)
    return {"ok": bool(installed), "installed": installed, "errors": errors}


@router.get("/api/addons/prompts/export.zip")
async def export_prompts(r: Request):
    allow = _allowed_for_request(r)
    data = prompts.export_zip(allow)
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="farm-prompts.zip"'})


@router.get("/api/addons/prompts/client-config")
async def prompt_client_config(r: Request):
    tok = _token(r)
    allow = _allowed_for_request(r)
    items = [p for p in prompts.list_prompts()
             if allow is None or p["slug"] in allow]
    base = (plain_http.base_url(r) if plain_http.enabled()
            else str(r.base_url).rstrip("/"))
    from routes.prompts_host import derive
    scoped = base + "/prompts/k/" + derive(tok) if tok else ""
    lines = ["# Farm prompt library", "",
             "This key may use these prompts:", ""]
    for p in items:
        lines.append(f"- {p['slug']}: {p.get('description') or p.get('name')}")
    lines += ["", "Scoped catalog:", scoped or "(requires an access key)",
              "", "The catalog returns index.json plus <slug>/PROMPT.md."]
    return {"text": "\n".join(lines) + "\n", "scoped_url": scoped,
            "prompts": items}


@router.get("/api/addons/prompts/{slug}")
async def get_prompt(slug: str, r: Request):
    allow = _allowed_for_request(r)
    if allow is not None and slug not in allow:
        raise HTTPException(404, "not found")
    p = prompts.get_prompt(slug)
    if not p:
        raise HTTPException(404, "not found")
    return p


@router.put("/api/addons/prompts/{slug}")
async def save_prompt(slug: str, k: ContentIn, r: Request):
    actor = _actor(r)
    if not actor["admin"]:
        if not actor["token"]:
            raise HTTPException(401, "access key required")
        own = prompts.owner_of(slug)
        if not own or own.get("owner") != prompts.owner_id(actor["token"]):
            raise HTTPException(403, "you can only edit your own prompts")
    try:
        prompts.save_prompt(slug, k.content)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/api/addons/prompts/{slug}")
async def delete_prompt(slug: str, r: Request):
    actor = _actor(r)
    if not actor["admin"]:
        if not actor["token"]:
            raise HTTPException(401, "access key required")
        own = prompts.owner_of(slug)
        if not own or own.get("owner") != prompts.owner_id(actor["token"]):
            raise HTTPException(403, "you can only delete your own prompts")
    if not prompts.delete_prompt(slug):
        raise HTTPException(404, "not found")
    return {"ok": True}
