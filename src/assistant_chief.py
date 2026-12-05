"""Chief of Staff: deterministic oversight for the Harness swarm.

No language model runs on the tick path. The chief reads the board, agents,
notifications, and memory, raises escalations into the owner's inbox, records
directives, and consolidates memory on a slow cadence. The board scheduler
still owns capacity-aware dispatch; the chief owns the operating picture and
the single point of contact.
"""
from __future__ import annotations

import asyncio
import json
import os
import time

import assistant_agents
import assistant_board
import assistant_notifications

TICK_SECONDS = float(os.environ.get("FARM_CHIEF_TICK_SECONDS", "60") or 60)
STALE_SECONDS = float(os.environ.get("FARM_CHIEF_STALE_SECONDS", "900") or 900)
NOTIFY_COOLDOWN = float(os.environ.get(
    "FARM_CHIEF_NOTIFY_COOLDOWN", "21600") or 21600)
CONSOLIDATE_SECONDS = float(os.environ.get(
    "FARM_CHIEF_CONSOLIDATE_SECONDS", "3600") or 3600)
ENABLED = str(os.environ.get("FARM_CHIEF_ENABLED", "1")).strip().lower() not in (
    "0", "false", "no", "off")
CORE_LABELS = ("charter", "human", "open_loops", "watchlist", "standing_orders")
ATTENTION = ("blocked", "failed")

_TASK = None


def _memory():
    from farm_addons import memory_brain
    return memory_brain


def _state_path(owner):
    return os.path.join(_memory().state_dir(owner), "chief.json")


