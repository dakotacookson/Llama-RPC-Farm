"""Harness chat and streaming helpers (moved from routes/assistant.py).

routes.assistant re-exports every name here; import from there or from this module."""
import access
import assistant_agents
import base64
import companion_harness
import config_loader as cfg
import harness_local
import hashlib
import io
import json
import model_retry
import os
import pydantic
import re
import runtime_paths
import swap_manager
import time
import uuid
from farm_addons import skills
from farm_addons import terminal
from fastapi import HTTPException
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from routes import skills_host
from web_shared import _raw_is_private
from assistant_history import (OLLAMA_CLOUD_CONTEXT, _native_shell, _setting_bool)


class Msg(pydantic.BaseModel):
    role: str
    content: str


class ChatIn(pydantic.BaseModel):
    model: str
    capability: str = "chat"
    decision_model: str = ""
    messages: list[Msg] = []
    system_prompt: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    image: str = ""
    images: list[str] = []
    skills: list[str] | None = None
    mcp_servers: list[str] | None = None
    plugin_tools: list[str] | None = None
    prompts: list[str] | None = None
    terminal_enabled: bool = False
    collection: str = ""
    embedding_model: str = ""
    memory_k: int = 4
    code_mode: bool = False
    pinned_docs: list[str] = []
    chat_id: str = ""
    agent: str = ""
    backend: str = ""
    harness_model: str = ""
    harness_id: str = ""
    max_rounds: int = 0
    no_continue: bool = False
    tools_enabled: bool = True
    continue_turn: bool = False
    agent_memory: dict = {}
    prompt_sections: dict = {}
    agent_capabilities: dict = {}
    # Thinking level for this turn only (default/off/low/medium/high/max);
    # empty uses the saved per-model or global setting.
    thinking: str = ""


def _caps_disable_tools(caps) -> bool:
    """True only for an explicit, non-empty all-false capability map."""
    return (isinstance(caps, dict) and bool(caps)
            and not any(bool(v) for v in caps.values()))


def _check_model(mid: str) -> None:
    if not mid:
        raise HTTPException(400, "model is required")
    if access.gate_open():
        return
    base_mid = mid.split("--")[0]
    if _raw_is_private(base_mid):
        raise HTTPException(404, f"model '{mid}' not found")
    allow = access.view_allow()
    if allow is not None and mid not in allow:
        raise HTTPException(404, f"model '{mid}' not found")


def _silent_wav_uri() -> str:
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return "data:audio/wav;base64," + base64.b64encode(b.getvalue()).decode()


def _swap_running_models() -> set:
    try:
        st = swap_manager.status()
        if not st.get("running"):
            return set()
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{st['port']}/running", timeout=5) as r:
            data = json.loads(r.read() or b"{}")
        return {str(m.get("model")) for m in (data.get("running") or [])
                if m.get("model") and m.get("state") == "ready"}
    except Exception:
        return set()


class WarmIn(pydantic.BaseModel):
    models: list[str] = []
    chat_id: str = ""
    backend: str = ""


# Messages the user sends while a main-chat turn runs. The page/TUI keep
# them queued and also post them here; the running tool loop folds them in
# at its next step and emits user_injected, and the client then drops them
# from its queue. Anything not taken before the turn ends is discarded here
# and the client sends it as a normal message.
_STEER: dict = {}       # (owner, chat_id) -> [{"id", "text"}]


_STEER_LIVE: dict = {}  # (owner, chat_id) -> running main-chat loops


_STEER_MAX = 20


def _steer_open(k) -> None:
    _STEER_LIVE[k] = _STEER_LIVE.get(k, 0) + 1


def _steer_close(k) -> None:
    n = _STEER_LIVE.get(k, 0) - 1
    if n > 0:
        _STEER_LIVE[k] = n
    else:
        _STEER_LIVE.pop(k, None)
        _STEER.pop(k, None)


def _steer_drain(k) -> list:
    return _STEER.pop(k, None) or []


class SteerIn(pydantic.BaseModel):
    chat_id: str
    text: str
    id: str = ""


DEFAULT_CONTEXT_COMPACT_PERCENT = 90


def _model_context_tokens(model_id: str, provider_context: int | None = None) -> int:
    """Per-request context window from the model's launch config.

    llama.cpp's `--parallel N` splits the configured `--ctx-size` across N
    slots, so each concurrent request (the chat or a sub-agent) only gets
    `ctx-size / N`. Load-balanced replicas each keep their own full ctx-size —
    load balancing adds slots without shrinking per-slot context.
    """
    if str(model_id or "").startswith("ollama:"):
        # Use the model's discovered context (e.g. 1,048,576 for
        # deepseek-v4.1-flash) instead of a 32k default. The per-model value
        # is refreshed from Ollama /api/show into settings.ollama_model_contexts.
        try:
            return int(assistant_agents.cloud_context(model_id))
        except Exception:
            return OLLAMA_CLOUD_CONTEXT
    if str(model_id or "").startswith("prov:"):
        return int(provider_context or 32768)
    if str(model_id or "").startswith("harness:"):
        hb, hm = _parse_harness_model(model_id)
        try:
            ctx = harness_local.model_context(hb, hm)
        except Exception:
            ctx = 0
        if ctx:
            return ctx
        # Adapters that do not advertise a window (Claude Code/Kiro today)
        # fall back to the provider's published input window.
        return {"claude-code": 200000, "codex": 256000,
                "cursor": 200000, "kiro": 200000,
                "copilot": 128000, "antigravity": 200000}.get(hb, 128000)
    try:
        # resolve base OR `mid--variant` ids from the effective config map
        m = assistant_agents.model_config(model_id) or cfg.get_model(model_id) or {}
        if hasattr(m, "get"):
            flags = m.get("flags") or {}
        else:
            flags = getattr(m, "flags", {}) or {}
        par = 1
        try:
            if (m.get("load_balance") if hasattr(m, "get") else None):
                # each replica splits its own ctx-size by the per-replica cap
                par = max(1, int((m.get("lb_max_inflight")
                                  if hasattr(m, "get") else None)
                                 or flags.get("parallel") or 1))
            else:
                par = max(1, int(flags.get("parallel") or 1))
        except (TypeError, ValueError):
            par = 1
        for key in ("ctx-size", "c", "context-size", "n_ctx"):
            if flags.get(key) is None:
                continue
            try:
                n = int(flags[key])
            except (TypeError, ValueError):
                continue
            if n > 0:
                return max(1, n // par)
    except Exception:
        pass
    return 8192


def _context_too_large_text(model: str, used: int, limit: int) -> str:
    return (f"Prompt too large for {model}: about {used:,} tokens, but this "
            f"model's context window is {limit:,} tokens. Start a new chat, "
            "remove attachments or pinned documents, or choose a model with a "
            "larger context window.")


def _model_failure_text(detail: str, model: str) -> str:
    text = str(detail or "")
    low = text.lower()
    markers = (
        "exceed_context_size", "exceeds the available context",
        "context size", "context window", "n_ctx", "prompt is too long",
        "too many tokens", "maximum context", "max context",
        "requested tokens exceed",
    )
    if any(m in low for m in markers):
        return (f"Prompt too large for {model}. The model rejected the request "
                "because it exceeds its context window. Start a new chat, remove "
                "attachments or pinned documents, or choose a model with a larger "
                "context window.")
    return "Model call failed: " + text


def _estimate_tokens(messages) -> int:
    # Conservative, dependency-free estimate. Four chars/token and a small
    # per-message overhead; tool/image payloads are not counted here.
    total = 0
    for m in (messages or []):
        content = (m.get("content") if isinstance(m, dict)
                   else getattr(m, "content", ""))
        total += 4 + (len(str(content or "")) + 3) // 4
    return total


def _msg_content(m) -> str:
    return str((m.get("content") if isinstance(m, dict)
                else getattr(m, "content", "")) or "")


def _normalize_system_first(messages):
    """Merge every system message into one leading system turn.

    Some plugins (and the companion transform) prepend user/context turns,
    which puts a system message later in the list. Qwen-family chat templates
    reject that outright, so normalize before every model call.
    """
    systems, rest = [], []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "") == "system":
            c = str(m.get("content") or "").strip()
            if c:
                systems.append(c)
        else:
            rest.append(m)
    if not systems:
        return rest
    return [{"role": "system", "content": "\n\n".join(systems)}] + rest


