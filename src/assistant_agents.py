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
HARNESS_SUBAGENT_CONCURRENCY = 4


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
    if str(model_id or "").startswith("prov:"):
        # External providers are not capacity-managed by the farm; allow one
        # agent per provider model so assigning one to a role always works.
        return 1
    if str(model_id or "").startswith("harness:"):
        return 1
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
    if str(model_id or "").startswith("prov:"):
        return 1
    if str(model_id or "").startswith("harness:"):
        return 1
    return max(0, capacity_for_model(model_id) - 1)


def _ctx_total(model_id: str) -> int:
    if str(model_id or "").startswith("prov:"):
        return 128000
    if str(model_id or "").startswith("harness:"):
        return 200000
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


# ---------------- inter-agent message bus ----------------
# Live coordination between agents in the same run (siblings, board cards, and
# the orchestrator). Messages are scoped to an owner + run scope and delivered
# at each agent's tool-round boundary so a busy agent is never preempted
# mid-stream. This is in-process state; the persisted board/agent transcripts
# remain the durable record.
_BUS: dict = {}          # owner -> list[message dict]
_BUS_SEQ: dict = {}      # owner -> last allocated seq
MAX_BUS_MESSAGES = 500
MAX_MESSAGE_CHARS = 8000
MAX_BROADCAST_SEEN = 4000
# Persisted per-agent transcript cap. The live loop keeps its own `convo`
# list; this only bounds the record used by the UI and reports so a long
# agent cannot grow process memory without bound.
MAX_AGENT_MESSAGES = 400
MAX_AGENT_CONTENT_CHARS = 60000

_BUS_PUBLIC_KEYS = ("seq", "scope", "from", "from_name", "to", "text", "ts")


def scope_of(agent: dict | None) -> str:
    """Coordination scope: the shared run id, else the parent chat / board."""
    a = agent or {}
    return str(a.get("run_id") or a.get("parent_chat")
               or a.get("board_card_id") or "")


def _trim_bus(owner: str) -> list:
    bus = _BUS.setdefault(owner, [])
    if len(bus) > MAX_BUS_MESSAGES:
        del bus[:len(bus) - MAX_BUS_MESSAGES]
    return bus


def send_message(owner: str, scope: str, from_id: str, to_id: str,
                 text: str, *, from_name: str = "") -> dict:
    """Append one message to the owner's run bus and fan it out to the UI.

    ``to_id`` is an agent id or ``"*"`` for every agent in the scope. Raises
    ValueError on an empty body, an unknown/foreign recipient, or a
    cross-run target.
    """
    owner = str(owner or "")
    if not owner:
        raise ValueError("owner required")
    text = str(text or "").strip()
    if not text:
        raise ValueError("message text required")
    text = text[:MAX_MESSAGE_CHARS]
    scope = str(scope or "")
    from_id = str(from_id or "")
    to_id = str(to_id or "*").strip() or "*"
    if to_id not in ("*", "orchestrator"):
        target = AGENTS.get(to_id)
        if target is None:
            raise ValueError(f"unknown agent {to_id}")
        if target.get("owner") != owner:
            raise ValueError("recipient is not in your run")
        if scope and scope_of(target) != scope:
            raise ValueError("recipient is in a different run")
    seq = int(_BUS_SEQ.get(owner, 0)) + 1
    _BUS_SEQ[owner] = seq
    msg = {"seq": seq, "scope": scope, "from": from_id,
           "from_name": str(from_name or from_id)[:80], "to": to_id,
           "text": text, "ts": time.time()}
    _trim_bus(owner).append(msg)
    try:
        publish(owner, {"type": "agent_message",
                        "message": {k: msg[k] for k in _BUS_PUBLIC_KEYS}})
    except Exception:
        pass
    # Durable thread: persist the message as an episodic record so a run
    # remains auditable after the in-process bus is gone. Best-effort only.
    try:
        from farm_addons import memory_brain
        memory_brain.remember(
            owner, scope="run:" + scope, kind="note",
            text=((str(from_name or from_id) + " -> " + str(to_id) + ": "
                   + text))[:8000],
            origin="agent", session="run", importance=2,
            source="agent-bus", run_id=scope)
    except Exception:  # noqa: BLE001 - memory is optional
        pass
    return msg


