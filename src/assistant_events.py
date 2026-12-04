"""Owner-scoped event fanout for live Assistant/client sync.

A single SSE stream per owner carries typed events: settings, chats, artifacts,
and theme changes. Multiple web tabs/companions for the same access key see
updates immediately without polling.
"""
import asyncio
import hashlib

import access

_SUBS: dict = {}


def owner_for_request(request) -> str:
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "").strip()
    if tok:
        return hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    return "console"


def client_id(request) -> str:
    try:
        return (request.headers.get("x-assistant-client") or "").strip()
    except Exception:
        return ""


def subscribe(owner: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    _SUBS.setdefault(owner, set()).add(q)
    return q


def unsubscribe(owner: str, q: asyncio.Queue) -> None:
    subs = _SUBS.get(owner)
    if not subs:
        return
    subs.discard(q)
    if not subs:
        _SUBS.pop(owner, None)


def publish(owner: str, event: dict) -> None:
    for q in list(_SUBS.get(owner) or []):
        try:
            q.put_nowait(event)
        except Exception:
            pass


def publish_all(event: dict) -> None:
    """Fan out a non-owner-scoped change (model catalog) to every client."""
    for owner in list(_SUBS):
        publish(owner, event)