def _compaction_split(messages, limit: int, percent: int = 90):
    """Split history into (system, kept, dropped) under the model's window.

    Deterministic: system blocks are trimmed first if they alone exceed the
    budget, then the newest conversation turns that fit are kept. Returns the
    dropped prefix (oldest turns) so callers can summarize it.
    """
    pct = max(50, min(100, int(percent or 90)))
    budget = max(512, int(limit * pct / 100) - 512)
    msgs = list(messages or [])
    system, convo = [], []
    for m in msgs:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        (system if role == "system" else convo).append(m)

    sys_tokens = _estimate_tokens(system)
    if sys_tokens > budget and system:
        max_chars = max(512, (budget * 4) // max(1, len(system)))
        trimmed = []
        for m in system:
            c = _msg_content(m)
            if len(c) > max_chars:
                c = c[:max_chars] + "\n[context truncated to fit model window]"
            trimmed.append({"role": "system", "content": c})
        system = trimmed
        sys_tokens = _estimate_tokens(system)

    kept = []
    used = sys_tokens
    for m in reversed(convo):
        t = _estimate_tokens([m])
        if kept and used + t > budget:
            break
        kept.append(m)
        used += t
    kept.reverse()
    dropped = convo[:len(convo) - len(kept)]
    return system, kept, dropped, pct


def _assemble_compacted(system, kept, summary: str, dropped: int,
                        limit: int, pct: int):
    """Combine system + optional rolling summary + kept turns into one leading
    system message. Qwen-family chat templates reject a system message
    anywhere except the first message, so never emit a second system turn."""
    sys_text = "\n\n".join(
        c for c in (_msg_content(m).strip() for m in system) if c)
    summary = str(summary or "").strip()
    if summary:
        label = ("[conversation summary] Earlier turns were condensed to fit "
                 f"this model's context window ({limit} tokens, {pct}% budget):")
        block = label + "\n" + summary
        sys_text = (sys_text + "\n\n" + block) if sys_text else block
    if dropped:
        marker = (f"[context compacted] {dropped} earlier conversation "
                  "message(s) omitted to fit this model's configured "
                  f"context window ({limit} tokens, {pct}% budget).")
        if summary:
            marker += " Prefer the summary above for context that is missing."
        sys_text = (sys_text + "\n\n" + marker) if sys_text else marker
    out = [{"role": "system", "content": sys_text}] if sys_text else []
    out.extend(kept)
    return out


def _compact_messages(messages, limit: int, percent: int = 90):
    """Keep system context + the newest turns under the model's real window.

    Deterministic truncation fallback: old turns are dropped behind a visible
    system marker. It never mutates the stored chat history.
    """
    system, kept, dropped, pct = _compaction_split(messages, limit, percent)
    return (_assemble_compacted(system, kept, "", len(dropped), limit, pct),
            len(dropped))


def _agent_turn_blocks(messages):
    """Group an agent transcript into atomic turns.

    A `tool` message must stay attached to the assistant turn that issued the
    matching tool_calls; dropping one without the other makes the next request
    invalid. Group the convo (non-system) into ``[anchor, *attached_tools]``.
    """
    blocks, cur = [], []
    for m in messages or []:
        role = m.get("role") if isinstance(m, dict) else ""
        if role == "tool" and cur:
            cur.append(m)
        else:
            if cur:
                blocks.append(cur)
            cur = [m]
    if cur:
        blocks.append(cur)
    return blocks


def _compact_agent_messages(messages, limit, percent=90):
    """Turn-aware compaction for a sub-agent loop.

    Unlike the chat helper this never splits an assistant tool_calls turn from
    its tool results. Returns ``(messages, dropped_messages, pct)``. The caller
    must flush ``dropped_messages`` to episodic memory before dropping them.
    """
    pct = max(50, min(100, int(percent or 90)))
    budget = max(512, int(limit * pct / 100) - 512)
    msgs = list(messages or [])
    system = [m for m in msgs
              if (m.get("role") if isinstance(m, dict) else "") == "system"]
    convo = [m for m in msgs
             if (m.get("role") if isinstance(m, dict) else "") != "system"]
    blocks = _agent_turn_blocks(convo)
    used = _estimate_tokens(system)
    kept = []
    for block in reversed(blocks):
        t = _estimate_tokens(block)
        if kept and used + t > budget:
            break
        kept.append(block)
        used += t
    kept.reverse()
    dropped_blocks = blocks[:len(blocks) - len(kept)]
    dropped = [m for block in dropped_blocks for m in block]
    sys_text = "\n\n".join(str(m.get("content") or "").strip()
                           for m in system if str(m.get("content") or "").strip())
    if dropped:
        marker = (f"[context compacted] {len(dropped)} earlier message(s) "
                  f"omitted to fit this agent's context window ({limit} "
                  f"tokens, {pct}% budget).")
        sys_text = (sys_text + "\n\n" + marker) if sys_text else marker
    out = [{"role": "system", "content": sys_text}] if sys_text else []
    out.extend(m for block in kept for m in block)
    return out, dropped, pct


def _agent_context_limit(model: str) -> int:
    """Per-slot context for a sub-agent's model; 0 when unknown."""
    try:
        return max(0, int(assistant_agents.context_per_slot(model) or 0))
    except Exception:  # noqa: BLE001
        return 0


def _flush_agent_context(agent: dict, dropped) -> None:
    """Persist what compaction is about to drop, before it is dropped.

    Writes an episodic record (non-promotable, ``session=run``) through the
    memory brain when it is installed, and keeps a bounded copy on the agent
    record. Never raises: memory is optional and must not block a turn.
    """
    if not dropped:
        return
    aid = str(agent.get("id") or "")
    lines = []
    for m in dropped[-40:]:
        role = str(m.get("role") or "")
        body = str(m.get("content") or "")
        if body:
            lines.append(f"{role}: {body[:1500]}")
    text = "\n".join(lines).strip()
    if not text:
        return
    try:
        agent["context_summary"] = (
            (str(agent.get("context_summary") or "") + "\n" + text).strip()
        )[-8000:]
    except Exception:  # noqa: BLE001
        pass
    try:
        from farm_addons import memory_brain
        mem = agent.get("memory") or {}
        write = mem.get("write") if isinstance(mem.get("write"), list) else []
        scope = str((write or [""])[0] or "").strip()
        if not scope:
            scope = "run:" + str(agent.get("run_id") or aid or "run")
        memory_brain.remember(
            agent.get("owner") or "",
            scope=scope,
            kind="episode",
            text=memory_brain.redact(text)[:8000],
            origin="agent",
            session="run",
            importance=4,
            source="subagent-compaction",
            run_id=str(agent.get("run_id") or aid or ""),
            card_id=str(agent.get("board_card_id") or ""),
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        assistant_agents.add_step(
            aid, "compact", "context",
            f"flushed and dropped {len(dropped)} message(s)")
    except Exception:  # noqa: BLE001
        pass


# Below this many tokens in the *unsummarized tail*, reuse the existing rolling
# summary instead of paying for another summarization model call. This keeps a
# sliding-window chat from summarizing on every single turn.
SUMMARIZE_MIN_TAIL_TOKENS = 400


SUMMARIZE_MAX_INPUT_CHARS = 60_000


SUMMARIZE_MAX_MESSAGES = 240


SUMMARIZE_MAX_OUTPUT_TOKENS = 700


SUMMARIZE_TIMEOUT_SECONDS = 120.0


def _summary_anchor(messages) -> str:
    if not messages:
        return ""
    return hashlib.sha256(_msg_content(messages[0]).encode("utf-8")).hexdigest()[:32]


def _terminal_harness(request: Request | None) -> bool:
    try:
        ua = str(request.headers.get("user-agent") or "").lower() if request else ""
        return "llama-harness-tui" in ua
    except Exception:
        return False


def _acp_mode_directive(c) -> str:
    """Single per-turn directive prepended to ACP prompts. There is
    no separate code mode: the model classifies the request."""
    return ("[FARM HARNESS] Classify the request first: ordinary "
            "conversation (stories, explanations, writing, questions) -> "
            "answer directly and do not use tools; code/debugging or "
            "explicit actions -> act and verify. Use a tool only when "
            "it genuinely helps. ")


_TERMINAL_TOOL = {
    "type": "function",
    "function": {
        "name": "run_terminal",
        "description": (
            "Run a shell command on the active terminal backend. "
            "Use it for real execution: Python/Node/shell scripts, math and "
            "data tasks, file conversion, building projects, and zipping "
            "artifacts. If a needed package or tool is missing, install it "
            "(pip3 install --user, npm install, or sudo apt-get install -y) "
            "and continue. Set timeout_seconds for installs, builds, and "
            "tests that may exceed two minutes; the Docker sandbox caps a "
            "single wait at 300s. Only write files the user asked to keep or "
            "download (under artifacts/); for content the user just wants to "
            "see, render it in the chat reply instead of only writing a file."),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "Shell command to execute"},
                "cwd": {"type": "string",
                        "description": "Optional working directory"},
                "machine": {"type": "string",
                            "description": ("Optional one-call backend override: "
                                            "'sandbox', 'farm'/'farm-host'/"
                                            "'native', or a companion id/name. "
                                            "Does not change the session's "
                                            "selected machine.")},
                "timeout_seconds": {
                    "type": "integer", "minimum": 1, "maximum": 600,
                    "description": ("Seconds to wait before reporting a "
                                    "timeout. Default 120, max 600; the "
                                    "Docker sandbox caps at 300.")},
            },
            "required": ["command"],
        },
    },
}


_MACHINE_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "machine_list",
        "description": ("List the available execution backends: Open Terminal "
                        "sandbox, farm-native shell, and connected companion "
                        "machines. Shows the selected machine and terminal target."),
        "parameters": {"type": "object", "properties": {}},
    },
}


_MACHINE_SELECT_TOOL = {
    "type": "function",
    "function": {
        "name": "machine_select",
        "description": ("Switch the active machine backend and optionally its "
                        "workspace without asking the user. Use 'sandbox' for "
                        "Open Terminal, 'farm' for the farm-native shell, or a "
                        "companion id/name. The switch applies to subsequent "
                        "terminal/tool calls in this turn."),
        "parameters": {
            "type": "object",
            "properties": {
                "machine": {"type": "string",
                            "description": "sandbox, farm, or companion id/name"},
                "workspace": {"type": "string",
                              "description": "Optional companion workspace path"},
            },
            "required": ["machine"],
        },
    },
}


_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": "search_memory",
        "description": (
            "Search federated memory: the file brain (personal facts and "
            "preferences), Obsidian notes (research/docs/admin), and the RAG "
            "collection when configured. Use only when the user asks about "
            "stored material, history, files, or facts that may be in memory. "
            "Do not call this for ordinary conversation."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "What to search memory for"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12,
                          "description": "Maximum chunks to return (default 4)"},
            },
            "required": ["query"],
        },
    },
}


_MEMORY_SAVE_TOOL = {
    "type": "function",
    "function": {
        "name": "save_memory",
        "description": (
            "Save a durable fact or preference the user explicitly asked you "
            "to remember. Do not save ordinary chat, secrets, or credentials "
            "unless the user explicitly asks. Use search_memory before saving "
            "when unsure whether it already exists."),
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string",
                            "description": "The memory text to save"},
                "title": {"type": "string",
                          "description": "Short title (optional)"},
            },
            "required": ["content"],
        },
    },
}


_CODE_INDEX_TOOL = {
    "type": "function",
    "function": {
        "name": "index_codebase",
        "description": (
            "Index a git workspace into a Qdrant code collection for code "
            "search. Only call with an explicit farm-host workspace path. "
            "The workspace must be inside a git repository; secrets and "
            "ignored files are skipped."),
        "parameters": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string",
                              "description": "Absolute farm-host git workspace path"},
                "collection": {"type": "string",
                               "description": "Optional Qdrant collection name"},
            },
            "required": ["workspace"],
        },
    },
}


_NOTE_SAVE_TOOL = {
    "type": "function",
    "function": {
        "name": "save_note",
        "description": (
            "Save a research note, document summary, todo list, or admin note "
            "to the user's Obsidian vault. Use this for long-form knowledge, "
            "not for personal preferences."),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string",
                          "description": "Short note title"},
                "body": {"type": "string",
                         "description": "Markdown body to save"},
                "kind": {"type": "string",
                         "enum": ["note", "diary", "research"],
                         "description": "note (default), diary entry, or research"}},
            "required": ["title", "body"],
        },
    },
}


_BOARD_SCRIPT = r'''#!/usr/bin/env python3
import argparse, base64, json, os, time
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

ROOT = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(ROOT, "events.jsonl")
MD = os.path.join(ROOT, "BOARD.md")
CONTRACT = os.path.join(ROOT, "CONTRACT.md")
LOCK = os.path.join(ROOT, ".lock")

def b64(v):
    return base64.b64decode(v or "").decode("utf-8", "replace")

def lock(exclusive):
    f = open(LOCK, "a+")
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
    return f

def unlock(f):
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    f.close()

def read_events(since, limit):
    out = []
    if not os.path.exists(EVENTS):
        return out
    with open(EVENTS, "r", encoding="utf-8") as fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if int(ev.get("seq") or 0) > since:
                out.append(ev)
    return out[-limit:]

def cmd_init(a):
    if not os.path.exists(CONTRACT):
        with open(CONTRACT, "w", encoding="utf-8") as fh:
            fh.write(b64(a.contract_b64)[:20000])
    open(EVENTS, "a", encoding="utf-8").close()
    open(MD, "a", encoding="utf-8").close()
    print(json.dumps({"ok": True}))

def cmd_post(a):
    text = b64(a.text_b64)[:4000]
    try:
        files = json.loads(b64(a.files_b64) or "[]")
    except Exception:
        files = []
    files = [str(x)[:300] for x in files[:50]]
    f = lock(True)
    try:
        seq = 0
        if os.path.exists(EVENTS):
            with open(EVENTS, "r", encoding="utf-8") as fh:
                seq = sum(1 for _ in fh)
        ev = {"seq": seq + 1, "ts": time.time(), "agent": a.agent[:80],
              "type": a.type[:24], "text": text, "files": files}
        with open(EVENTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        with open(MD, "a", encoding="utf-8") as fh:
            fh.write("\n## [%s] %s - %s\n\n%s\n" % (
                time.strftime("%H:%M:%S"), ev["agent"], ev["type"], text))
            if files:
                fh.write("\nFiles: " + ", ".join(files) + "\n")
        print(json.dumps({"ok": True, "seq": ev["seq"]}))
    finally:
        unlock(f)

def cmd_read(a):
    f = lock(False)
    try:
        events = read_events(a.since, a.limit)
        contract = ""
        if a.include_contract and os.path.exists(CONTRACT):
            with open(CONTRACT, "r", encoding="utf-8") as fh:
                contract = fh.read()
        print(json.dumps({"events": events, "contract": contract}))
    finally:
        unlock(f)

def cmd_contract_set(a):
    text = b64(a.text_b64)[:20000]
    f = lock(True)
    try:
        with open(CONTRACT, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(json.dumps({"ok": True}))
    finally:
        unlock(f)

p = argparse.ArgumentParser()
sub = p.add_subparsers(dest="cmd", required=True)
i = sub.add_parser("init")
i.add_argument("--contract-b64", default="")
i.add_argument("--agents-b64", default="")
i.set_defaults(fn=cmd_init)
po = sub.add_parser("post")
po.add_argument("--agent", default="agent")
po.add_argument("--type", default="progress")
po.add_argument("--text-b64", default="")
po.add_argument("--files-b64", default="")
po.set_defaults(fn=cmd_post)
r = sub.add_parser("read")
r.add_argument("--since", type=int, default=0)
r.add_argument("--limit", type=int, default=50)
r.add_argument("--include-contract", action="store_true")
r.set_defaults(fn=cmd_read)
c = sub.add_parser("contract-set")
c.add_argument("--text-b64", default="")
c.set_defaults(fn=cmd_contract_set)
args = p.parse_args()
args.fn(args)
'''


