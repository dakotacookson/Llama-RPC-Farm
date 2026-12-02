"""Farm Addons: desktop plugin catalog + shared commands."""
import pydantic
from fastapi import APIRouter, File, HTTPException, Request, UploadFile

import access
from farm_addons import commands_store, plugins_store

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


@router.get("/api/addons/plugins/bundle")
async def plugin_bundle(request: Request):
    return {"plugins": plugins_store.bundle()}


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
