"""Automatic board dispatcher.

Ticks inside the farm process. For owners/chats with `auto_dispatch` enabled it
reclaims stale leases and dispatches ready cards through the per-owner
dispatcher registered by the Board API (which carries the caller's auth for a
bounded TTL). No auth is persisted: if no recent authenticated request has
registered a dispatcher, ready cards simply wait.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging

import access
import assistant_board

_LOG = logging.getLogger("assistant.board.scheduler")
_TASK = None
TICK_SECONDS = 5.0
# Scan generous batches; the per-model slot check in `_board_spawn_card` is the
# real concurrency limit. Ready cards that cannot start are simply skipped and
# retried on the next tick (for example while two sub-agent slots are busy).
MAX_READY_SCAN = 64
_AUTO_DISPATCH_OWNERS: set[str] = set()


def _owner_token(owner: str):
    """Recover the access key for a board owner from the access store.

    Board owners are sha256("assistant:" + key)[:16]; access keys are already
    stored in the farm settings, so no extra secret needs to be persisted.
    Returns "" for the keyless console, or None when no live key matches.
    """
    owner = str(owner or "")
    if owner == "console":
        return ""
    try:
        for tok in access.access_keys():
            h = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
            if h == owner:
                return tok
    except Exception:
        pass
    return None


def _synthetic_request(token: str):
    """Build a request-like scope so startup auto-dispatch can reuse the
    normal auth/context path without a browser or user being online."""
    from starlette.requests import Request
    headers = []
    auth = {}
    if token:
        headers.append((b"authorization", ("Bearer " + token).encode()))
        auth["authorization"] = "Bearer " + token
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/assistant/board",
        "raw_path": b"/api/assistant/board", "query_string": b"",
        "root_path": "", "headers": headers,
        "client": ("127.0.0.1", 0), "server": ("127.0.0.1", 8199),
    }
    access.set_request_auth(auth)
    access.restrict_if_foreign(scope)
    return Request(scope)


def _ensure_dispatchers() -> None:
    """Refresh an owner-scoped dispatcher for every auto-dispatch board.

    Runs before every tick. When a key is revoked the owner disappears from the
    access store and its startup dispatcher is cleared.
    """
    from routes import assistant as asst
    seen = set()
    for target in assistant_board.auto_targets():
        owner = str(target.get("owner") or "")
        if not owner or owner in seen:
            continue
        seen.add(owner)
        token = _owner_token(owner)
        if token is None:
            if owner in _AUTO_DISPATCH_OWNERS:
                assistant_board.clear_owner_dispatcher(owner)
                _AUTO_DISPATCH_OWNERS.discard(owner)
            continue
        async def fn(card, model, _owner, _chat, token=token):
            req = _synthetic_request(token)
            return await asst._board_spawn_for_request(card, req, model=model)

        assistant_board.set_owner_dispatcher(
            owner, fn, ttl=max(30.0, TICK_SECONDS * 3))
        _AUTO_DISPATCH_OWNERS.add(owner)


async def tick() -> None:
    _ensure_dispatchers()
    for target in assistant_board.auto_targets():
        owner = target.get("owner") or ""
        chat_id = target.get("chat_id") or ""
        fn = assistant_board.get_owner_dispatcher(owner)
        if fn is None:
            continue
        try:
            assistant_board.reclaim_stale(owner)
        except Exception:
            pass
        try:
            cards = assistant_board.ready_cards(owner, chat_id,
                                                limit=MAX_READY_SCAN)
        except Exception:
            continue
        for card in cards:
            try:
                await fn(card, card.get("assignee_model") or "", owner, chat_id)
            except Exception as e:  # noqa: BLE001
                _LOG.debug("auto-dispatch skipped %s: %s", card.get("id"), e)


async def _loop() -> None:
    try:
        n = assistant_board.resume_in_progress()
        if n:
            _LOG.info("resumed %d board card(s) after restart", n)
    except Exception as e:  # noqa: BLE001
        _LOG.debug("board resume failed: %s", e)
    while True:
        try:
            await tick()
        except Exception as e:  # noqa: BLE001
            _LOG.debug("board scheduler tick failed: %s", e)
        await asyncio.sleep(TICK_SECONDS)


def start() -> bool:
    global _TASK
    if _TASK is not None and not _TASK.done():
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _TASK = loop.create_task(_loop())
    return True


def stop() -> None:
    global _TASK
    if _TASK is not None:
        _TASK.cancel()
        _TASK = None