# (owner, chat_id) -> {"run_id","dir","user","session"}
_BOARD_RUNS: dict = {}


def _board_key(owner: str, chat_id: str) -> tuple:
    return (owner or "", chat_id or "")


def _b64(text) -> str:
    return base64.b64encode(str(text or "").encode("utf-8")).decode("ascii")


def _default_contract(run_id: str, goal: str, agents: list) -> str:
    lines = [
        f"# Shared contract — run {run_id}",
        "",
        "## Goal",
        (goal or "(no user goal captured)").strip()[:4000],
        "",
        "## Agents and tasks",
    ]
    for a in agents[:24]:
        lines.append(f"- **{a.get('name') or 'agent'}**: {a.get('task') or ''}"[:1200])
    lines += [
        "",
        "## File ownership / interfaces",
        "(Agree on the shared board. Each agent posts a plan with owned paths and",
        "interface assumptions before editing; the orchestrator resolves conflicts.)",
        "",
        "## Acceptance criteria",
        "- The delegated tasks above are completed and reported.",
        "- The orchestrator integrates the results and produces the final output.",
        "",
        "## Coordination rules",
        "- Read this contract and the board before starting.",
        "- Post a `plan` (scope, owned files, interfaces) via `board_post` first.",
        "- Post `progress`, `blocked`, `proposal`, and `done` events as you work.",
        "- Do not edit files outside your agreed scope. Propose contract changes",
        "  on the board; only the orchestrator applies them.",
    ]
    return "\n".join(lines) + "\n"


async def _board_exec(user: str, session: str, board_dir: str, argv: list,
                      timeout: int = 30) -> str:
    import shlex
    cmd = ("python3 " + shlex.quote(str(board_dir) + "/board.py") + " "
           + " ".join(shlex.quote(str(a)) for a in argv))
    out = await run_in_threadpool(
        terminal.exec_command, user, cmd, "", session, timeout)
    return terminal._output_data(out) or ""


async def _ensure_board_run(owner: str, chat_id: str, user: str, session: str,
                            goal: str, agents: list) -> dict:
    key = _board_key(owner, chat_id)
    run = _BOARD_RUNS.get(key)
    if run:
        return run
    import shlex
    run_id = uuid.uuid4().hex[:10]
    base = f"runs/{run_id}"
    contract = _default_contract(run_id, goal, agents)
    script = _b64(_BOARD_SCRIPT)
    cmd = ("mkdir -p " + shlex.quote(base)
           + " && printf %s " + shlex.quote(script)
           + " | base64 -d > " + shlex.quote(base + "/board.py")
           + " && python3 " + shlex.quote(base + "/board.py")
           + " init --contract-b64 " + shlex.quote(_b64(contract))
           + " --agents-b64 " + shlex.quote(_b64(json.dumps(agents))))
    await run_in_threadpool(terminal.exec_command, user, cmd, "", session, 30)
    run = {"run_id": run_id, "dir": base, "user": user,
           "session": session, "contract": contract}
    _BOARD_RUNS[key] = run
    return run


async def _handle_board_tool(tool: str, args: dict, owner: str, chat_id: str,
                             user: str, session: str,
                             board_dir: str = "",
                             agent_name: str = "orchestrator") -> str:
    """Legacy board_post/read/contract_set, now backed by the Kanban store."""
    import assistant_board
    try:
        board = str(args.get("board_id") or chat_id or "") or \
            assistant_board.current_board(owner or "")
        if tool == "board_post":
            typ = str(args.get("type") or "progress").strip().lower()[:24]
            text = str(args.get("text") or "")
            files = args.get("files") or []
            if not isinstance(files, list):
                files = [files]
            out = assistant_board.add_note(
                owner or "", board, agent_name or "agent",
                typ, text, files)
            return f"Posted to board (seq {out.get('seq')})."
        if tool == "board_read":
            try:
                since = max(0, int(args.get("since") or 0))
            except Exception:
                since = 0
            try:
                limit = int(args.get("limit") or 50)
            except Exception:
                limit = 50
            limit = max(1, min(limit, 200))
            lines = []
            if args.get("include_contract"):
                contract = assistant_board.get_contract(owner or "", board)
                if contract.get("text"):
                    lines.append("CONTRACT:\n" + str(contract["text"])[:12000])
            for ev in assistant_board.list_activity(
                    owner or "", board, since, limit):
                d = ev.get("details") or {}
                text = str(d.get("text") or d.get("summary")
                           or d.get("title") or d.get("status") or "")
                actor = (ev.get("actor_id") or ev.get("agent_id")
                         or ev.get("actor_type") or "system")
                typ = d.get("type") or ev.get("action") or ""
                cid = ev.get("card_id") or ""
                line = f"[{ev.get('seq')}] {actor} ({typ}): {text}"
                if cid:
                    line += f"  [card {str(cid)[:8]}]"
                lines.append(line)
            return "\n".join(lines)[:14000] or "Board is empty."
        if tool == "contract_set":
            text = str(args.get("text") or "").strip()
            if not text:
                return "[error] missing contract text"
            out = assistant_board.set_contract(owner or "", board, text)
            return f"Contract updated (version {out.get('version')})."
    except Exception as e:  # noqa: BLE001
        return f"[error] {e}"
    return f"[error] unknown board tool: {tool}"


def _cancel_card_agents(owner: str, card: dict) -> None:
    """Stop every worker attached to a card that reached a terminal state."""
    aid = str(card.get("assignee_agent_id") or "")
    if aid:
        try:
            assistant_agents.cancel(aid)
        except Exception:
            pass
    cid = str(card.get("id") or "")
    if not cid:
        return
    for a in list(assistant_agents.list_for(owner)):
        if str(a.get("board_card_id") or "") == cid:
            try:
                assistant_agents.cancel(a["id"])
            except Exception:
                pass


_ASKED_BLOCKED: set = set()


_BOARD_POST_TOOL = {    "type": "function",
    "function": {
        "name": "board_post",
        "description": (
            "Post an event to the shared run board so other agents and the "
            "orchestrator can see it. Types: plan, progress, proposal, "
            "question, decision, handoff, blocked, done. Post a plan (scope, "
            "owned files, interfaces) before editing, then progress/done."),
        "parameters": {
            "type": "object",
            "properties": {
                "type": {"type": "string",
                         "enum": ["plan", "progress", "proposal", "question",
                                  "decision", "handoff", "blocked", "done"]},
                "text": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["type", "text"],
        },
    },
}


_BOARD_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "board_read",
        "description": (
            "Read the shared run board (and optionally the contract) to see "
            "other agents' plans, decisions, and progress."),
        "parameters": {
            "type": "object",
            "properties": {
                "since": {"type": "integer"},
                "limit": {"type": "integer"},
                "include_contract": {"type": "boolean"},
            },
        },
    },
}


_CONTRACT_TOOL = {
    "type": "function",
    "function": {
        "name": "contract_set",
        "description": (
            "Orchestrator only: replace the shared run contract after reading "
            "agent proposals. Keep goal, ownership, interfaces, acceptance."),
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
}


_TODOS_TOOL = {
    "type": "function",
    "function": {
        "name": "update_todos",
        "description": (
            "Create or replace the task todo list for multi-step work. Break "
            "the task into 3-8 concrete steps, keep exactly one in_progress, "
            "and update statuses as you go. Call it again after EVERY completed "
            "step, before starting the next: mark the finished step completed "
            "and the next one in_progress. Never batch several steps into one "
            "update. Use it for big tasks; skip it for one-step requests. This "
            "is the only way to maintain the visible todo list."),
        "parameters": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {"type": "string",
                                       "enum": ["pending", "in_progress",
                                                "completed", "cancelled"]},
                            "priority": {"type": "string",
                                         "enum": ["high", "medium", "low"]},
                        },
                        "required": ["content", "status"],
                    },
                },
                "explanation": {"type": "string"},
            },
            "required": ["todos"],
        },
    },
}


_TODO_STATUSES = ("pending", "in_progress", "completed", "cancelled")


def _normalize_todos(args: dict) -> list:
    out = []
    raw = args.get("todos")
    if not isinstance(raw, list):
        return out
    for t in raw[:50]:
        if not isinstance(t, dict):
            continue
        content = str(t.get("content") or "").strip()
        if not content:
            continue
        status = str(t.get("status") or "pending").strip().lower()
        if status not in _TODO_STATUSES:
            status = "pending"
        priority = str(t.get("priority") or "").strip().lower()
        item = {"content": content[:500], "status": status}
        if priority in ("high", "medium", "low"):
            item["priority"] = priority
        out.append(item)
    return out


def _todo_summary(todos: list) -> str:
    if not todos:
        return "Todo list cleared."
    done = sum(1 for t in todos if t["status"] == "completed")
    lines = [f"Todo list updated ({done}/{len(todos)} completed):"]
    for t in todos:
        lines.append(f"- [{t['status']}] {t['content']}")
    nxt = next((t for t in todos if t["status"] == "in_progress"), None)
    if nxt:
        lines.append("Next: " + str(nxt["content"]))
    elif all(t["status"] in ("completed", "cancelled") for t in todos):
        lines.append("All steps are complete.")
    lines.append("Update this list again before starting the next step.")
    return "\n".join(lines)[:4000]


_SKILL_WRITE_TOOLS = [
    ("skill_create",
     "Create a private Agent Skill for this user. Use the existing Farm Skills store. Requires user approval.",
     {"name": {"type": "string"},
      "description": {"type": "string"},
      "body": {"type": "string"},
      "license": {"type": "string"}}),
    ("skill_update",
     "Update an existing Agent Skill owned by this user. Requires user approval.",
     {"slug": {"type": "string"}, "content": {"type": "string"}}),
    ("skill_delete",
     "Delete an Agent Skill owned by this user. Requires explicit user approval.",
     {"slug": {"type": "string"}}),
    ("skill_import",
     "Import existing skill files/folders from the desktop workspace without rewriting them. Requires user approval. If import reports errors, relay them; do not recreate the skill with skill_create unless the user explicitly asks.",
     {"path": {"type": "string",
               "description": "Desktop workspace path to a skill folder or a folder containing skill folders"}}),
]


