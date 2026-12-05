"""Sub-agent registry + concurrency for the Assistant.

Orchestrator-worker pattern (Microsoft/Anthropic guidance): the main chat is
the only agent that talks to the user; sub-agents run in the background with
their own context and tool loop and return a concise report that the parent
folds into its answer. Sub-agents never ask the user questions and never spawn
more agents.

Capacity is grounded in the model's real inference slots:
  * load-balanced: replicas x lb_max_inflight (also --parallel)
  * otherwise:    flags.parallel
One slot is always reserved for the interactive chat, so the sub-agent ceiling
is `capacity - 1` (e.g. LB to 2 machines x 5 slots = 10 -> 9 sub-agents).

This module owns state, the per-model slot gate, live event fan-out and the
optional persistence hook. Execution lives in routes/assistant.py so it can
reuse the assistant tool dispatch without a circular import.
"""
from __future__ import annotations

import asyncio
import time
import uuid

AGENTS: dict = {}
_TASKS: dict = {}
_SLOTS: dict = {}
_SUBS: dict = {}
_PERSIST = None
_CAP_CACHE = {"ts": 0.0, "models": {}}
TERMINAL = ("done", "error", "cancelled")

MAX_AGENTS_PER_OWNER = 40
MAX_TASKS_PER_SPAWN = 16


# ---------------- capacity ----------------

def _models() -> dict:
    now = time.time()
    if now - _CAP_CACHE["ts"] < 3.0 and _CAP_CACHE["models"]:
        return _CAP_CACHE["models"]
    out = {}
    try:
        import config_loader as cfg
        for m in cfg.list_models():
            mid = (m.get("model_id") or "").strip()
            if not mid:
                continue
            out[mid] = m
            for var in (m.get("variants") or []):
                label = str(var.get("label") or "").strip()
                if not label:
                    continue
                merged = _merge_variant(m, var)
                merged["model_id"] = f"{mid}--{label}"
                out[merged["model_id"]] = merged
    except Exception:
        out = {}
    _CAP_CACHE.update(ts=now, models=out)
    return out


def _merge_variant(model, var):
    """Base + explicit variant overrides; LB is opt-in per variant."""
    merged = dict(model)
    merged.pop("variants", None)
    for k in ("servers", "group", "device_order", "device_order_policy",
              "tensor_split_mode", "tensor_split", "fit_margin", "fit_ram_allow",
              "expose", "pinned", "ttl", "launch_mode", "launch_mode_local_port",
              "lb_strategy", "lb_keep_warm", "lb_max_inflight",
              "weight", "max_inflight"):
        if k in var and var[k] is not None:
            merged[k] = var[k]
    merged["load_balance"] = bool(var.get("load_balance"))
    if isinstance(var.get("flags"), dict) and var["flags"]:
        f = dict(merged.get("flags") or {})
        f.update(var["flags"])
        merged["flags"] = f
    return merged


def model_config(model_id: str) -> dict:
    """Effective config for a base or `mid--variant` id (empty if unknown)."""
    return _models().get(str(model_id or "")) or {}


def invalidate_capacity() -> None:
    _CAP_CACHE["ts"] = 0.0
    _CAP_CACHE["models"] = {}


OLLAMA_CLOUD_CONTEXT = 32768


def is_cloud_model(model_id: str) -> bool:
    return str(model_id or "").startswith("ollama:")


def cloud_contexts() -> dict:
    try:
        import settings_store
        from settings_store import _load_settings_yaml_preserving
        d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE) or {}
        vals = d.get("ollama_model_contexts") or {}
        return {str(k): int(v) for k, v in vals.items()
                if str(k).strip() and int(v) > 0}
    except Exception:
        return {}


def cloud_context(model_id: str) -> int:
    name = str(model_id or "").split("ollama:", 1)[-1]
    return int(cloud_contexts().get(name) or OLLAMA_CLOUD_CONTEXT)


def cloud_concurrency() -> int:
    """Admin-set Ollama Cloud concurrent request limit (plan-based).

    Ollama does not expose the plan's concurrency through the API; Pay as you
    go/Pro is 3 and Max/Team is 10, so this is a stored setting.
    """
    try:
        import settings_store
        from settings_store import _load_settings_yaml_preserving
        d = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE) or {}
        n = int(d.get("ollama_concurrency") or 3)
        return max(1, min(64, n))
    except Exception:
        return 3


def capacity_for_model(model_id: str) -> int:
    """Total inference slots exposed by this model (replicas x parallel)."""
    if is_cloud_model(model_id):
        return cloud_concurrency()
    m = _models().get(str(model_id or ""))
    if not m:
        return 0
    flags = m.get("flags") or {}
    try:
        par = max(1, int(flags.get("parallel") or 1))
    except (TypeError, ValueError):
        par = 1
    if m.get("load_balance"):
        try:
            import load_balance
            groups = load_balance.groups_for_model(m)
            try:
                cap = max(1, int(m.get("lb_max_inflight") or par or 1))
            except (TypeError, ValueError):
                cap = max(1, par)
            return max(1, len(groups)) * cap
        except Exception:
            return par
    return par


