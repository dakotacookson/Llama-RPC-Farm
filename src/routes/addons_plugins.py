"""Farm Addons: desktop plugin catalog + shared commands."""
import json

import pydantic
from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile

import access
from farm_addons import commands_store, plugins_catalog, plugins_store

router = APIRouter()


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


@router.get("/api/addons/plugins")
async def list_plugins(request: Request):
    _require_admin()
    return {"plugins": plugins_store.list_plugins(),
            "dir": plugins_store.plugins_dir()}


@router.get("/api/addons/plugins/catalog")
async def plugin_catalog(request: Request, refresh: bool = False):
    _require_admin()
    try:
        return {"plugins": await plugins_catalog.fetch(force=refresh)}
    except Exception as e:
        raise HTTPException(502, f"catalog unavailable: {e}")


class InstallIn(pydantic.BaseModel):
    package: str = ""
    url: str = ""
    path: str = ""


@router.post("/api/addons/plugins/install")
async def install_plugin(k: InstallIn, request: Request):
    _require_admin()
    try:
        if k.path:
            return {"ok": True, **plugins_store.install_path(k.path)}
        if k.url:
            import httpx
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
                r = await c.get(k.url)
                r.raise_for_status()
            return {"ok": True, **plugins_store.install_zip(r.content)}
        if not k.package:
            raise ValueError("package, url, or path required")
        return {"ok": True, **plugins_store.install_npm(k.package)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"install failed: {e}")


@router.get("/api/addons/plugins/client-config")
async def plugin_client_config(request: Request):
    _require_admin()
    items = plugins_store.list_plugins()
    names = [str(x.get("package") or "") for x in items
             if x.get("enabled") is not False and x.get("package")]
    npx = [str(x.get("name") or x.get("id")) for x in items
           if x.get("enabled") is not False and not x.get("package")]
    text = (json.dumps({"plugin": names}, indent=2) if names
            else '{\n  "plugin": []\n}')
    if npx:
        text += ("\n\n// Farm-managed plugins synced by the companion: "
                 + ", ".join(npx))
    return {"text": text, "plugins": names,
            "bundle_url": str(request.base_url).rstrip("/") +
            "/api/addons/plugins/bundle"}


@router.get("/api/addons/plugins/{plugin_id}/download")
async def download_plugin(plugin_id: str, request: Request):
    _require_admin()
    try:
        data = plugins_store.download_zip(plugin_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition":
                             f'attachment; filename="{plugin_id}.zip"'})


@router.get("/api/addons/plugins/bundle")
async def plugin_bundle(request: Request):
    items = plugins_store.bundle()
    allow = access.request_plugins_allow(request)
    if allow is not None:
        items = [p for p in items if str(p.get("id") or "") in allow]
    return {"plugins": items}


class PluginIn(pydantic.BaseModel):
    id: str = ""
    name: str = ""
    version: str = ""
    enabled: bool = True
    timeout_ms: int = 60000
    code: str = ""


@router.post("/api/addons/plugins")
async def save_plugin(k: PluginIn, request: Request):
    _require_admin()
    try:
        return {"ok": True, **plugins_store.save_plugin(
            k.id, {"name": k.name, "version": k.version,
                   "enabled": k.enabled, "timeout_ms": k.timeout_ms},
            k.code)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/api/addons/plugins/import")
async def import_plugin(request: Request, file: UploadFile = File(...)):
    _require_admin()
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(413, "plugin zip too large")
    try:
        return {"ok": True, **plugins_store.install_zip(data)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/api/addons/plugins/{plugin_id}")
async def delete_plugin(plugin_id: str, request: Request):
    _require_admin()
    if not plugins_store.delete_plugin(plugin_id):
        raise HTTPException(404, "plugin not found")
    return {"ok": True}


@router.get("/api/addons/commands")
async def list_commands(request: Request):
    _require_admin()
    return {"commands": commands_store.list_commands()}


class CommandsIn(pydantic.BaseModel):
    commands: list = []


@router.put("/api/addons/commands")
async def save_commands(k: CommandsIn, request: Request):
    _require_admin()
    return {"ok": True,
            "commands": commands_store.save_commands(k.commands)}