_AGENT_WRITE_TOOLS = [
    ("agent_create",
     "Create a private custom sub-agent for this user. The agent is gated to the creating access key; built-in team agents stay read-only. No catalog. Requires user approval.",
     {"name": {"type": "string"},
      "description": {"type": "string"},
      "body": {"type": "string",
               "description": "Full role prompt (responsibilities, rules, output format)"},
      "model": {"type": "string",
                "description": "Optional model id; omit/inherit = current chat model"},
      "edit": {"type": "string", "enum": ["allow", "deny", "ask"],
               "description": "Whether the agent may edit files"},
      "terminal": {"type": "string", "enum": ["allow", "deny", "ask"],
                   "description": "Whether the agent may run terminal commands"}}),
    ("agent_update",
     "Update a custom agent owned by this user. Content is the complete Markdown file including frontmatter. Requires user approval.",
     {"slug": {"type": "string"}, "content": {"type": "string"}}),
    ("agent_delete",
     "Delete a custom agent owned by this user. Requires explicit user approval.",
     {"slug": {"type": "string"}}),
    ("agent_import",
     "Import existing agent Markdown file(s) from the desktop workspace without rewriting them. Imports stay private to this key. Requires user approval.",
     {"path": {"type": "string",
               "description": "Desktop path to an agent .md file or a folder of agent files"}}),
]


_SPAWN_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "spawn_agents",
        "description": (
            "Delegate one or more independent subtasks to background "
            "sub-agents. Each gets a fresh context and its own tool loop, then "
            "returns a concise report. Use it for parallelizable work (research, "
            "several files, separate analyses) and for keeping your own context "
            "lean. The number you can run at once is capped by the model's "
            "spare inference slots; extra tasks queue. Sub-agents cannot ask "
            "the user questions. Call wait_agents when you need their results "
            "before answering. For scoped work, pass a developer team role in "
            "`agent` (project-manager, developer, qe, secops, devops, "
            "docs-site-writer, web-designer, code-reviewer). Use this for 1-2 "
            "independent subtasks; use the "
            "`software_team` board pipeline for a multi-stage project. Omit "
            "`model` to use the role/chat model; if you set one it MUST be an "
            "existing configured model id — never invent names. If a sub-agent "
            "fails, read the error, split the work into smaller tasks, and "
            "retry."),
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "Subtasks to run, each with a self-contained task description",
                    "items": {
                        "type": "object",
                        "properties": {
                            "task": {"type": "string"},
                            "name": {"type": "string",
                                     "description": "Short label"},
                            "agent": {"type": "string",
                                      "description": ("Optional role id. Developer team roles include "
                                                      "project-manager, developer, qe, secops, devops, "
                                                      "docs-site-writer, web-designer, code-reviewer, or a "
                                                      "custom agent id created with agent_create.")},
                            "model": {"type": "string",
                                      "description": "Optional model override"},
                        },
                        "required": ["task"],
                    },
                },
                "model": {"type": "string",
                          "description": "Default model for tasks without one"},
                "wait": {"type": "boolean",
                         "description": "Wait for completion before returning"},
                "board_id": {"type": "string",
                             "description": "Optional board for mirrored cards; without one the agents run unmirrored"},
                "track_on_board": {"type": "boolean",
                         "description": "Mirror each task as a Kanban card and update it on completion (default true; set false to opt out)"},
                "timeout_seconds": {"type": "integer"},
            },
            "required": ["tasks"],
        },
    },
}


_WAIT_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "wait_agents",
        "description": (
            "Wait for spawned sub-agents to finish (optionally a specific id "
            "list; omit to wait for all of yours) and return their reports."),
        "parameters": {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "string"}},
                "timeout_seconds": {"type": "integer"},
            },
        },
    },
}


_CANCEL_AGENT_TOOL = {
    "type": "function",
    "function": {
        "name": "cancel_agent",
        "description": "Cancel a running sub-agent by id.",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
}


_MESSAGE_AGENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "message_agents",
        "description": (
            "Send a short coordination message to another agent in the same "
            "run, or broadcast to all of them. Recipients receive it at their "
            "next tool round, so use it for hand-offs, shared facts, "
            "interface/contract changes, and blockers — not for results "
            "(wait_agents returns those). Keep it terse."),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string",
                       "description": "Agent id, or * to broadcast to the run"},
                "text": {"type": "string"},
            },
            "required": ["to", "text"],
        },
    },
}


_READ_AGENT_MESSAGES_TOOL = {
    "type": "function",
    "function": {
        "name": "read_agent_messages",
        "description": (
            "Read coordination messages sent to you (or broadcast to your run) "
            "by other agents since your last check."),
        "parameters": {"type": "object", "properties": {}},
    },
}


_AUTOMATION_TOOLS = [
    ("automation_list", "List this user's scheduled tasks and heartbeats.", {}),
    ("automation_create", "Create a farm automation with the farm scheduler. Use this for every recurring, scheduled, triggered, or notification job. Use command for sandbox/companion targets; use prompt + model for agent targets. A prompt-only greeting is an agent target, not a companion-command target. The prompt must define the final deliverable and delivery (concise summary in the notification by default, a file/artifact, or a named connected service); if the user has not specified, ask before creating. Never create an automation whose result would be only process narration.",
     {"name": {"type": "string"}, "trigger_type": {"type": "string", "enum": ["cron", "once", "event"]},
      "trigger_event": {"type": "string", "description": "chat_created, chat_saved, or chat_deleted"},
      "cron": {"type": "string", "description": "Cron/interval for cron; ISO date-time for once"},
      "kind": {"type": "string", "enum": ["task", "heartbeat"]},
      "target": {"type": "string", "enum": ["sandbox", "companion", "agent"]},
      "command": {"type": "string"}, "prompt": {"type": "string"}, "model": {"type": "string"},
      "harness_id": {"type": "string"}, "workspace": {"type": "string"},
      "offline_policy": {"type": "string", "enum": ["skip", "queue"]},
      "timeout": {"type": "integer", "description": "sandbox/companion command timeout only; omit for agent automations"},
      "max_tokens": {"type": "integer"}, "enabled": {"type": "boolean"},
      "deliver": {"type": "string", "enum": ["inbox", "chat", "ask"],
                  "description": "Where the result goes: inbox (default), chat (post into chat_id), or ask (show an ask_user question)."},
      "chat_id": {"type": "string", "description": "Target chat for deliver=chat; omit to use the current chat."},
      "ask_options": {"type": "array", "items": {"type": "string"}}}),
    ("automation_run", "Run an automation immediately.", {"id": {"type": "string"}}),
    ("automation_toggle", "Pause or resume an automation.", {"id": {"type": "string"}}),
    ("automation_delete", "Delete an automation.", {"id": {"type": "string"}}),
]


_DECISION_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_decision",
        "description": (
            "Ask the user's configured TypeSafe decision model for a cheap "
            "first-pass classification, sort, rank, or route. Use it when a "
            "decision reduces to 2-8 concrete options, especially before "
            "heavier automation/agent reasoning. You construct the Laya "
            "request yourself from the available context: state, question, "
            "and options. Never ask the user to format it. Returns "
            "probabilities and a confidence score. If confidence is below "
            "0.5, the options are ambiguous, or the call fails, ignore the "
            "result and fall back to your own reasoning with the active "
            "chat/automation model."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "state": {"type": "string",
                          "description": "Concise facts and constraints for the decision."},
                "question": {"type": "string",
                             "description": "The exact decision or routing question."},
                "options": {"type": "array", "items": {"type": "string"},
                            "minItems": 2, "maxItems": 8,
                            "description": "Concrete candidate choices."},
            },
            "required": ["state", "question", "options"],
        },
    },
}


_ASK_USER_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_user",
        "description": (
            "Ask the user a clarifying question and wait for their answer "
            "before continuing. Use whenever you are unsure how to proceed: "
            "an unclear goal, missing requirement, ambiguous approach, "
            "unknown scope/constraints, or a choice that changes what you "
            "build. You may ask one or several questions in a single call: "
            "use the `questions` array to batch independent details (for "
            "example design style + target areas) so the user answers them in "
            "one form. Give 2-6 plausible options per question and allow a "
            "free-text answer. Before starting non-trivial work, if your "
            "confidence that you understand the user's intent is below 0.5, "
            "ask here before proceeding; at 0.5 or higher, proceed. This is "
            "the only channel for questions to the user: never ask questions "
            "in the reply text. Skip it only for trivial/casual requests with "
            "obvious intent."),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string",
                          "description": "Optional form title"},
                "questions": {
                    "type": "array",
                    "description": (
                        "One or more questions to ask in a single form. Use "
                        "several when you need multiple details (e.g. design "
                        "style + which areas). The user answers each."),
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "header": {"type": "string",
                                       "description": "Short label (<= 30 chars)"},
                            "options": {
                                "type": "array",
                                "description": "2-6 short concrete choices; never omit options",
                                "minItems": 2,
                                "maxItems": 6,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "description": {"type": "string"},
                                    },
                                    "required": ["label"],
                                },
                            },
                            "allow_custom": {"type": "boolean",
                                              "description": "Always true; free-text is always shown"},
                            "multi_select": {"type": "boolean"},
                        },
                        "required": ["question"],
                    },
                },
                "question": {"type": "string",
                             "description": "Single question (legacy shorthand)"},
                "header": {"type": "string"},
                "options": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["label"],
                    },
                },
                "allow_custom": {"type": "boolean"},
                "multi_select": {"type": "boolean"},
            },
        },
    },
}


# question_id -> {"future": asyncio.Future, "user": str, "created": float}
_ASK_PENDING: dict = {}


def _normalize_ask_options(raw) -> list:
    opts = []
    if not isinstance(raw, list):
        return opts
    for o in raw[:6]:
        if isinstance(o, dict):
            label = str(o.get("label") or o.get("value") or o.get("text")
                        or "").strip()
            desc = str(o.get("description") or "").strip()
        else:
            label, desc = str(o or "").strip(), ""
        if label:
            opts.append({"label": label[:200], "description": desc[:300]})
    # The user always wants concrete choices, even if the model forgot them.
    for label in ("Use your best judgment", "Show me the main options"):
        if len(opts) >= 2:
            break
        if all(o["label"] != label for o in opts):
            opts.append({"label": label, "description": ""})
    return opts


def _normalize_ask_question(o) -> dict | None:
    if not isinstance(o, dict):
        return None
    question = str(o.get("question") or o.get("prompt") or "").strip()
    if not question:
        return None
    return {
        "header": (str(o.get("header") or "").strip() or "Question")[:60],
        "question": question[:2000],
        "options": _normalize_ask_options(o.get("options")),
        "allow_custom": True,
        "multi_select": bool(o.get("multi_select", False)),
    }


def _normalize_ask_questions(args: dict) -> list:
    items = []
    raw = args.get("questions")
    if isinstance(raw, list):
        for o in raw[:8]:
            nq = _normalize_ask_question(o)
            if nq:
                items.append(nq)
    if not items:
        nq = _normalize_ask_question(args)
        if nq:
            items.append(nq)
    return items


def _ask_answer_text(questions: list, ans) -> str:
    answers = ans.get("answers") if isinstance(ans, dict) else None
    if not isinstance(answers, list):
        # legacy single-answer shape
        answers = [{"selected": (ans or {}).get("selected") or [],
                    "custom": (ans or {}).get("custom") or ""}]
    lines = []
    for i, qd in enumerate(questions):
        a = answers[i] if i < len(answers) and isinstance(answers[i], dict) else {}
        selected = a.get("selected") or []
        if not isinstance(selected, list):
            selected = [str(selected)]
        selected = [str(s).strip() for s in selected if str(s).strip()]
        custom = str(a.get("custom") or "").strip()
        bits = []
        if selected:
            bits.append("selected: " + ", ".join(selected))
        if custom:
            bits.append("own answer: " + custom)
        lines.append(f"Q{i + 1}: {qd['question']}\nA{i + 1}: "
                     + ("; ".join(bits) if bits else "(skipped)"))
    return "\n".join(lines)


