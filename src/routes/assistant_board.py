"""Kanban board HTTP API for the Harness.

See docs/kanban-board.md. Owner-scoped through the same auth/identity helpers as
the rest of the Assistant API. The board service is pure; this module wires it
to HTTP and publishes SSE change notices.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

import assistant_agents
import assistant_board
import assistant_events
import config_loader as cfg
import features

router = APIRouter(prefix="/api/assistant/board")


def _require_enabled():
    if not features.assistant_enabled():
        raise HTTPException(status_code=404, detail="not found")


def _asst():
    # Lazy import avoids an import cycle with routes/assistant.py.
    from routes import assistant
    return assistant


def _ctx(request: Request):
    a = _asst()
    owner = a._owner(request)
    key = a._store_key(request)
    user = a._login_name(request)

    async def _dispatch(card, model, _owner, _chat):
        return await a._board_spawn_for_request(card, request, model=model)

    try:
        assistant_board.set_owner_dispatcher(owner, _dispatch, ttl=3600)
    except Exception:
        pass
    return owner, key, user


def _publish(owner: str, chat_id: str, card_id: str = "", action: str = ""):
    try:
        assistant_events.publish(owner, {"type": "board", "chat_id": chat_id,
                                         "card_id": card_id, "action": action})
    except Exception:
        pass


def _err(e: assistant_board.BoardError):
    code = getattr(e, "code", "error")
    status = {"not_found": 404, "busy": 409, "blocked": 409,
              "no_capacity": 409, "no_dispatcher": 409,
              "already_decomposed": 409, "decomposition_limit": 409,
              "invalid": 400, "dispatch_failed": 502,
              "decomposer_unavailable": 503}.get(code, 400)
    raise HTTPException(status_code=status,
                        detail={"code": code, "message": str(e)})


@router.get("")
@router.get("/")
async def board_get(request: Request, chat_id: str = "", activity: int = 50):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    try:
        assistant_board.reclaim_stale(owner)
        return assistant_board.get_board(owner, chat_id, include_activity=activity)
    except assistant_board.BoardError as e:
        _err(e)


@router.get("/models")
async def board_models(request: Request, chat_id: str = ""):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    out = []
    try:
        models = cfg.list_models()
    except Exception:
        models = []
    for m in models:
        mid = str((m or {}).get("model_id") or "").strip()
        if not mid:
            continue
        try:
            cap = int(assistant_agents.subagent_capacity(mid))
        except Exception:
            cap = 0
        try:
            active = int(assistant_agents.active_count_for_model(owner, mid))
        except Exception:
            active = 0
        out.append({"id": mid, "name": mid, "capacity": cap, "active": active,
                    "spare": max(0, cap - active)})
    out.sort(key=lambda x: (-x["spare"], x["id"]))
    return {"models": out}


@router.get("/activity")
async def board_activity(request: Request, chat_id: str = "", since: int = 0,
                         limit: int = 100):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return {"activity": assistant_board.list_activity(owner, chat_id, since, limit)}


@router.get("/contract")
async def board_contract_get(request: Request, chat_id: str = ""):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return assistant_board.get_contract(owner, chat_id)


@router.get("/settings")
async def board_settings_get(request: Request, chat_id: str = ""):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return {"settings": assistant_board.get_settings(owner, chat_id)}


@router.post("/settings")
async def board_settings_set(request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json()
    chat_id = str(b.get("chat_id") or "")
    allowed = ("auto_dispatch", "webhook_url", "worktree_isolation",
               "review_required", "max_attempts", "max_depth",
               "max_children", "max_tool_rounds", "max_identical_steps",
               "lease_ttl", "heartbeat_window", "size_threshold")
    for k in allowed:
        if k in b:
            assistant_board.set_setting(owner, chat_id, k, b[k])
    _publish(owner, chat_id, action="settings")
    return {"ok": True, "settings": assistant_board.get_settings(owner, chat_id)}


@router.patch("/cards/{card_id}")
async def board_update(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    b = await request.json()
    fields = {k: b.get(k) for k in ("title", "body", "status", "priority", "model",
                                   "depends_on", "parent_id", "order_idx")
              if k in b}
    try:
        card = assistant_board.update_card(owner, card_id, updated_by=user or "user",
                                           **fields)
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "updated")
    return {"ok": True, "card": card}


@router.delete("/cards/{card_id}")
async def board_delete(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    ok = assistant_board.delete_card(owner, card_id, updated_by=user or "user")
    if not ok:
        raise HTTPException(404, detail={"code": "not_found", "message": "card not found"})
    _publish(owner, "", card_id, "deleted")
    return {"ok": True}


@router.post("/cards/{card_id}/claim")
async def board_claim(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        card = assistant_board.claim_card(owner, card_id, str(b.get("agent_id") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "claimed")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/heartbeat")
async def board_heartbeat(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        card = assistant_board.heartbeat(owner, card_id, str(b.get("agent_id") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/release")
async def board_release(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        card = assistant_board.release_card(owner, card_id,
                                            str(b.get("agent_id") or ""),
                                            str(b.get("reason") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "released")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/complete")
async def board_complete(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        card = assistant_board.complete_card(
            owner, card_id, str(b.get("agent_id") or ""),
            summary=str(b.get("summary") or ""), evidence=b.get("evidence"),
            files=b.get("files") or [], review_required=bool(b.get("review_required")))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "completed")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/fail")
async def board_fail(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        card = assistant_board.fail_card(owner, card_id, str(b.get("agent_id") or ""),
                                         str(b.get("error") or ""),
                                         decompose=bool(b.get("decompose", True)))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card.get("chat_id") or "", card_id, "failed")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/retry")
async def board_retry(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    try:
        card = assistant_board.retry_card(owner, card_id, updated_by=user or "user")
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "retried")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/dispatch")
async def board_dispatch(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    card = assistant_board.get_card(owner, card_id)
    if not card:
        raise HTTPException(404, detail={"code": "not_found", "message": "card not found"})
    if card.get("status") in ("done", "cancelled"):
        raise HTTPException(409, detail={"code": "invalid", "message": "card is closed"})
    for dep in (card.get("depends_on") or []):
        dc = assistant_board.get_card(owner, dep)
        if not dc or dc.get("status") != "done":
            raise HTTPException(409, detail={"code": "blocked",
                                             "message": "dependencies are not done"})
    a = _asst()
    try:
        await a._board_spawn_for_request(card, request, model=str(b.get("model") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, detail={"code": "no_capacity", "message": str(e)})
    card = assistant_board.get_card(owner, card_id)
    _publish(owner, card.get("chat_id") or "", card_id, "dispatched")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/land")
async def board_land(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    try:
        card = assistant_board.land_card(owner, card_id, actor=user or "user")
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card["chat_id"], card_id, "landed")
    return {"ok": True, "card": card}


@router.post("/cards/{card_id}/decompose")
async def board_decompose(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    b = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    try:
        out = assistant_board.decompose_card(
            owner, card_id, subtasks=b.get("subtasks"), mode=str(b.get("mode") or "parallel"),
            model=str(b.get("model") or ""), delete_original=bool(b.get("delete_original")),
            actor_id=user or "user")
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, "", card_id, "decomposed")
    return {"ok": True, **out}