def drain_messages(agent: dict) -> list:
    """Return new bus messages for this agent (marks them delivered).

    Delivers messages addressed to the agent id or broadcast to ``"*"`` in its
    scope, excluding its own sends. Advances the agent's cursor to the highest
    delivered seq so later rounds do not replay them.
    """
    if not agent:
        return []
    owner = str(agent.get("owner") or "")
    aid = str(agent.get("id") or "")
    scope = scope_of(agent)
    if not owner or not aid:
        return []
    seen = int(agent.get("bus_seen") or 0)
    out = []
    for m in _BUS.get(owner) or ():
        if int(m.get("seq") or 0) <= seen:
            continue
        if scope and m.get("scope") != scope:
            continue
        if m.get("from") == aid:
            continue
        if m.get("to") not in ("*", aid):
            continue
        out.append({k: m[k] for k in _BUS_PUBLIC_KEYS})
    if out:
        agent["bus_seen"] = max(int(m["seq"]) for m in out)
    return out


def format_messages(msgs: list) -> str:
    lines = ["Messages from other agents in this run:"]
    for m in msgs:
        who = m.get("from_name") or m.get("from") or "agent"
        kind = "broadcast" if m.get("to") == "*" else "to you"
        lines.append(f"- from {who} ({kind}): {m.get('text') or ''}")
    return "\n".join(lines)[:12000]


_ORCH_SEEN: dict = {}  # (owner, scope) -> delivered seq


def drain_orchestrator(owner: str, scope: str) -> list:
    """Messages for the parent/orchestrator from agents in this run."""
    owner = str(owner or "")
    scope = str(scope or "")
    if not owner:
        return []
    key = (owner, scope)
    seen = int(_ORCH_SEEN.get(key, 0))
    out = []
    for m in _BUS.get(owner) or ():
        if int(m.get("seq") or 0) <= seen:
            continue
        if scope and m.get("scope") != scope:
            continue
        if m.get("to") not in ("*", "orchestrator"):
            continue
        out.append({k: m[k] for k in _BUS_PUBLIC_KEYS})
    if out:
        _ORCH_SEEN[key] = max(int(m["seq"]) for m in out)
    return out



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
            "started", "ended", "parent_chat", "run_id", "board_card_id",
            "agent_profile", "automation_id", "_report_posted")
    out = {k: a.get(k) for k in keys if k in a}
    if a.get("_report_posted"):
        out["report_posted"] = True
    out["context_budget"] = context_per_slot(a.get("model") or "")
    out["context_used"] = _agent_tokens(a)
    todos = a.get("todos") or []
    out["todo_total"] = len(todos)
    out["todo_done"] = sum(1 for t in todos
                           if isinstance(t, dict) and t.get("status") == "completed")
    for k in ("summary", "questions", "next_steps", "verdict"):
        if a.get(k):
            out[k] = (a.get(k) if isinstance(a.get(k), str)
                      else a.get(k))
    if detail:
        out["reasoning"] = a.get("reasoning") or ""
        out["usage"] = a.get("usage") or {}
        out["result"] = a.get("result") or ""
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
    text = str(content or "")
    if len(text) > MAX_AGENT_CONTENT_CHARS:
        text = text[:MAX_AGENT_CONTENT_CHARS] + "\n[truncated]"
    msg = {"role": role, "content": text}
    if reasoning:
        msg["reasoning"] = reasoning
    if tool_calls:
        msg["tool_calls"] = tool_calls
    msgs = a.setdefault("messages", [])
    msgs.append(msg)
    if len(msgs) > MAX_AGENT_MESSAGES:
        del msgs[:len(msgs) - MAX_AGENT_MESSAGES]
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


def set_result(agent_id: str, result: str, **fields) -> None:
    a = AGENTS.get(agent_id)
    if not a:
        return
    a["result"] = (result or "")[:200000]
    for k in ("summary", "reasoning", "questions", "next_steps",
              "verdict", "usage"):
        v = fields.get(k)
        if v:
            a[k] = v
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
    try:
        import assistant_budget
        if not assistant_budget.allows(agent.get("owner") or "",
                                   model=model):
            set_status(aid, "error", error="daily token budget exceeded")
            _finish(agent)
            return
    except Exception:  # noqa: BLE001
        pass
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
    try:
        import assistant_budget
        result = str(agent.get("result") or "")
        comp = (len(result) + 3) // 4
        used = max(0, _agent_tokens(agent) - comp)
        assistant_budget.record(agent.get("owner") or "", prompt=used,
                                completion=comp,
                                model=agent.get("model") or "", kind="agent")
    except Exception:  # noqa: BLE001
        pass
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


async def wait(agent_ids: list, timeout: float | None = 300.0) -> list:
    evs = []
    for aid in agent_ids:
        a = AGENTS.get(aid)
        if not a or a.get("status") in TERMINAL:
            continue
        ev = a.get("done_event")
        if ev is not None:
            evs.append(ev)
    if evs:
        if timeout is None:
            await asyncio.gather(*(e.wait() for e in evs))
        else:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(e.wait() for e in evs)), timeout=timeout)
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
    _BUS.pop(owner, None)
    _BUS_SEQ.pop(owner, None)
