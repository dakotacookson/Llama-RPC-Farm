"""External board notifications (webhook/ntfy/Slack-compatible)."""
from __future__ import annotations


async def emit(owner: str, event: dict, chat_id: str = "") -> bool:
    try:
        import assistant_board
        settings = assistant_board.get_settings(owner, chat_id)
    except Exception:
        return False
    url = str((settings or {}).get("webhook_url") or "").strip()
    if not url:
        return False
    payload = {"owner": owner, "chat_id": chat_id}
    payload.update(event or {})
    try:
        import httpx
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(
                url, json=payload,
                headers={"X-Farm-Event": str((event or {}).get("type") or "")})
            return r.status_code < 400
    except Exception:
        return False