def _load_state(owner):
    try:
        with open(_state_path(owner), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(owner, data):
    path = _state_path(owner)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def _notify_once(owner, key, note, state):
    now = time.time()
    notified = state.setdefault("notified", {})
    try:
        last = float(notified.get(key) or 0)
    except (TypeError, ValueError):
        last = 0.0
    if now - last < NOTIFY_COOLDOWN:
        return False
    try:
        assistant_notifications.add(owner, note)
    except Exception:  # noqa: BLE001
        return False
    notified[key] = now
    if len(notified) > 500:
        for k in sorted(notified, key=notified.get)[:len(notified) - 500]:
            notified.pop(k, None)
    return True


def _cards(owner):
    """Every board's cards for this owner (the chief watches all projects)."""
    cards = []
    try:
        boards = assistant_board.list_boards(owner)
    except Exception:  # noqa: BLE001
        boards = []
    ids = [str(b.get("id")) for b in boards if b.get("id")]
    if not ids:
        try:
            ids = [assistant_board.current_board(owner)]
        except Exception:  # noqa: BLE001
            ids = []
    for bid in ids:
        try:
            got = assistant_board.get_board(owner, bid, include_activity=0)
            cards.extend(got.get("cards") or [])
        except Exception:  # noqa: BLE001
            continue
    return boards, cards


def status(owner):
    """A deterministic operating picture. No model call."""
    owner = str(owner or "")
    now = time.time()
    boards, cards = _cards(owner)
    counts, attention = {}, []
    for card in cards:
        st = str(card.get("status") or "")
        counts[st] = counts.get(st, 0) + 1
        if st in ATTENTION:
            attention.append({"card_id": card.get("id"),
                              "title": card.get("title"),
                              "status": st,
                              "error": card.get("error") or ""})
        elif st == "in_progress":
            hb = float(card.get("heartbeat_at") or 0)
            if hb and now - hb > STALE_SECONDS:
                attention.append({"card_id": card.get("id"),
                                  "title": card.get("title"),
                                  "status": "stalled",
                                  "error": "no heartbeat"})
    agents = []
    try:
        for a in assistant_agents.list_for(owner):
            agents.append({"id": a.get("id"), "name": a.get("name"),
                           "status": a.get("status"),
                           "model": a.get("model")})
    except Exception:  # noqa: BLE001
        pass
    running = [a for a in agents
               if a.get("status") in ("running", "queued", "starting")]
    failed = [a for a in agents if a.get("status") in ("error", "failed")]
    mb = _memory()
    try:
        mem = mb.stats(owner)
    except Exception:  # noqa: BLE001
        mem = {}
    core = {}
    for label in CORE_LABELS:
        try:
            core[label] = mb.core_get(owner, label)
        except Exception:  # noqa: BLE001
            core[label] = ""
    try:
        note_count = assistant_notifications.count(owner)
    except Exception:  # noqa: BLE001
        note_count = 0
    return {"owner": owner, "ts": now, "boards": boards,
            "current_board": (boards[0].get("id") if boards else ""),
            "counts": counts, "attention": attention, "agents": agents,
            "running": len(running), "failed_agents": failed,
            "memory": mem, "core": core, "notifications": note_count}


def render(owner):
    s = status(owner)
    labels = ", ".join(f"{k}={v}" for k, v in sorted(s["counts"].items()) if v)
    lines = [
        "Chief of Staff — operating picture",
        f"Boards: {len(s['boards'])} | cards: {labels or 'none'}",
        f"Agents: {s['running']} active, {len(s['failed_agents'])} failed"
        f" | notifications: {s['notifications']}",
    ]
    mem = s.get("memory") or {}
    if mem:
        lines.append(f"Memory: {mem.get('active', 0)} active, "
                     f"{mem.get('episodes', 0)} episodes, "
                     f"{mem.get('superseded', 0)} superseded")
    if s["attention"]:
        lines.append("Attention:")
        for a in s["attention"][:12]:
            lines.append(f"- [{a['status']}] {a['title']} "
                         f"({str(a['card_id'])[:8]}) "
                         + (a.get("error") or "")[:160])
    else:
        lines.append("Attention: nothing blocked, failed, or stalled.")
    for label in ("charter", "standing_orders", "open_loops", "watchlist"):
        val = (s["core"].get(label) or "").strip()
        if val:
            lines.append(label.replace("_", " ").title() + ":")
            lines.append(val[:1200])
    return "\n".join(lines)[:12000]


def directive(owner, text, *, title=""):
    """Record a principal directive as a private decision + standing order."""
    owner = str(owner or "")
    body = str(text or "").strip()
    if not body:
        return "[error] empty directive"
    mb = _memory()
    res = mb.remember(
        owner, scope="private:" + owner, kind="decision",
        text=((str(title).strip() + ": ") if str(title).strip() else "") + body,
        origin="owner", session="interactive", importance=9,
        source="chief-directive")
    entry = "- " + " ".join(body.split())[:300]
    try:
        cur = mb.core_get(owner, "standing_orders")
        limit = mb.CORE_DEFAULT_LIMITS.get("standing_orders", 3000)
        lines = (cur.splitlines() if cur else []) + [entry]
        new = "\n".join(lines)
        if len(new) > limit:
            new = "\n".join(lines[-max(1, limit // 300):])[-limit:]
        mb.core_set(owner, "standing_orders", new, limit=limit)
    except Exception:  # noqa: BLE001
        pass
    if not res.get("stored"):
        return ("[error] directive not stored: "
                + str(res.get("reason") or "ineligible"))
    return (f"Directive recorded ({res.get('id', '')}) as standing guidance "
            "for the swarm.")


def tick(owner):
    """One cheap oversight pass. Returns newly raised signals."""
    owner = str(owner or "")
    try:
        assistant_board.reclaim_stale(owner)
    except Exception:  # noqa: BLE001
        pass
    s = status(owner)
    state = _load_state(owner)
    signals = []
    for item in s["attention"]:
        key = ("card:" + str(item.get("card_id")) + ":"
               + str(item.get("status")))
        note = {"name": "chief", "status": "attention",
                "outcome": str(item.get("status") or ""),
                "summary": ("Chief: " + str(item.get("status")) + " — "
                            + str(item.get("title") or "") + "\n"
                            + str(item.get("error") or "")),
                "job_id": str(item.get("card_id") or "")}
        if _notify_once(owner, key, note, state):
            signals.append(item)
    last = 0.0
    try:
        last = float(state.get("consolidated") or 0)
    except (TypeError, ValueError):
        last = 0.0
    if time.time() - last >= CONSOLIDATE_SECONDS:
        try:
            _memory().consolidate(owner)
            state["consolidated"] = time.time()
        except Exception:  # noqa: BLE001
            pass
    _save_state(owner, state)
    return signals


def owners():
    out = set()
    try:
        out.update(str(t.get("owner")) for t in assistant_board.auto_targets()
                   if t.get("owner"))
    except Exception:  # noqa: BLE001
        pass
    for raw in (os.environ.get("FARM_CHIEF_OWNERS") or "").split(","):
        if raw.strip():
            out.add(raw.strip())
    return sorted(out)


def tick_all():
    out = {}
    for owner in owners():
        try:
            out[owner] = tick(owner)
        except Exception:  # noqa: BLE001
            out[owner] = []
    return out


async def _loop():
    while True:
        try:
            await asyncio.to_thread(tick_all)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(max(5.0, TICK_SECONDS))


def start():
    global _TASK
    if not ENABLED:
        return False
    if _TASK is not None and not _TASK.done():
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _TASK = loop.create_task(_loop())
    return True


def stop():
    global _TASK
    if _TASK is not None:
        _TASK.cancel()
        _TASK = None