def subagent_capacity(model_id: str) -> int:
    """Concurrent sub-agent ceiling: total slots minus one for the chat."""
    return max(0, capacity_for_model(model_id) - 1)


def _ctx_total(model_id: str) -> int:
    if is_cloud_model(model_id):
        return cloud_context(model_id) * cloud_concurrency()
    m = _models().get(str(model_id or ""))
    if not m:
        return 0
    flags = m.get("flags") or {}
    for key in ("ctx-size", "c", "context-size", "n_ctx"):
        if flags.get(key) is None:
            continue
        try:
            n = int(flags[key])
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return 0


def _parallel(model_id: str) -> int:
    if is_cloud_model(model_id):
        return cloud_concurrency()
    m = _models().get(str(model_id or ""))
    if not m:
        return 1
    flags = m.get("flags") or {}
    try:
        if m.get("load_balance"):
            return max(1, int(m.get("lb_max_inflight")
                              or flags.get("parallel") or 1))
        return max(1, int(flags.get("parallel") or 1))
    except (TypeError, ValueError):
        return 1


def _replicas(model_id: str) -> int:
    if is_cloud_model(model_id):
        return 1
    m = _models().get(str(model_id or ""))
    if not m or not m.get("load_balance"):
        return 1
    try:
        import load_balance
        gmodel = dict(m)
        gmodel["model_id"] = model_id
        return max(1, len(load_balance.groups_for_model(gmodel)))
    except Exception:
        return 1


