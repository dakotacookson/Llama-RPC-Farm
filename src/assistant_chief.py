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
import assistant_budget
import assistant_decisions
import assistant_notifications
import owner_locks

TICK_SECONDS = float(os.environ.get("FARM_CHIEF_TICK_SECONDS", "60") or 60)
STALE_SECONDS = float(os.environ.get("FARM_CHIEF_STALE_SECONDS", "900") or 900)
NOTIFY_COOLDOWN = float(os.environ.get(
    "FARM_CHIEF_NOTIFY_COOLDOWN", "21600") or 21600)
CONSOLIDATE_SECONDS = float(os.environ.get(
    "FARM_CHIEF_CONSOLIDATE_SECONDS", "3600") or 3600)
REVIEW_SECONDS = float(os.environ.get(
    "FARM_CHIEF_REVIEW_SECONDS", "21600") or 21600)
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
    try:
        budget = assistant_budget.usage(owner)
    except Exception:  # noqa: BLE001
        budget = {}
    try:
        decisions = assistant_decisions.list_open(owner)
    except Exception:  # noqa: BLE001
        decisions = []
    return {"owner": owner, "ts": now, "boards": boards,
            "current_board": (boards[0].get("id") if boards else ""),
            "counts": counts, "attention": attention, "agents": agents,
            "running": len(running), "failed_agents": failed,
            "memory": mem, "core": core, "notifications": note_count,
            "budget": budget, "decisions": decisions}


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
    budget = s.get("budget") or {}
    if budget:
        cap = budget.get("limit")
        lines.append("Tokens today: " + str(budget.get("used", 0))
                     + ("/" + str(cap) if cap else " (no cap)")
                     + f" over {budget.get('calls', 0)} call(s)")
    decisions = s.get("decisions") or []
    if decisions:
        lines.append(f"Decisions waiting: {len(decisions)}")
        for d in decisions[:5]:
            lines.append("- " + str(d.get("question") or "")[:160])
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


@owner_locks.by_owner("chief")
def tick(owner):
    """One cheap oversight pass. Returns newly raised signals."""
    owner = str(owner or "")
    try:
        assistant_board.reclaim_stale(owner)
    except Exception:  # noqa: BLE001
        pass
    s = status(owner)
    state = _load_state(owner)
    now = time.time()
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
    # Keep the swarm moving: retry a blocked card once per cooldown while
    # attempts remain. retry_card requeues it for auto-dispatch.
    retried = state.setdefault("retried", {})
    for item in s["attention"]:
        if item.get("status") != "blocked":
            continue
        cid = str(item.get("card_id") or "")
        if not cid or now - float(retried.get(cid) or 0) < NOTIFY_COOLDOWN:
            continue
        try:
            card = assistant_board.get_card(owner, cid)
            if int(card.get("attempts") or 0) >= int(
                    card.get("max_attempts") or 3):
                continue
            assistant_board.retry_card(owner, cid, updated_by="chief")
            retried[cid] = now
        except Exception:  # noqa: BLE001
            continue
    try:
        assistant_decisions.sweep(owner)
    except Exception:  # noqa: BLE001
        pass
    last = 0.0
    try:
        last = float(state.get("consolidated") or 0)
    except (TypeError, ValueError):
        last = 0.0
    if now - last >= CONSOLIDATE_SECONDS:
        try:
            _memory().consolidate(owner)
            state["consolidated"] = now
        except Exception:  # noqa: BLE001
            pass
    try:
        import assistant_learning
        assistant_learning.auto_scan(owner)
    except Exception:  # noqa: BLE001
        pass
    try:
        from farm_addons import memory_extract
        memory_extract.extract(owner)
    except Exception:  # noqa: BLE001
        pass
    _save_state(owner, state)
    try:
        review(owner)
    except Exception:  # noqa: BLE001
        pass
    return signals


def _owner_token(owner):
    owner = str(owner or "")
    if owner == "console":
        return ""
    import hashlib
    import access
    try:
        for tok in access.access_keys():
            if (hashlib.sha256(("assistant:" + tok).encode())
                    .hexdigest()[:16] == owner):
                return tok
    except Exception:  # noqa: BLE001
        pass
    return None


