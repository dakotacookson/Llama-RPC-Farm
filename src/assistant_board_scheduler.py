"""Automatic board dispatcher.

Ticks inside the farm process. For owners/chats with `auto_dispatch` enabled it
reclaims stale leases and dispatches ready cards through the per-owner
dispatcher registered by the Board API (which carries the caller's auth for a
bounded TTL). No auth is persisted: if no recent authenticated request has
registered a dispatcher, ready cards simply wait.
"""
from __future__ import annotations

import asyncio
import logging

import assistant_board

_LOG = logging.getLogger("assistant.board.scheduler")
_TASK = None
TICK_SECONDS = 5.0
MAX_DISPATCH_PER_TARGET = 4


async def tick() -> None:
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
                                                limit=MAX_DISPATCH_PER_TARGET)
        except Exception:
            continue
        for card in cards:
            try:
                await fn(card, card.get("assignee_model") or "", owner, chat_id)
            except Exception as e:  # noqa: BLE001
                _LOG.debug("auto-dispatch skipped %s: %s", card.get("id"), e)


async def _loop() -> None:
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