def context_per_slot(model_id: str) -> int:
    """Tokens of context each concurrent request gets (ctx-size / parallel).

    llama.cpp splits `--ctx-size` across `--parallel` slots. Load balancing
    adds independent replicas (each with its own full ctx-size), so it does NOT
    shrink per-slot context; raising parallel does.
    """
    if is_cloud_model(model_id):
        return cloud_context(model_id)
    ctx = _ctx_total(model_id)
    if ctx <= 0:
        return 0
    return max(1, ctx // _parallel(model_id))


class _Slots:
    def __init__(self):
        self.capacity = 0
        self.in_use = 0
        self._cond = asyncio.Condition()

    async def acquire(self, capacity: int) -> None:
        async with self._cond:
            self.capacity = max(0, int(capacity))
            await self._cond.wait_for(lambda: self.in_use < self.capacity)
            self.in_use += 1

    async def release(self) -> None:
        async with self._cond:
            self.in_use = max(0, self.in_use - 1)
            self._cond.notify()


def _slots(model_id: str) -> _Slots:
    s = _SLOTS.get(model_id)
    if s is None:
        s = _Slots()
        _SLOTS[model_id] = s
    return s


def capacity_snapshot(model_id: str) -> dict:
    s = _SLOTS.get(model_id)
    total = capacity_for_model(model_id)
    return {"model": model_id, "total": total,
            "subagents": max(0, total - 1),
            "running": s.in_use if s else 0,
            "context_total": _ctx_total(model_id),
            "context_per_slot": context_per_slot(model_id),
            "parallel": _parallel(model_id),
            "replicas": _replicas(model_id)}


# ---------------- events ----------------

def subscribe(owner: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    _SUBS.setdefault(owner, set()).add(q)
    return q


def unsubscribe(owner: str, q: asyncio.Queue) -> None:
    subs = _SUBS.get(owner)
    if not subs:
        return
    subs.discard(q)
    if not subs:
        _SUBS.pop(owner, None)


def publish(owner: str, payload: dict) -> None:
    for q in list(_SUBS.get(owner) or ()):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass


# ---------------- persistence ----------------

def set_persister(fn) -> None:
    global _PERSIST
    _PERSIST = fn


def _persist(agent: dict) -> None:
    if _PERSIST is None:
        return
    try:
        _PERSIST(agent.get("owner") or "", agent.get("store_key") or "",
                 _public(agent, detail=True))
    except Exception:
        pass


# ---------------- registry ----------------

def _agent_tokens(a: dict) -> int:
    chars = len(a.get("live") or "")
    for m in (a.get("messages") or []):
        chars += len(str(m.get("content") or ""))
        chars += len(str(m.get("reasoning") or ""))
    return (chars + 3) // 4


def _public(a: dict, detail: bool = False) -> dict:
    keys = ("id", "name", "model", "status", "task", "created", "updated",
            "started", "ended", "parent_chat", "run_id")
    out = {k: a.get(k) for k in keys if k in a}
    out["context_budget"] = context_per_slot(a.get("model") or "")
    out["context_used"] = _agent_tokens(a)
    todos = a.get("todos") or []
    out["todo_total"] = len(todos)
    out["todo_done"] = sum(1 for t in todos
                           if isinstance(t, dict) and t.get("status") == "completed")
    if detail:
        out["result"] = a.get("result") or ""
        out["board_card_id"] = a.get("board_card_id") or ""
        out["backend"] = a.get("backend") or ""
        out["error"] = a.get("error") or ""
        out["messages"] = a.get("messages") or []
        out["steps"] = a.get("steps") or []
        out["live"] = a.get("live") or ""
        out["todos"] = a.get("todos") or []
    else:
        # keep list payloads small
        out["result"] = (a.get("result") or "")[:300]
        out["error"] = (a.get("error") or "")[:300]
    return out


def detail(agent: dict) -> dict:
    """Serializable detail view (no asyncio primitives)."""
    return _public(agent, detail=True)


def _touch(a: dict) -> None:
    a["updated"] = time.time()


def _notify(a: dict) -> None:
    publish(a.get("owner") or "", {"type": "agent",
                                   "agent": _public(a)})


def _notify_throttled(a: dict, interval: float = 0.4) -> None:
    """Live card summary at most every `interval` seconds (token streams are
    fast; clients need the updated context bar without a DOM rebuild storm)."""
    now = time.time()
    if now - float(a.get("_last_notify") or 0.0) < interval:
        return
    a["_last_notify"] = now
    _notify(a)


def create(owner: str, store_key: str, name: str, model: str, task: str,
           parent_chat: str = "") -> dict:
    now = time.time()
    aid = uuid.uuid4().hex[:16]
    a = {
        "id": aid, "owner": owner, "store_key": store_key,
        "name": (name or task or "agent").strip()[:80],
        "model": model, "task": task, "status": "queued",
        "created": now, "updated": now, "started": None, "ended": None,
        "messages": [], "steps": [], "live": "",
        "result": "", "error": "", "parent_chat": parent_chat or "",
        "cancel": asyncio.Event(), "done_event": asyncio.Event(),
    }
    AGENTS[aid] = a
    _touch(a)
    _notify(a)
    return a


def get(agent_id: str) -> dict | None:
    return AGENTS.get(str(agent_id or ""))


def list_for(owner: str) -> list:
    return [_public(a) for a in sorted(
        (x for x in AGENTS.values() if x.get("owner") == owner),
        key=lambda x: x.get("created") or 0, reverse=True)]


def active_ids(owner: str) -> list:
    return [a["id"] for a in AGENTS.values()
            if a.get("owner") == owner and a.get("status") not in TERMINAL]


def active_count_for_model(owner: str, model_id: str) -> int:
    """Live sub-agents for this owner currently using a model (any status)."""
    return sum(1 for a in AGENTS.values()
               if a.get("owner") == owner
               and a.get("model") == model_id
               and a.get("status") not in TERMINAL)


def set_status(agent_id: str, status: str, **fields) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    a["status"] = status
    for k, v in fields.items():
        a[k] = v
    _touch(a)
    _notify(a)


def add_message(agent_id: str, role: str, content: str,
                reasoning: str = "", tool_calls=None) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    msg = {"role": role, "content": content or ""}
    if reasoning:
        msg["reasoning"] = reasoning
    if tool_calls:
        msg["tool_calls"] = tool_calls
    a.setdefault("messages", []).append(msg)
    a["live"] = ""
    _touch(a)
    _notify(a)


def append_live(agent_id: str, delta: str, reasoning: bool = False) -> None:
    a = AGENTS.get(agent_id)
    if not a or not delta:
        return
    a["live"] = (a.get("live") or "") + str(delta)
    a["live_reasoning"] = bool(reasoning)
    _touch(a)
    publish(a.get("owner") or "", {"type": "agent_delta", "id": agent_id,
                                   "chat_id": a.get("parent_chat") or "",
                                   "delta": str(delta),
                                   "reasoning": bool(reasoning)})
    _notify_throttled(a)


def reset_live(agent_id: str) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    a["live"] = ""
    _touch(a)
    _notify(a)


def add_step(agent_id: str, kind: str, name: str = "", text: str = "") -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    step = {"kind": kind, "name": name, "text": (text or "")[:4000],
            "ts": time.time()}
    a.setdefault("steps", []).append(step)
    a["steps"] = a["steps"][-120:]
    _touch(a)
    publish(a.get("owner") or "", {"type": "agent_step", "id": agent_id,
                                   "chat_id": a.get("parent_chat") or "",
                                   "step": step})
    _notify_throttled(a, 0.0)  # steps are infrequent: push a card summary now


def set_todos(agent_id: str, todos: list) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    a["todos"] = todos or []
    _touch(a)
    _notify(a)


def set_result(agent_id: str, result: str) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    a["result"] = (result or "")[:200000]
    a["live"] = ""
    _touch(a)
    _notify(a)


def spawn(agent: dict, runner) -> asyncio.Task:
    """Schedule a sub-agent; the slot gate enforces the concurrency ceiling."""
    aid = agent["id"]
    task = asyncio.create_task(_run(agent, runner))
    _TASKS[aid] = task
    return task


async def _run(agent: dict, runner) -> None:
    aid = agent["id"]
    model = agent.get("model") or ""
    cap = subagent_capacity(model)
    if cap <= 0:
        set_status(aid, "error",
                   error=("model has no spare inference slots "
                          "(capacity minus the one reserved for chat)"))
        _finish(agent)
        return
    slots = _slots(model)
    acquired = False
    try:
        await slots.acquire(cap)
        acquired = True
        if agent["cancel"].is_set():
            set_status(aid, "cancelled")
        else:
            set_status(aid, "running", started=time.time())
            await runner(agent)
            if agent["cancel"].is_set():
                set_status(aid, "cancelled")
            elif agent.get("status") not in ("error", "cancelled"):
                set_status(aid, "done")
    except asyncio.CancelledError:
        set_status(aid, "cancelled")
    except Exception as e:  # noqa: BLE001
        set_status(aid, "error", error=str(e)[:1000])
    finally:
        if acquired:
            await slots.release()
        _finish(agent)


def _finish(agent: dict) -> None:
    if agent.get("_purged"):
        _TASKS.pop(agent.get("id") or "", None)
        ev = agent.get("done_event")
        if ev is not None:
            try:
                ev.set()
            except Exception:
                pass
        return
    agent["ended"] = time.time()
    _touch(agent)
    _notify(agent)
    _persist(agent)
    _TASKS.pop(agent.get("id") or "", None)
    ev = agent.get("done_event")
    if ev is not None:
        try:
            ev.set()
        except Exception:
            pass


def cancel(agent_id: str) -> bool:
    a = AGENTS.get(agent_id)
    if not a or a.get("status") in TERMINAL:
        return False
    try:
        a["cancel"].set()
    except Exception:
        pass
    set_status(agent_id, "cancelling")
    task = _TASKS.get(agent_id)
    if task is not None:
        task.cancel()
    return True


def cancel_all(owner: str, parent_chat: str | None = None) -> int:
    """Cancel every active agent for an owner (optionally one chat)."""
    n = 0
    for a in list(AGENTS.values()):
        if a.get("owner") != owner:
            continue
        if parent_chat is not None and \
                (a.get("parent_chat") or "") != (parent_chat or ""):
            continue
        if cancel(a.get("id")):
            n += 1
    return n


async def wait(agent_ids: list, timeout: float = 300.0) -> list:
    evs = []
    for aid in agent_ids:
        a = AGENTS.get(aid)
        if not a or a.get("status") in TERMINAL:
            continue
        ev = a.get("done_event")
        if ev is not None:
            evs.append(ev)
    if evs:
        try:
            await asyncio.wait_for(asyncio.gather(*(e.wait() for e in evs)),
                                   timeout=timeout)
        except asyncio.TimeoutError:
            pass
    return [_public(AGENTS[i], detail=True) for i in agent_ids if i in AGENTS]


def remove(owner: str, agent_id: str) -> bool:
    """Remove one agent from memory. Persistence is handled by the route."""
    a = AGENTS.get(str(agent_id or ""))
    if not a or a.get("owner") != owner:
        return False
    AGENTS.pop(a["id"], None)
    a["_purged"] = True
    try:
        a["cancel"].set()
    except Exception:
        pass
    t = _TASKS.pop(a["id"], None)
    if t is not None:
        t.cancel()
    publish(owner, {"type": "agents", "agents": list_for(owner)})
    return True


def purge_chat(owner: str, chat_id: str) -> list:
    """Cancel + remove agents tied to one chat (delete/clear chat)."""
    chat_id = chat_id or ""
    removed = []
    for aid in [a["id"] for a in AGENTS.values()
                if a.get("owner") == owner
                and (a.get("parent_chat") or "") == chat_id]:
        a = AGENTS.pop(aid, None)
        if not a:
            continue
        a["_purged"] = True
        try:
            a["cancel"].set()
        except Exception:
            pass
        t = _TASKS.pop(aid, None)
        if t is not None:
            t.cancel()
        removed.append(aid)
    if removed:
        publish(owner, {"type": "agents", "agents": list_for(owner)})
    return removed


def purge_owner(owner: str) -> None:
    for aid in [a["id"] for a in AGENTS.values() if a.get("owner") == owner]:
        a = AGENTS.pop(aid, None)
        if a:
            t = _TASKS.pop(aid, None)
            if t:
                t.cancel()