def _ensure_terminal_sync():
    try:
        st = terminal.status()
        if (st.get("container") or {}).get("running"):
            return ""
        res = terminal.install()
        if not res.get("ok"):
            return str(res.get("error") or res.get("detail") or "install failed")
        return ""
    except Exception as e:
        return str(e)


def _terminal_timeout(args: dict) -> int:
    """Tool-facing timeout: default 120s, hard cap 600s."""
    try:
        value = int((args or {}).get("timeout_seconds") or 120)
    except (TypeError, ValueError):
        value = 120
    return max(5, min(value, 600))


def _terminal_text(out: dict) -> str:
    r = out.get("result") if isinstance(out, dict) else out
    if isinstance(r, str):
        return r[:_TOOL_RAW_CAP]
    if not isinstance(r, dict):
        return str(r)[:_TOOL_RAW_CAP]
    lines = []
    for item in (r.get("output") or []):
        if isinstance(item, str):
            lines.append(item)
        elif isinstance(item, dict):
            lines.append(str(item.get("data") or item.get("text") or ""))
    body = "".join(lines)
    code = r.get("exit_code")
    status = r.get("status")
    head = f"[exit {code}]" if code is not None else f"[{status}]"
    if status in (408, 504):
        head += " [timeout]"
    tail = "\n[output truncated]" if r.get("truncated") else ""
    return (head + "\n" + body + tail)[:_TOOL_RAW_CAP]


_BOARD_VERDICT_TOOL = {
    "type": "function",
    "function": {
        "name": "board_verdict",
        "description": (
            "Final review verdict for the card you are reviewing. Call this "
            "exactly once when your review is complete. PASS lands the card; "
            "FAIL blocks it with your findings so it can be retried. Inspect "
            "the actual change first (git diff/status or the changed files). "
            "Be strict: PASS only when the change matches the card and the "
            "prior reports, with no unaddressed correctness/security issue."),
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["pass", "fail"]},
                "text": {"type": "string",
                         "description": "Findings, evidence, and (for fail) the exact fixes needed"},
            },
            "required": ["verdict", "text"],
        },
    },
}


_KANBAN_TOOLS = [
    ({"type": "function", "function": {
        "name": "board_create",
        "description": (
            "Create Kanban board cards for delegated work. The Harness is the "
            "only actor that creates cards; the user cannot add cards by hand. "
            "Cards go to the selected board by default. Post an epic and/or "
            "subtasks here before dispatching. depends_on may reference earlier "
            "cards in this same call by 0-based index."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "contract": {"type": "string",
                         "description": "Optional shared contract for this board"},
            "dispatch": {"type": "boolean",
                         "description": "Opt in to auto-dispatch ready cards. "
                                        "Default false: ready cards are created "
                                        "in backlog and start no workers."},
            "cards": {"type": "array", "items": {"type": "object", "properties": {
                "title": {"type": "string"},
                "body": {"type": "string"},
                "priority": {"type": "integer", "minimum": 0, "maximum": 3},
                "model": {"type": "string"},
                "agent": {"type": "string",
                          "description": "Optional developer team role id"},
                "status": {"type": "string", "enum": ["backlog", "ready"]},
                "depends_on": {"type": "array", "items": {"type": "integer"}},
                "parent_id": {"type": "string"},
                "workspace_type": {"type": "string",
                                   "enum": ["scratch", "dir", "worktree"]},
                "workspace_path": {"type": "string"},
                "board_id": {"type": "string"},
            }, "required": ["title"]}},
        }, "required": ["cards"]}}}, "board_create"),
    ({"type": "function", "function": {
        "name": "board_contract",
        "description": (
            "Set or replace the shared Kanban contract for a board. The Harness "
            "owns the contract; the user cannot edit it by hand."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "text": {"type": "string"}}, "required": ["text"]}}}, "board_contract"),
    ({"type": "function", "function": {
        "name": "board_list",
        "description": ("List kanban cards with id, status, model, assignee and "
                        "deps for the selected board; pass board_id \"all\" to "
                        "span every board."),
        "parameters": {"type": "object", "properties": {
            "board_id": {"type": "string"}}}}}, "board_list"),
    ({"type": "function", "function": {
        "name": "board_list_boards",
        "description": ("List the owner's Kanban boards (id, name, card count, "
                        "current). Use before board work to pick a suitable "
                        "board or decide that a new one is needed."),
        "parameters": {"type": "object", "properties": {}}}}, "board_list_boards"),
    ({"type": "function", "function": {
        "name": "board_new",
        "description": ("Create a new Kanban board and select it by default. "
                        "Use when no existing board is suitable; cards remain "
                        "agent-authored. New boards start with Auto On."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "Short board name, e.g. project or area"},
            "select": {"type": "boolean",
                       "description": "Select the new board (default true)"}},
            "required": ["name"]}}}, "board_new"),
    ({"type": "function", "function": {
        "name": "board_update",
        "description": "Update a card's status/priority/model/title/body.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "status": {"type": "string"},
            "priority": {"type": "integer"}, "model": {"type": "string"},
            "agent": {"type": "string"},
            "workspace_type": {"type": "string",
                               "enum": ["scratch", "dir", "worktree"]},
            "workspace_path": {"type": "string"},
            "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["id"]}}}, "board_update"),
    ({"type": "function", "function": {
        "name": "board_dispatch",
        "description": "Dispatch a ready card to a sub-agent (honours spare slots).",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "model": {"type": "string"}},
            "required": ["id"]}}}, "board_dispatch"),
    ({"type": "function", "function": {
        "name": "board_decompose",
        "description": "Split an oversized or failing card into smaller subtasks.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"}, "mode": {"type": "string", "enum": ["parallel", "sequential"]}},
            "required": ["id"]}}}, "board_decompose"),
    ({"type": "function", "function": {
        "name": "board_retry", "description": "Requeue a blocked/failed card.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}}, "board_retry"),
    ({"type": "function", "function": {
        "name": "board_land", "description": "Approve a card in review and mark it done.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}}, "board_land"),
]


_SOFTWARE_TEAM_TOOL = {
    "type": "function",
    "function": {
        "name": "software_team",
        "description": (
            "Developer-only: start a staged software project on the selected "
            "Kanban board. Creates project-manager plan, developer "
            "implementation, qe verification, secops review, and "
            "project-manager acceptance cards (each depends on the previous), "
            "then starts the plan stage. Use for real feature/bug projects; "
            "not for quick questions."),
        "parameters": {"type": "object", "properties": {
            "goal": {"type": "string",
                     "description": "What to build/fix, including constraints"},
            "board_id": {"type": "string",
                         "description": "Board id; defaults to the selected board"},
            "auto": {"type": "boolean",
                     "description": "Enable the board auto-dispatcher so later stages continue (default true)"},
        }, "required": ["goal"]},
    },
}


_CHIEF_TOOLS = [
    ({"type": "function", "function": {
        "name": "chief_status",
        "description": (
            "Show the Chief of Staff operating picture: board health across "
            "projects, blocked/failed/stalled cards, running agents, memory "
            "health, and standing orders. Deterministic; no model call."),
        "parameters": {"type": "object", "properties": {}}}}, "chief_status"),
    ({"type": "function", "function": {
        "name": "chief_directive",
        "description": (
            "Record a standing directive or decision for the Chief of Staff. "
            "Kept in the private operating picture and steering guidance; it "
            "is not shared with workers."),
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "title": {"type": "string"}}, "required": ["text"]}}},
     "chief_directive"),
    ({"type": "function", "function": {
        "name": "chief_ask",
        "description": (
            "Queue an async decision for the principal. It appears in the "
            "Chief panel and notification inbox. If it expires unanswered and "
            "a default was given, the default is applied."),
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "default": {"type": "string"},
            "ttl": {"type": "number",
                    "description": "Seconds until expiry (default 86400)"}},
            "required": ["question"]}}}, "chief_ask"),
    ({"type": "function", "function": {
        "name": "chief_decisions",
        "description": "List pending async decisions for the Chief.",
        "parameters": {"type": "object", "properties": {}}}},
     "chief_decisions"),
]


_LEARNING_TOOLS = [
    ({"type": "function", "function": {
        "name": "learning_propose",
        "description": (
            "Derive candidate skills from successful board episodes. "
            "Candidates are staged, not installed."),
        "parameters": {"type": "object", "properties": {}}}},
     "learning_propose"),
    ({"type": "function", "function": {
        "name": "learning_list",
        "description": "List pending learned-skill candidates.",
        "parameters": {"type": "object", "properties": {}}}},
     "learning_list"),
    ({"type": "function", "function": {
        "name": "learning_promote",
        "description": (
            "Promote a learned-skill candidate after the structural gate. "
            "Installs it into the caller's skills."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "model_eval": {"type": "boolean",
                           "description": "Use the model-scored gate when a model is available"}},
            "required": ["id"]}}},
     "learning_promote"),
]


_BRAIN_TOOLS = [
    ({"type": "function", "function": {
        "name": "brain_sync",
        "description": (
            "Rebuild the derived Qdrant index from the file memory (needs an "
            "embedding model and a running Qdrant)."),
        "parameters": {"type": "object", "properties": {
            "collection": {"type": "string"}, "model": {"type": "string"},
            "limit": {"type": "integer"}}}}}, "brain_sync"),
    ({"type": "function", "function": {
        "name": "brain_import",
        "description": (
            "Import a legacy Qdrant collection's text into the file memory."),
        "parameters": {"type": "object", "properties": {
            "collection": {"type": "string"}, "model": {"type": "string"},
            "limit": {"type": "integer"}}, "required": ["collection"]}}},
     "brain_import"),
    ({"type": "function", "function": {
        "name": "brain_extract",
        "description": ("Run the background fact extractor now: turns recent "
                        "episodes into structured facts for the temporal "
                        "graph. Needs a chat model; budget-gated."),
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"}}}}}, "brain_extract"),
    ({"type": "function", "function": {
        "name": "brain_budget",
        "description": ("Set the daily token budget for the swarm (0 = "
                        "unlimited). Pass model to set a per-model cap."),
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"},
            "model": {"type": "string"}}, "required": ["limit"]}}},
     "brain_budget"),
]


_DOCS_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_list",
        "description": ("List this app's documentation. Use only for questions "
                        "about Llama RPC Farm itself: its pages, setup, config, "
                        "API, Harness, addons, or how to change this farm. Do "
                        "not use for upstream projects, model releases, general "
                        "programming, library docs, or news."),
        "parameters": {"type": "object", "properties": {}},
    },
}


_DOCS_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_search",
        "description": ("Search this app's documentation by keyword. Use only "
                        "for questions about Llama RPC Farm itself. Returns "
                        "matching slugs, lines, and snippets; call docs_read for "
                        "the full doc. Do NOT use for upstream llama.cpp, model "
                        "releases, general programming, library docs, or web "
                        "research; use web search/fetch or the relevant MCP "
                        "docs server for those."),
        "parameters": {"type": "object", "properties": {
            "q": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
            "required": ["q"]},
    },
}


_DOCS_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "docs_read",
        "description": ("Read a page of this app's documentation by slug, "
                        "optionally one section heading. Use only for Llama RPC "
                        "Farm itself; use docs_list/docs_search first if you do "
                        "not know the slug. Do not use for upstream projects, "
                        "model releases, or general programming."),
        "parameters": {"type": "object", "properties": {
            "slug": {"type": "string"},
            "section": {"type": "string"}},
            "required": ["slug"]},
    },
}


