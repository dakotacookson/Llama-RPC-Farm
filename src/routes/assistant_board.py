"""Kanban board HTTP API for the Harness.

See docs/kanban-board.md. Owner-scoped through the same auth/identity helpers as
the rest of the Assistant API. The board service is pure; this module wires it
to HTTP and publishes SSE change notices.
"""
from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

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


def _resolve_board(owner: str, board_id: str = "", chat_id: str = "") -> str:
    return str(board_id or chat_id or "") or assistant_board.current_board(owner)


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
async def board_get(request: Request, board_id: str = "", chat_id: str = "",
                    activity: int = 50):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    bid = _resolve_board(owner, board_id, chat_id)
    try:
        assistant_board.reclaim_stale(owner)
        return assistant_board.get_board(owner, bid, include_activity=activity)
    except assistant_board.BoardError as e:
        _err(e)


@router.get("/boards")
async def boards_list(request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return {"boards": assistant_board.list_boards(owner),
            "current": assistant_board.current_board(owner)}


@router.post("/boards")
async def boards_create(request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json()
    try:
        board = assistant_board.create_board(owner, str(b.get("name") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, board["id"], action="board_created")
    return {"ok": True, "board": board}


@router.post("/boards/bulk-delete")
async def boards_bulk_delete(request: Request):
    """Delete many boards (and their cards/activity) in one owner-scoped call."""
    _require_enabled()
    owner, _key, _user = _ctx(request)
    body = await request.json()
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, detail={"code": "invalid",
                                         "message": "ids required"})
    deleted, errors = [], []
    for bid in [str(x) for x in ids][:100]:
        try:
            assistant_agents.cancel_all(owner, bid)
        except Exception:  # noqa: BLE001
            pass
        try:
            if assistant_board.delete_board(owner, bid):
                deleted.append(bid)
            else:
                errors.append(bid)
        except Exception:  # noqa: BLE001
            errors.append(bid)
    for bid in deleted:
        _publish(owner, bid, action="board_deleted")
    return {"ok": True, "deleted": deleted, "errors": errors}


@router.patch("/boards/{board_id}")
async def boards_rename(board_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json()
    try:
        board = assistant_board.rename_board(
            owner, board_id, str(b.get("name") or ""))
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, board_id, action="board_renamed")
    return {"ok": True, "board": board}


@router.delete("/boards/{board_id}")
async def boards_delete(board_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    try:
        assistant_agents.cancel_all(owner, board_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        ok = assistant_board.delete_board(owner, board_id)
    except assistant_board.BoardError as e:
        _err(e)
    if not ok:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "board not found"})
    _publish(owner, board_id, action="board_deleted")
    return {"ok": True}


@router.post("/boards/{board_id}/select")
async def boards_select(board_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    try:
        assistant_board.set_current_board(owner, board_id)
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, board_id, action="board_selected")
    return {"ok": True, "current": board_id}


@router.post("/boards/{board_id}/close")
async def boards_close(board_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    try:
        assistant_agents.cancel_all(owner, board_id)
    except Exception:
        pass
    try:
        out = assistant_board.close_board(owner, board_id)
    except assistant_board.BoardError as e:
        _err(e)
    if not out.get("deleted") and not out.get("cleared"):
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "board not found"})
    _publish(owner, board_id, action="board_closed")
    return {"ok": True, **out}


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


@router.get("/meta")
async def board_meta():
    _require_enabled()
    return assistant_board.meta()


@router.get("/activity")
async def board_activity(request: Request, board_id: str = "",
                         chat_id: str = "", since: int = 0, limit: int = 100):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    bid = _resolve_board(owner, board_id, chat_id)
    return {"activity": assistant_board.list_activity(owner, bid, since, limit)}


@router.get("/contract")
async def board_contract_get(request: Request, board_id: str = "",
                             chat_id: str = ""):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    bid = _resolve_board(owner, board_id, chat_id)
    return assistant_board.get_contract(owner, bid)


@router.get("/settings")
async def board_settings_get(request: Request, board_id: str = "",
                             chat_id: str = ""):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    bid = _resolve_board(owner, board_id, chat_id)
    return {"settings": assistant_board.get_settings(owner, bid)}


@router.post("/settings")
async def board_settings_set(request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    b = await request.json()
    board_id = _resolve_board(
        owner, str(b.get("board_id") or ""), str(b.get("chat_id") or ""))
    allowed = ("auto_dispatch", "worktree_isolation",
               "review_required", "max_attempts", "max_depth",
               "max_children", "max_tool_rounds", "max_identical_steps",
               "lease_ttl", "heartbeat_window", "size_threshold")
    for k in allowed:
        if k in b:
            assistant_board.set_setting(owner, board_id, k, b[k])
    _publish(owner, board_id, action="settings")
    return {"ok": True,
            "settings": assistant_board.get_settings(owner, board_id)}


@router.post("/cards/bulk-delete")
async def board_cards_bulk_delete(request: Request):
    """Delete many cards (and their subtasks) in one owner-scoped call."""
    _require_enabled()
    owner, _key, user = _ctx(request)
    body = await request.json()
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, detail={"code": "invalid",
                                         "message": "ids required"})
    deleted, errors = [], []
    for cid in [str(x) for x in ids][:500]:
        try:
            if assistant_board.delete_card(owner, cid,
                                           updated_by=user or "user"):
                deleted.append(cid)
            else:
                errors.append(cid)
        except Exception:  # noqa: BLE001
            errors.append(cid)
    for cid in deleted:
        _publish(owner, "", cid, "deleted")
    return {"ok": True, "deleted": deleted, "errors": errors}


@router.get("/cards/{card_id}")
async def board_card_get(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    card = assistant_board.get_card(owner, card_id)
    if not card:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "card not found"})
    return {"card": card,
            "comments": assistant_board.list_comments(owner, card_id),
            "attachments": assistant_board.list_attachments(owner, card_id)}