def _target(owner, model=None):
    """Resolve the review model to a real endpoint (gateway/cloud/provider).

    Returns {model, base, headers} or None. Mirrors the sub-agent resolution
    so a cloud or provider chat model works instead of only the local gateway.
    """
    token = _owner_token(owner)
    if token is None:
        return None
    try:
        from routes import assistant as A
        settings = A._load_settings(owner, token)
        model = str(model or A._effective_chat_model(owner, token, settings)
                    or "").strip()
        if not model:
            return None
        if model.startswith("ollama:"):
            import secrets_vault
            key = secrets_vault.get_ollama_api_key(owner)
            return {"model": model.split("ollama:", 1)[1],
                    "base": A.OLLAMA_CLOUD_BASE,
                    "headers": ({"authorization": "Bearer " + key}
                                if key else {})}
        if model.startswith("prov:"):
            provider = A._provider_for_model(owner, token, model)
            if not provider:
                return None
            return {"model": provider["model"],
                    "base": provider["base_url"],
                    "headers": ({"authorization": "Bearer "
                                 + provider["api_key"]}
                                if provider.get("api_key") else {})}
        return {"model": model, "base": A._gateway_url(""),
                "headers": {"authorization": "Bearer " + token}}
    except Exception:  # noqa: BLE001
        return None


def _review_completion(prompt, model, base, headers,
                       max_tokens=500, temperature=0.2,
                       read_timeout=120.0):
    """One budgeted model call for the cadence review lane (patchable)."""
    import httpx
    from routes import assistant as A
    payload = {"model": model,
               "messages": [{"role": "user", "content": prompt}],
               "temperature": float(temperature)}
    try:
        mt = int(max_tokens)
    except (TypeError, ValueError):
        mt = 0
    if mt > 0:
        payload["max_tokens"] = mt
    try:
        rt = float(read_timeout)
    except (TypeError, ValueError):
        rt = 0.0
    timeout = (httpx.Timeout(None) if rt <= 0 else
               httpx.Timeout(connect=10.0, read=rt, write=30.0, pool=10.0))
    import time as _time
    resp = None
    data = {}
    for _attempt in range(4):
        try:
            resp = httpx.post(A._openai_chat_url(base), json=payload,
                              headers=headers, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503, 504) and _attempt < 3:
                _time.sleep(min(2 ** _attempt, 8))
                continue
            resp.raise_for_status()
            data = resp.json() or {}
            break
        except (httpx.TimeoutException, httpx.TransportError):
            if _attempt < 3:
                _time.sleep(min(2 ** _attempt, 8))
                continue
            raise
    if resp is None:
        raise RuntimeError("review completion failed")
    choice = ((data.get("choices") or [{}])[0] or {})
    msg = choice.get("message") or {}
    content = str(msg.get("content") or "").strip()
    if not content:
        content = str(msg.get("reasoning")
                      or msg.get("reasoning_content") or "").strip()
    return content


@owner_locks.by_owner("chief")
def review(owner, *, force=False):
    """Cadence/event LLM review. Off unless there is something to review."""
    owner = str(owner or "")
    s = status(owner)
    state = _load_state(owner)
    now = time.time()
    try:
        last = float(state.get("reviewed") or 0)
    except (TypeError, ValueError):
        last = 0.0
    if not force and now - last < REVIEW_SECONDS:
        return None
    if not (force or s["attention"] or s["decisions"]):
        return None
    try:
        if not assistant_budget.allows(owner):
            return None
    except Exception:  # noqa: BLE001
        pass
    target = _target(owner)
    if not target or not target.get("base"):
        return None
    prompt = ("You are the Chief of Staff for a local AI farm. Given the "
              "operating picture below, write a short prioritized plan: "
              "what to unblock, what to retry, what to escalate, and what "
              "to leave alone. Use only the facts shown.\n\n" + render(owner))
    try:
        text = _review_completion(prompt, target["model"], target["base"],
                                  target["headers"])
    except Exception as e:  # noqa: BLE001
        state["review_error"] = str(e)[:300]
        _save_state(owner, state)
        return None
    if not text:
        return None
    state["reviewed"] = now
    _save_state(owner, state)
    try:
        assistant_notifications.add(owner, {
            "name": "chief", "status": "review", "outcome": "plan",
            "summary": text[:4000], "job_id": "review-" + str(int(now))})
        _memory().remember(owner, scope="run:chief-review", kind="note",
                           text=text[:8000], origin="agent", session="run",
                           importance=4, source="chief-review")
        assistant_budget.record(
            owner, prompt=(len(prompt) + 3) // 4,
            completion=(len(text) + 3) // 4, model=target["model"],
            kind="chief-review")
    except Exception:  # noqa: BLE001
        pass
    return text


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
    last_learn = 0.0
    while True:
        try:
            await asyncio.to_thread(tick_all)
        except Exception:  # noqa: BLE001
            pass
        if time.time() - last_learn >= 3600:
            try:
                import assistant_learning
                await asyncio.to_thread(assistant_learning.sweep_all)
            except Exception:  # noqa: BLE001
                pass
            try:
                from farm_addons import memory_extract
                await asyncio.to_thread(memory_extract.sweep_all)
            except Exception:  # noqa: BLE001
                pass
            last_learn = time.time()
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