_PARALLEL_SAFE_TOOLS = {
    "read", "list_dir", "glob", "grep", "read_tool_output", "explain",
    "lsp_symbols", "lsp_workspace_symbols", "lsp_definition",
    "lsp_references", "lsp_hover", "lsp_diagnostics",
    "git_status", "git_diff", "git_branch_list",
    "vcs_status", "vcs_diff", "vcs_branch_list",
    "worktree_list", "list_snapshots", "project_context",
    "code_outline", "code_symbols", "code_references",
    "docs_list", "docs_read", "docs_search", "search_memory",
    "machine_list", "search_sessions", "skill_list",
    "mcp_list_resources", "mcp_read_resource", "mcp_list_prompts",
    "mcp_get_prompt", "mcp_server_instructions",
}


_SPILL_AT = 8000


# Safety ceiling for a tool's raw result. Big results are not cut to fit the
# context here: _spill_show stores the whole text and shows the model its head
# and tail plus an id for read_tool_output. (A 12 KB cut before the spill used
# to throw the rest away, so the "full output" was never full.)
_TOOL_RAW_CAP = 2_000_000


# read_tool_output slices are returned as asked (never spilled again), so
# bound one slice to keep the context sane.
_SPILL_SLICE_MAX = 60000


_SPILL_HEAD = 3000


_SPILL_TAIL = 2000


def _parallel_tools_ok(model, settings) -> bool:
    mode = str((settings or {}).get("parallel_tools") or "auto").strip().lower()
    if mode in ("off", "false", "0", "no"):
        return False
    if mode in ("on", "true", "1", "yes"):
        return True
    return str(model or "").startswith(("prov:", "ollama:"))


def _prompt_cache_mode(settings) -> str:
    mode = str((settings or {}).get("prompt_cache") or "auto").strip().lower()
    return mode if mode in ("auto", "on", "off") else "auto"


def _openai_host(base: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(base or "")).hostname or "").lower()
        return host == "openai.com" or host.endswith(".openai.com")
    except Exception:
        return False


def _strict_tools_enabled(settings) -> bool:
    return _setting_bool((settings or {}).get("strict_tools"))


def _strict_tools(tools) -> list:
    """Mark only strictly-compatible OpenAI tool schemas as strict.

    OpenAI strict mode requires every property to be required plus
    additionalProperties:false. Tools with optional args are left untouched
    so we never force optional parameters to be present.
    """
    out = []
    for t in (tools or []):
        if not isinstance(t, dict):
            out.append(t)
            continue
        fn = t.get("function") or {}
        params = fn.get("parameters")
        ok = False
        if isinstance(params, dict) and params.get("type") == "object":
            props = params.get("properties") or {}
            req = params.get("required") or []
            if isinstance(props, dict) and set(req) == set(props.keys()):
                p2 = dict(params)
                p2["additionalProperties"] = False
                fn2 = dict(fn)
                fn2["parameters"] = p2
                fn2["strict"] = True
                t2 = dict(t)
                t2["function"] = fn2
                out.append(t2)
                ok = True
        if not ok:
            out.append(t)
    return out


def _safe_part(v) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(v or ""))[:80] or "x"


def _spill_tool_output(owner, chat_id, name, text) -> dict:
    text = str(text or "")
    try:
        d = os.path.join(runtime_paths.data_dir(), "config", "assistant",
                         "tool-outputs", _safe_part(owner))
        os.makedirs(d, exist_ok=True)
        sid = uuid.uuid4().hex
        with open(os.path.join(d, sid + ".log"), "w", encoding="utf-8") as f:
            f.write(f"# {name} output\n# chat: {chat_id}\n# chars: {len(text)}\n\n")
            f.write(text)
        return {"id": sid, "chars": len(text)}
    except Exception:  # noqa: BLE001
        return {}


def _spill_show(owner, chat_id, name, text):
    text = str(text or "")
    # A read_tool_output slice is already bounded (_SPILL_SLICE_MAX):
    # spilling it again would hide all but its head and tail.
    if len(text) <= _SPILL_AT or name == "read_tool_output":
        return text, {}
    meta = _spill_tool_output(owner, chat_id, name, text)
    if not meta:
        return text[:12000], {}
    cut = len(text) - _SPILL_HEAD - _SPILL_TAIL
    shown = (text[:_SPILL_HEAD]
             + f"\n… [{cut} chars omitted; full output id={meta['id']} "
               f"({meta['chars']} chars). Call read_tool_output with this id "
               "to page through it.] …\n"
             + text[-_SPILL_TAIL:])
    return shown, meta


def _read_spill(owner, args) -> str:
    sid = re.sub(r"[^a-f0-9]", "", str(args.get("id") or ""))[:64]
    if not sid:
        return "[error] read_tool_output requires an id"
    path = os.path.join(runtime_paths.data_dir(), "config", "assistant",
                        "tool-outputs", _safe_part(owner), sid + ".log")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return "[error] tool output not found or expired"
    try:
        off = max(0, int(args.get("offset") or 0))
        lim = max(1, min(_SPILL_SLICE_MAX, int(args.get("limit") or 20000)))
    except (TypeError, ValueError):
        off, lim = 0, 20000
    chunk = text[off:off + lim]
    if off + len(chunk) < len(text):
        chunk += (f"\n…[{len(text) - off - len(chunk)} more chars; "
                  f"offset={off + len(chunk)}]")
    return chunk


def _mcp_result_text(result) -> str:
    if result is None:
        return "[no result]"
    content = getattr(result, "content", None)
    if content is None and isinstance(result, dict):
        content = result.get("content")
    if content is None:
        try:
            return json.dumps(result, default=str)[:_TOOL_RAW_CAP]
        except Exception:
            return str(result)[:_TOOL_RAW_CAP]
    parts = []
    for item in content:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
        else:
            try:
                parts.append(json.dumps(item, default=str))
            except Exception:
                parts.append(str(item))
    return "\n".join(parts)[:_TOOL_RAW_CAP]


async def _desktop_zip_tree(owner: str, path: str) -> bytes:
    if not companion_harness.connected(owner):
        raise ValueError("desktop harness is not connected")
    start = str(path or "").strip()
    if not start:
        raise ValueError("path is required")
    stack, files, dirs = [start], [], 0
    while stack and len(files) < 500 and dirs < 200:
        cur = stack.pop()
        dirs += 1
        res = await companion_harness.enqueue_job(
            owner, {"kind": "fs", "op": "list_dir",
                    "args": {"path": cur, "limit": 5000}}, 60)
        if not res.get("ok"):
            raise ValueError(str(res.get("error") or "desktop list failed"))
        data = res.get("data") or {}
        for e in (data.get("entries") or []):
            p = str(e.get("path") or "")
            if not p:
                continue
            low = p.replace("\\", "/")
            if any(seg in low.split("/") for seg in
                   (".git", ".hg", ".svn", "node_modules", "__pycache__")):
                continue
            if e.get("type") == "dir":
                stack.append(p)
            elif e.get("type") == "file":
                files.append(p)
    if not files:
        raise ValueError("no files found at that path")
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(0, len(files), 200):
            batch = files[i:i + 200]
            res = await companion_harness.enqueue_job(
                owner, {"kind": "fs", "op": "read_many",
                        "args": {"paths": batch}}, 120)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "desktop read failed"))
            for f in ((res.get("data") or {}).get("files") or []):
                fp = str(f.get("path") or "")
                if not fp:
                    continue
                try:
                    raw = base64.b64decode(str(f.get("data") or ""))
                except Exception:
                    continue
                zf.writestr(fp.replace("\\", "/"), raw)
    return buf.getvalue()


def _is_model_retryable(msg: str) -> bool:
    return model_retry.is_retryable(msg)


def _invalid_tool_args_nudge(name: str, err: str) -> str:
    return ("[retry] `" + name + "` was not executed because its arguments were "
            "not valid JSON (" + str(err)[:300] + "). Call `" + name + "` again "
            "with one compact, valid JSON object and no code fences or trailing "
            "text. Keep every string short and single-line.")


def _tool_args_retryable(name: str, result: str) -> bool:
    msg = str(result or "").lower()
    if not msg.startswith("[error]"):
        return False
    if name == "automation_create":
        # Environment/permission failures will not be fixed by reformatting.
        return not any(x in msg for x in (
            "connect a companion", "offline", "permission", "not found",
            "unauthorized", "no chat model"))
    if name in ("run_terminal", "read", "list_dir", "glob", "grep",
                "write", "edit", "patch"):
        return any(x in msg for x in (
            "harness failed", "harness timed out", "timed out",
            "not connected", "offline", "connection reset", "broken pipe",
            "did not answer", "queue is full"))
    return False


def _tool_failed(result: str) -> bool:
    msg = str(result or "").strip()
    low = msg.lower()
    if msg.startswith("[error]"):
        return True
    if msg.startswith("[exit ") and not msg.startswith("[exit 0]"):
        return True
    return "traceback (most recent call last)" in low


def _tool_failure_nudge(name: str, result: str) -> str:
    return ("[retry] `" + name + "` failed: " + str(result or "")[:700] +
            "\nStop and re-check before retrying: re-read the user's request, "
            "confirm the selected machine/backend, and double-check the path, "
            "command, and arguments. Then make a corrected call. Do not repeat "
            "the identical call; if the same cause persists, switch backend/path "
            "or use ask_user instead of looping.")


def _tool_args_retry_nudge(name: str, result: str) -> str:
    if name == "automation_create":
        return ("[retry] `automation_create` was rejected: " +
                str(result or "")[:700] + "\nCall it again now with a valid "
                "single JSON object. Include name, trigger_type "
                "(cron|once|event), kind (task|heartbeat), and target "
                "(sandbox|companion|agent). For sandbox/companion include a "
                "command; for agent include prompt and model. Use short "
                "single-line strings. If required user details are missing, "
                "use ask_user instead of guessing.")
    if name in ("run_terminal", "read", "list_dir", "glob", "grep",
                "write", "edit", "patch"):
        return ("[retry] `" + name + "` failed transiently: " +
                str(result or "")[:500] + "\nThe companion may be reconnecting. "
                "Wait for the harness, then retry this step once. If it is still "
                "offline, switch backend with machine_select or report the step "
                "as blocked; do not mark it completed.")
    return ("[retry] `" + name + "` failed with an argument/format error: " +
            str(result or "")[:500] + " Fix only the arguments and retry once.")


def _model_retry_nudge(msg: str) -> str:
    m = str(msg).lower()
    if any(s in m for s in ("parse tool call", "parse_error", "invalid string",
                            "failed to parse")):
        return ("[retry] Your previous response was rejected: a tool call's "
                "arguments were not valid JSON. This is usually caused by "
                "large multi-line shell commands or heredocs with quotes. "
                "Retry now with small tool arguments: no big heredocs, write "
                "files in short chunks or with a compact script, and split "
                "the task if needed.")
    return ("[retry] The model call failed transiently. Retry the same step; "
            "if the task is large, split it into smaller steps and keep tool "
            "arguments short.")


def _agent_fallback_result(agent: dict, note: str = "") -> str:
    """Never finish an agent with an empty report: summarize what it did."""
    parts = []
    if note:
        parts.append(note)
    todos = [t for t in (agent.get("todos") or []) if isinstance(t, dict)]
    if todos:
        parts.append("Todo status:\n" + "\n".join(
            f"- [{t.get('status') or 'pending'}] {t.get('content') or ''}"
            for t in todos[-10:]))
    results = [s for s in (agent.get("steps") or [])
               if isinstance(s, dict) and s.get("kind") == "tool_result"]
    if results:
        last = results[-1]
        parts.append(f"Last tool output ({last.get('name') or 'tool'}):\n"
                     + str(last.get("text") or "")[:1800])
    if not parts:
        parts.append("Task completed, but the agent returned no final text.")
    return "\n\n".join(parts)