@router.get("/cards/{card_id}/comments")
async def board_comments(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return {"comments": assistant_board.list_comments(owner, card_id)}


@router.post("/cards/{card_id}/comments")
async def board_comment_add(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    b = await request.json()
    try:
        c = assistant_board.add_comment(
            owner, card_id, str(b.get("body") or ""),
            author_type="user", author_id=user or "user",
            author_name=user or "user")
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, "", card_id, "comment_added")
    return {"ok": True, "comment": c}


@router.delete("/comments/{comment_id}")
async def board_comment_delete(comment_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    if not assistant_board.delete_comment(owner, comment_id):
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "comment not found"})
    return {"ok": True}


@router.get("/cards/{card_id}/attachments")
async def board_attachments(card_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    return {"attachments": assistant_board.list_attachments(owner, card_id)}


@router.post("/cards/{card_id}/attachments")
async def board_attachment_add(card_id: str, request: Request,
                               file: UploadFile = File(...)):
    _require_enabled()
    owner, _key, user = _ctx(request)
    data = await file.read()
    try:
        a = assistant_board.add_attachment(
            owner, card_id, file.filename or "attachment", data,
            content_type=file.content_type or "", created_by=user or "user")
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, "", card_id, "attachment_added")
    return {"ok": True, "attachment": a}


@router.get("/attachments/{attachment_id}")
async def board_attachment_get(attachment_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    rec, path = assistant_board.attachment_path(owner, attachment_id)
    if not rec or not path:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "attachment not found"})
    safe = str(rec.get("filename") or "attachment").replace('"', "")
    return Response(content=open(path, "rb").read(),
                    media_type=rec.get("content_type") or
                    "application/octet-stream",
                    headers={"Content-Disposition":
                             f'attachment; filename="{safe}"'})


@router.delete("/attachments/{attachment_id}")
async def board_attachment_delete(attachment_id: str, request: Request):
    _require_enabled()
    owner, _key, _user = _ctx(request)
    if not assistant_board.delete_attachment(owner, attachment_id):
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "attachment not found"})
    return {"ok": True}


@router.patch("/cards/{card_id}")
async def board_update(card_id: str, request: Request):
    _require_enabled()
    owner, _key, user = _ctx(request)
    b = await request.json()
    fields = {k: b.get(k) for k in ("title", "body", "status", "priority",
                                   "model", "agent_profile", "workspace_type",
                                   "workspace_path", "depends_on",
                                   "parent_id", "order_idx")
              if k in b}
    try:
        card = assistant_board.update_card(owner, card_id, updated_by=user or "user",
                                           **fields)
    except assistant_board.BoardError as e:
        _err(e)
    _publish(owner, card.get("chat_id") or "", card_id, "updated")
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
    _publish(owner, card.get("chat_id") or "", card_id, "claimed")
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
    _publish(owner, card.get("chat_id") or "", card_id, "released")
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
    _publish(owner, card.get("chat_id") or "", card_id, "completed")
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
    _publish(owner, card.get("chat_id") or "", card_id, "retried")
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
    _publish(owner, card.get("chat_id") or "", card_id, "landed")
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
