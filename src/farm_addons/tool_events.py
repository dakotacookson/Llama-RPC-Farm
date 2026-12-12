"""Live tool events for ACP harnesses that do not emit ACP tool_call updates."""
import asyncio

_QUEUES = {}


def subscribe(owner, chat_id, q):
    key = (str(owner or ""), str(chat_id or ""))
    if key[0] and key[1]:
        _QUEUES[key] = q


def unsubscribe(owner, chat_id, q=None):
    key = (str(owner or ""), str(chat_id or ""))
    if q is None or _QUEUES.get(key) is q:
        _QUEUES.pop(key, None)


def publish(owner, chat_id, event):
    q = _QUEUES.get((str(owner or ""), str(chat_id or "")))
    if q is None:
        return
    try:
        q.put_nowait(("tool_event", event))
    except Exception:
        pass