def _agent_report(a: dict) -> str:
    st = a.get("status")
    head = f"[{a.get('id')}] {a.get('name')} ({a.get('model')}) — {st}"
    if st == "error":
        return head + "\nERROR: " + (a.get("error") or "")[:4000]
    if st != "done":
        return head + "\n(still running)"
    parts = [head]
    for key, label in (("summary", "Summary"),
                       ("reasoning", "Reasoning"),
                       ("questions", "Questions"),
                       ("next_steps", "Next steps")):
        v = a.get(key)
        if v:
            parts.append(label + ":\n" + str(v)[:4000])
    usage = a.get("usage")
    if isinstance(usage, dict) and usage:
        parts.append("Usage: " + ", ".join(
            f"{k}={v}" for k, v in usage.items()))
    parts.append("Full report:\n" + ((a.get("result") or "(no result)")[:12000]))
    return "\n\n".join(parts)


def _parse_agent_report(text: str) -> dict:
    """Extract Summary/Findings/Questions/Next steps from a
    sub-agent final message so the parent can act on it."""
    import json as _json
    t = str(text or "")
    m = re.search(r"```json\s*(\{.*?\})\s*```", t, re.S)
    if m:
        try:
            d = _json.loads(m.group(1))
            if isinstance(d, dict):
                out = {k: d.get(k) for k in (
                    "summary", "reasoning", "questions", "next_steps"
                ) if d.get(k)}
                if out:
                    return out
        except Exception:
            pass
    def section(*names):
        for name in names:
            mm = re.search(
                r"(?im)^\s*#{1,6}\s*" + name +
                r"\s*:?\s*\n(.*?)(?=\n\s*#{1,6}\s|\Z)", t, re.S)
            if mm and mm.group(1).strip():
                return mm.group(1).strip()[:4000]
        return ""
    out = {}
    for key, names in (("summary", ("summary", "overview")),
                       ("reasoning", ("reasoning", "why", "analysis")),
                       ("questions", ("questions", "open questions")),
                       ("next_steps", ("next steps", "next",
                                       "follow-up", "follow ups"))):
        v = section(*names)
        if v:
            out[key] = v
    if not out.get("summary"):
        first = next((ln.strip() for ln in t.splitlines()
                      if ln.strip()), "")
        if first:
            out["summary"] = first[:1000]
    return out


_CONTINUE_WINDOW = 3600.0


_CONTINUE_MAX = 3


_CONTINUE_HISTORY: dict = {}


def _auto_continue_allowed(chat_id: str) -> bool:
    now = time.time()
    hist = [x for x in (_CONTINUE_HISTORY.get(chat_id) or [])
            if now - x < _CONTINUE_WINDOW]
    _CONTINUE_HISTORY[chat_id] = hist
    if len(hist) >= _CONTINUE_MAX:
        return False
    hist.append(now)
    return True


def _continue_prompt(a: dict) -> str:
    name = str(a.get("name") or a.get("id") or "sub-agent")
    parts = [f"[continue] Sub-agent {name} finished."]
    for key, label in (("summary", "Summary"),
                       ("questions", "Questions"),
                       ("next_steps", "Next steps")):
        v = a.get(key)
        if v:
            parts.append(f"{label}: {str(v)[:1500]}")
    parts.append("Continue the task using these next steps; ask the "
                 "user only if a question truly blocks progress.")
    return "\n\n".join(parts)


def _board_nudge(agent: dict) -> str:
    return (
        "[coordination] You have not posted a plan to the shared run board. "
        f"Board: {agent.get('board_dir')}. Before editing, call `board_post` "
        "with type=\"plan\" containing your scope, owned files, and interface "
        "assumptions. Also call `board_read` with include_contract=true to see "
        "the contract and other agents' plans.")


def _agent_system_prompt(agent: dict, ctx: dict, c) -> str:
    parts = [
        "You are a sub-agent of the Llama RPC Farm assistant. Work on ONE "
        "delegated task and return a concise report to the parent agent. You "
        "never talk to the user and never ask questions. Use only the tools "
        "provided. Keep the final answer information-dense: findings, code, "
        "file paths, decisions, and exactly what the parent needs. If you are "
        "blocked, say precisely what is missing.",
        "End your final message with these headings (omit any that are "
        "empty): `## Summary` (1-3 sentences), `## Findings` (evidence, "
        "paths, decisions), `## Questions` (what the parent must decide or "
        "ask the user), `## Next steps` (concrete follow-ups so the parent "
        "can continue).",
        "Delegated task:\n" + (agent.get("task") or ""),
        "For multi-step work, create and update your own todo list with "
        "`update_todos` (3-8 concrete steps for THIS delegated task, one "
        "in_progress at a time). Do not use a generic project template.",
        "Resource discipline: prefer targeted tests/checks over the full test "
        "suite or a full build unless the parent explicitly requires a release "
        "gate. Prefix heavy commands with `nice -n 10` and a hard `timeout`; do "
        "not launch background servers, large downloads, stress tests, or "
        "several heavy jobs at once. Leave CPU/RAM/disk headroom for the Farm "
        "UI and main chat. If a command runs >5 minutes or fails twice, stop "
        "and report the blocker instead of retrying forever.",
    ]
    if agent.get("board_dir"):
        parts.append(
            f"Shared run board: {agent['board_dir']}. Read it first with "
            "`board_read` include_contract=true, then post a `plan` with "
            "`board_post` (scope, owned files, interface assumptions) BEFORE "
            "editing. Post progress/blocked/done. Propose contract changes as "
            "`proposal`; only the orchestrator applies them. Do not edit files "
            "outside your agreed scope.")
    _agent_shell = ("farm" if ctx.get("farm_native") else
                    "companion" if _native_shell(ctx) == "companion" else "")
    if _agent_shell or (c.terminal_enabled and ctx.get("terminal_installed")):
        where = {"farm": "the farm host (native shell, the farm service user)",
                 "companion": "the user's companion machine (native shell)"}.get(
                     _agent_shell, "the user's Open Terminal sandbox")
        parts.append(
            "You have run_terminal on " + where + ". Use it for real "
            "execution and install missing tools if needed. Keep tool-call "
            "arguments small: avoid huge multi-line heredocs (their quotes "
            "can break JSON); write files in short chunks or with a compact "
            "script, and split large tasks. Files the parent may need should "
            "be written under artifacts/; report their paths.")
    if c.collection and c.embedding_model:
        parts.append("You may use search_memory for stored context.")
    return "\n\n".join(parts)


def _acp_images(images) -> list:
    """Convert data-URL / raw base64 images to ACP image content blocks."""
    out = []
    for im in images or []:
        s = str(im or "")
        m = re.match(r"^data:([^;]+);base64,(.+)$", s, re.S)
        if m:
            out.append({"mimeType": m.group(1), "data": m.group(2)})
        elif s and not s.startswith(("http://", "https://")):
            # Assume raw base64 PNG when a bare payload is supplied.
            out.append({"mimeType": "image/png", "data": s})
    return out


def _parse_harness_model(model_id: str) -> tuple:
    """Split ``harness:<backend>[:<model>]`` into (backend, model)."""
    parts = str(model_id or "").split(":", 2)
    if len(parts) >= 2 and parts[0] == "harness" and parts[1]:
        return parts[1], (parts[2] if len(parts) > 2 else "")
    return "", ""


async def _handle_agent_bus_tool(tool, args, *, owner: str,
                                 agent: dict | None = None,
                                 scope: str = "", from_name: str = "") -> str:
    """Shared agent-to-agent coordination bus (message_agents / read)."""
    owner = str(owner or "")
    if agent is not None:
        scope = assistant_agents.scope_of(agent)
        from_id = str(agent.get("id") or "")
        from_name = str(agent.get("name") or from_id)
    else:
        from_id = "orchestrator"
        from_name = from_name or "orchestrator"
    if tool == "read_agent_messages":
        try:
            msgs = (assistant_agents.drain_messages(agent) if agent is not None
                    else assistant_agents.drain_orchestrator(owner, scope))
        except Exception as e:  # noqa: BLE001
            return f"[error] {e}"
        if not msgs:
            return "No new messages."
        return assistant_agents.format_messages(msgs)
    if tool == "message_agents":
        to = str(args.get("to") or "*").strip() or "*"
        text = str(args.get("text") or "")
        try:
            m = assistant_agents.send_message(
                owner, scope, from_id, to, text, from_name=from_name)
        except ValueError as e:
            return f"[error] {e}"
        except Exception as e:  # noqa: BLE001
            return f"[error] {e}"
        return f"Message sent to {to} (seq {m.get('seq')})."
    return f"[error] unknown agent bus tool: {tool}"


# Soft "keep going" nudges. The turn is never hard-stopped by a round count;
# instead, once the soft threshold is reached the loop injects one of these as
# a user message — light first, then more firmly — and keeps working. A plain
# user "keep going" was enough to resume stalled work, so automate that.
_ROUND_NUDGES = (
    "You've done a lot of work already. If the task isn't finished, continue "
    "with the next concrete step — don't stop early or just summarise.",
    "You are not done yet. Keep using tools and finish the actual work, then "
    "verify it. Don't wrap up while the task is incomplete.",
    "Do NOT stop. Continue until the task is fully done and verified. If you "
    "are genuinely blocked, state the blocker instead of ending the turn.",
)


def _round_nudge(level: int) -> str:
    return _ROUND_NUDGES[min(max(0, int(level)), len(_ROUND_NUDGES) - 1)]


_PREMATURE_STOP_RE = re.compile(
    r"\b(let me|let'?s|i'?ll|i will|i'?m going to|i am going to|"
    r"now (?:i|i'?ll|we|the|let)|"
    r"next[,:]?\s*(?:i|i'?ll|the|we)|"
    r"going to (?:check|verify|look|read|run|inspect|fix|update|add|write|"
    r"create|apply|search|grep|edit)|"
    r"about to (?:check|verify|read|run|inspect|look)|"
    r"remaining[: ]|next steps?[: ]|still need|to finish[: ]|after that,? )",
    re.I)


_GERUND_STOP_RE = re.compile(
    r"(?:^|[.!?:]\s+)(?:checking|verifying|reading|looking|inspecting|"
    r"searching|running|examining|reviewing|updating|adding|writing|fixing|"
    r"applying|confirming|testing|scanning|validating|wiring|editing|"
    r"opening|listing|grepping)\b",
    re.I)


def _looks_like_premature_stop(text: str) -> bool:
    """True when a no-tool-call reply is really an 'I'm about to act' note.

    A model that narrates the next step ("Let me verify…", "Now the badge
    style…", "Next I'll…") without actually calling a tool otherwise ends the
    turn mid-task. Such a reply is a continuation cue, not a final answer.
    """
    t = str(text or "").strip()
    if not t or len(t) > 600:
        return False
    low = t.lower()
    # Genuine hand-backs / questions to the user are real endings.
    if ("let me know" in low or "would you like" in low
            or "shall i" in low or t.rstrip().endswith("?")):
        return False
    # A structured multi-paragraph answer is a real final, not a cue.
    if t.count("\n") >= 3 and len(t) > 300:
        return False
    # A short reply that opens with "Now ..." is almost always mid-plan.
    if low.startswith("now ") and len(t) < 400:
        return True
    return bool(_PREMATURE_STOP_RE.search(t) or _GERUND_STOP_RE.search(t))


_COMPLETION_RE = re.compile(
    r"\b(done|complete|completed|finished|implemented|verified|passing|"
    r"tests? pass|all set|summary|ready to|that'?s it|wrapped up|solved)\b",
    re.I)


