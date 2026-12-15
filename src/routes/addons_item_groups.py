"""Farm Addons: organizational item groups (MCP, Skills, Prompts, Plugins)."""
import pydantic
from fastapi import APIRouter, HTTPException

from farm_addons import item_groups

router = APIRouter()


class GroupIn(pydantic.BaseModel):
    kind: str
    id: str = ""
    name: str = ""
    description: str = ""
    members: list[str] = []


@router.get("/api/addons/item-groups")
async def list_item_groups(kind: str = ""):
    return {"groups": item_groups.list_groups(kind)}


@router.get("/api/addons/item-groups/{kind}/{gid}")
async def get_item_group(kind: str, gid: str):
    g = item_groups.get_group(kind, gid)
    if not g:
        raise HTTPException(404, "not found")
    return {"group": g}


@router.post("/api/addons/item-groups")
async def save_item_group(k: GroupIn):
    data = k.model_dump()
    if not data.get("id"):
        import re
        data["id"] = re.sub(r"[^a-z0-9]+", "-", str(
            data.get("name") or "").lower()).strip("-")[:60]
    try:
        g = item_groups.save_group(data)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "group": g}


@router.delete("/api/addons/item-groups/{kind}/{gid}")
async def delete_item_group(kind: str, gid: str):
    if not item_groups.delete_group(kind, gid):
        raise HTTPException(404, "not found")
    return {"ok": True}