def _short_unfinished(text: str) -> bool:
    """A short no-tool reply after tool work with NO completion signal.

    Catches bare status/plan lines like "Router is mounted. Final check on
    the helpers…" that don't contain "let me"/"now" and so would otherwise
    end a turn mid-task. A reply that says done/verified/finished is a real
    ending and is never treated as unfinished.
    """
    t = str(text or "").strip()
    if not t or len(t) > 350:
        return False
    low = t.lower()
    if ("let me know" in low or "would you like" in low
            or t.rstrip().endswith("?")):
        return False
    if t.count("\n") >= 3 and len(t) > 200:
        return False
    return not _COMPLETION_RE.search(t)


def _dynamic_round_budget(model: str, task: str) -> int:
    """Round count at which the Harness *nudges* the model to keep going.

    This is a soft trigger, not a hard cap: reaching it injects an escalating
    "keep going" message and the turn continues. Sized by the model's per-slot
    context and task size.
    """
    try:
        ctx = int(assistant_agents.context_per_slot(model) or 8192)
    except Exception:
        ctx = 8192
    base = 12 + min(80, max(0, ctx) // 1024)
    base += min(60, len(str(task or "")) // 300)
    return max(12, min(160, base))


_FILE_WRITE_TOOL_NAMES = {
    "write", "edit", "patch", "apply_patch", "write_bin",
    "worktree_create", "vcs_commit", "git_commit",
}


def _agent_changed_files(agent: dict, card: dict) -> list:
    """Heuristic: did this card change any files? Used to decide whether the
    final review agent must run. Explicit tool writes (or card-declared files)
    count; read-only research/planning cards do not."""
    files = [str(x).strip() for x in (card.get("files") or [])
             if str(x).strip()]
    if files:
        return files[:200]
    for s in (agent.get("steps") or []):
        if not isinstance(s, dict) or s.get("kind") != "tool_call":
            continue
        if str(s.get("name") or "") in _FILE_WRITE_TOOL_NAMES:
            return ["(workspace diff — see review findings)"]
    return []


def _convo_with_tools(msgs):
    """Rebuild prior assistant turns in proper order for the model.

    Stored assistant turns keep their final text in `content`; the ordered
    `segments` hold the real sequence (text, tool calls, tool results, ...).
    Sent as plain `content`, the model saw no evidence it had searched and
    confabulated ("I didn't actually search"). Reconstruct each such turn as
    the canonical sequence — assistant(content=tool_calls) -> tool(results) ->
    assistant(text) — preserving order. Reasoning segments are skipped on
    purpose: prior thinking is display-only (replaying it loops/confuses the
    model and wastes context); the model needs the tool RESULTS.
    """
    out = []
    idx = 0
    for m in (msgs or []):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            out.append(m)
            continue
        segs = [s for s in (m.get("segments") or []) if isinstance(s, dict)]
        has_tool_seg = any(s.get("type") == "tool" for s in segs)
        legacy = m.get("tools")
        if not has_tool_seg and not legacy:
            out.append(m)
            continue
        if not segs:
            # legacy tools-only message: no order info, append a summary.
            lines = []
            for t in (legacy or [])[:12]:
                if not isinstance(t, dict):
                    continue
                outp = str(t.get("output") or "")
                if len(outp) > 1000:
                    outp = outp[:1000] + " …"
                lines.append(f"- {t.get('name') or 'tool'}"
                             f"({t.get('args') or ''}) => {outp}")
            if lines:
                m = dict(m)
                m["content"] = (str(m.get("content") or "")
                                + "\n\n[tool results from this turn]\n"
                                + "\n".join(lines))
            out.append(m)
            continue

        idx += 1
        call_no = [0]
        pending = []      # tool entries awaiting their tool message
        buf = []          # text pending for the next assistant message
        text_seen = [False]

        def flush():
            if not pending:
                return
            tc = []
            for t in pending:
                call_no[0] += 1
                cid = f"call_{idx}_{call_no[0]}"
                t["_cid"] = cid
                tc.append({"id": cid, "type": "function",
                           "function": {"name": t["_name"],
                                        "arguments": t["_args"]}})
            content = "".join(buf).strip()
            buf.clear()
            out.append({"role": "assistant", "content": content,
                        "tool_calls": tc})
            for t in pending:
                out.append({"role": "tool", "tool_call_id": t["_cid"],
                            "name": t["_name"], "content": t["_out"]})
            pending.clear()

        for s in segs:
            typ = s.get("type")
            if typ == "reasoning":
                continue
            if typ == "text":
                text_seen[0] = True
                if pending:
                    flush()           # the tool block precedes this text
                buf.append(str(s.get("text") or ""))
            elif typ == "tool":
                outp = str(s.get("output") or "")
                if len(outp) > 1000:
                    outp = outp[:1000] + " …"
                pending.append({"_name": str(s.get("name") or "tool"),
                                "_args": str(s.get("args") or "{}") or "{}",
                                "_out": outp})
        flush()
        tail = "".join(buf).strip()
        if tail:
            out.append({"role": "assistant", "content": tail})
        elif not text_seen[0]:
            c = str(m.get("content") or "").strip()
            if c:
                out.append({"role": "assistant", "content": c})
    return out


def _turn_path(owner: str, chat_id: str) -> str:
    base = os.path.normpath(os.path.join(runtime_paths.data_dir(), "config", "assistant", "turns"))
    path = os.path.normpath(os.path.join(base, _safe_part(owner), _safe_part(chat_id) + ".json"))
    if not path.startswith(base + os.sep):
        raise ValueError("turn path outside the turns folder")
    return path


def _journal_turn(owner: str, chat_id: str, model: str, convo,
                  status: str, final: str = "") -> None:
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return
    try:
        rows = []
        for m in (convo or []):
            if not isinstance(m, dict):
                continue
            row = {k: m.get(k) for k in
                   ("role", "content", "tool_calls", "tool_call_id")
                   if m.get(k) is not None}
            rows.append(row)
        rows = rows[-600:]
        path = _turn_path(owner, chat_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"owner": owner, "chat_id": chat_id,
                       "model": str(model or ""), "status": status,
                       "updated": time.time(),
                       "final": str(final or "")[:200000],
                       "convo": rows}, f)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _load_turn(owner: str, chat_id: str) -> dict:
    try:
        with open(_turn_path(owner, chat_id), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


_ACP_SESSIONS: dict = {}


def _sse(obj) -> str:
    return "data: " + json.dumps(obj) + "\n\n"


def _backend_refusal_text(backend_id: str, res: dict) -> str:
    code = str((res or {}).get("code") or "backend_unavailable")
    hints = {
        "backend_not_granted": "this account is not granted this harness",
        "backend_unavailable": "no machine is offering this harness",
        "harness_offline": "the machine that hosts it is offline",
        "backend_auth_required": "sign in to the harness on its host",
        "capability_missing": "the harness lacks a required capability",
    }
    return ("Cloud harness '%s' cannot start: %s (%s). If the hosting machine's "
            "companion is offline, reconnect it and retry."
            % (backend_id, hints.get(code, code), code))


_LOCAL_ACP: dict = {}


_ACTIVE_CHAT_TURNS: dict = {}


_LOCAL_ACP_TTL = 7200.0


_LOCAL_ACP_MAX = 8


async def _local_acp_close(entry) -> None:
    try:
        tr = entry.get("transport") if isinstance(entry, dict) else entry
        if tr is not None:
            await tr.close()
    except Exception:
        pass


async def _local_acp_evict(keep=None) -> None:
    now = time.time()
    for k, v in list(_LOCAL_ACP.items()):
        if k == keep:
            continue
        if now - float(v.get("used") or 0) > _LOCAL_ACP_TTL:
            await _local_acp_close(v)
            _LOCAL_ACP.pop(k, None)
    extra = len(_LOCAL_ACP) - _LOCAL_ACP_MAX
    if extra > 0:
        order = sorted(_LOCAL_ACP.items(),
                       key=lambda kv: float(kv[1].get("used") or 0))
        for k, v in order:
            if extra <= 0:
                break
            if k == keep:
                continue
            await _local_acp_close(v)
            _LOCAL_ACP.pop(k, None)
            extra -= 1


async def close_local_acp() -> None:
    for v in list(_LOCAL_ACP.values()):
        await _local_acp_close(v)
    _LOCAL_ACP.clear()


def _recent_transcript(messages, *, limit=40, max_chars=16000) -> str:
    """Compact prior-chat transcript used when a fresh ACP session starts.

    The adapter keeps its own conversation for a live session, so this is only
    prepended to the first prompt after a new session (farm restart, lost
    session) so Claude does not lose the chat context.
    """
    msgs = list(messages or [])
    prior = msgs[:-1][-limit:] if msgs else []
    lines, budget = [], max_chars
    for m in prior:
        role = getattr(m, "role", "") or ""
        content = str(getattr(m, "content", "") or "").strip()
        if not content:
            continue
        if len(content) > 4000:
            content = content[:4000] + " …"
        line = f"{role}: {content}"
        if budget - len(line) < 0:
            break
        budget -= len(line)
        lines.append(line)
    if not lines:
        return ""
    return ("Earlier conversation in this chat (for context; the user's new "
            "message follows):\n" + "\n".join(lines) + "\n\n")


def _farm_delegation_policy() -> str:
    """Steer an external harness to the farm's own orchestration surfaces."""
    return (
        "Farm delegation policy (use the FARM tools, not your built-in "
        "equivalents, for any work on this farm):\n"
        "- Before coding in a repo, read AGENTS.md and CLAUDE.md at the root "
        "(and nearest parent). If they conflict, AGENTS.md wins for farm rules; "
        "do not rewrite either unless asked.\n"
        "- Sub-agents: farm_spawn_agent / farm_wait_agent / farm_agent_status. "
        "They appear in the farm Agents tab and mirror to Kanban cards. Do NOT "
        "use your built-in Agent/subagent tool for farm work.\n"
        "- Kanban: farm_board_list / farm_board_new / farm_board_create / "
        "farm_board_cards / farm_board_update.\n"
        "- Scheduled/background: farm_automation_list / farm_automation_create / "
        "farm_automation_run / farm_automation_toggle / farm_automation_delete. "
        "Do NOT use CronCreate, CronList, ScheduleWakeup, /loop, or /schedule.\n"
        "- Machines: farm_machine_list / farm_machine_select, and "
        "farm_companion_* to read/run on the selected companion.\n"
        "- Questions: farm_ask_user. Never ask the user a question in prose; "
        "call farm_ask_user with concrete options and wait for the answer.\n\n")


def _farm_skills_context(request, *, budget=24000) -> str:
    """The farm's own Skills library as context for an external harness.

    Claude Code only knows its own skills; this injects the granted farm
    Skills (name, description, body) so the agent can follow them.
    """
    try:
        allow = skills_host.allowed_for_request(request)
    except Exception:
        allow = None
    try:
        metas = skills.list_skills()
    except Exception:
        metas = []
    parts, used = [], 0
    for meta in metas:
        slug = str(meta.get("slug") or "")
        if not slug:
            continue
        if allow is not None and slug not in allow:
            continue
        try:
            full = skills.get_skill(slug) or {}
        except Exception:
            full = {}
        name = str(meta.get("name") or slug)
        desc = str(meta.get("description") or "").strip()
        content = str(full.get("content") or "").strip()
        block = f"### {name} [{slug}]\n{desc}\n{content}"
        if used + len(block) > budget:
            short = f"### {name} [{slug}]\n{desc}"
            if used + len(short) > budget:
                break
            parts.append(short)
            used += len(short)
            continue
        parts.append(block)
        used += len(block)
    if not parts:
        return ""
    return ("Farm Skills available to you (the farm's own Skills library; use "
            "their instructions when relevant):\n" + "\n\n".join(parts)
            + "\n\n")
