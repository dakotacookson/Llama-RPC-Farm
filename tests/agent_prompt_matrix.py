#!/usr/bin/env python3
"""Reusable Harness/agent capability matrix.

Runs deterministic capability checks over the farm MCP + assistant API, then
two chat turns (Claude Code harness and Ollama Cloud) with the same simple
prompt. Non-interactive clients cannot answer ask_user, so that case is checked
in the GUI/TUI list from tests/agent_prompts.json.

Usage:
    FARM_KEY=... .venv/bin/python tests/agent_prompt_matrix.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import ssl
import sys
import tempfile
import time
import uuid

import httpx
from mcp import ClientSession
try:  # mcp 2.x
    from mcp.client.streamable_http import streamable_http_client as streamablehttp_client
except ImportError:  # mcp 1.x
    from mcp.client.streamable_http import streamablehttp_client

BASE = os.environ.get("FARM_URL", "https://127.0.0.1:8199")
KEY = os.environ.get("FARM_KEY") or (
    open("/tmp/lrf_key.txt").read().strip()
    if os.path.exists("/tmp/lrf_key.txt") else "")
HEADERS = {"Authorization": "Bearer " + KEY}
RESULTS: list[dict] = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:2000]})
    print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:300]) if detail else ""))


def _factory(headers=None, timeout=None, auth=None):
    return httpx.AsyncClient(headers=headers, timeout=timeout, verify=False)


def _client() -> httpx.Client:
    return httpx.Client(base_url=BASE, headers=HEADERS, verify=False, timeout=60)


async def mcp_call(s: ClientSession, name: str, args: dict) -> str:
    res = await s.call_tool(name, args)
    return "".join(getattr(c, "text", "") for c in getattr(res, "content", [])
                   if getattr(c, "text", None))


def chat_turn(prompt: str, backend: str, model: str, harness_model: str = "",
              tools: bool = True, harness_id: str = "") -> tuple[bool, str]:
    body = {
        "model": model,
        "capability": "chat",
        "backend": backend,
        "harness_model": harness_model,
        "harness_id": harness_id,
        "tools_enabled": tools,
        "messages": [{"role": "user", "content": prompt}],
        "chat_id": "",
    }
    final, err = "", ""
    try:
        with _client() as c:
            with c.stream("POST", "/api/assistant/chat", json=body,
                          timeout=180.0) as r:
                if r.status_code >= 400:
                    return False, f"HTTP {r.status_code}: {r.read()[:300]!r}"
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    if ev.get("error"):
                        err = str(ev["error"])
                    if ev.get("final"):
                        final = str(ev["final"])
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    if err:
        return False, err
    return bool(final), final


def ask_user_turn(backend: str, model: str) -> tuple[bool, str]:
    prompt = ("Use the ask_user tool to ask me exactly one question: which "
              "color do I prefer? Wait for my answer, then reply with the "
              "color I chose and nothing else.")
    body = {
        "model": model, "capability": "chat", "backend": backend,
        "tools_enabled": True,
        "messages": [{"role": "user", "content": prompt}], "chat_id": "",
    }
    final, asked, err = "", False, ""
    try:
        with _client() as c:
            with c.stream("POST", "/api/assistant/chat", json=body,
                          timeout=240.0) as r:
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    au = ev.get("ask_user")
                    if isinstance(au, dict) and au.get("id"):
                        asked = True
                        c.post("/api/assistant/answer", json={
                            "question_id": au["id"],
                            "selected": ["Blue"], "custom": "Blue"})
                    if ev.get("error"):
                        err = str(ev["error"])
                    if ev.get("final"):
                        final = str(ev["final"])
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    if err:
        return False, err
    return asked and bool(final), f"asked={asked} final={final[:200]!r}"


def _drop_note(saved: dict) -> None:
    path = saved.get("absolute") or ""
    try:
        os.remove(path)
    except OSError:
        return
    parent = os.path.dirname(path)
    for _ in range(4):
        try:
            os.rmdir(parent)
        except OSError:
            break
        parent = os.path.dirname(parent)


def note_router_main(backend: str, model: str) -> None:
    from farm_addons import memory_router
    if not memory_router.notes_available():
        record("router/main-notes", True, "SKIP: Obsidian vault not configured")
        return
    token = "MATRIX-" + uuid.uuid4().hex[:10]
    saved = memory_router.save_note(
        "matrix-router", "Router test code " + token,
        "The router test code is " + token + ".", folder="Matrix")
    try:
        ok, detail = chat_turn(
            "Use the search_memory tool to find the Router test code in my "
            "notes. Reply with only the code.", backend, model)
        record("router/main-notes", ok and token in detail, detail[:400])
    finally:
        _drop_note(saved)


async def note_router_subagent(session) -> None:
    from farm_addons import memory_router
    if not memory_router.notes_available():
        record("router/subagent-notes", True,
               "SKIP: Obsidian vault not configured")
        return
    token = "MATRIX-" + uuid.uuid4().hex[:10]
    saved = memory_router.save_note(
        "matrix-router", "Router test code " + token,
        "The router test code is " + token + ".", folder="Matrix")
    try:
        out = await mcp_call(session, "farm_spawn_agent", {
            "task": ("Use the search_memory tool to find the Router test code "
                     "in the notes. Reply with only the code."),
            "agent": "developer", "name": "e2e-router-notes"})
        aid = ""
        try:
            aid = str(json.loads(out).get("id") or "")
        except Exception:
            pass
        if not aid:
            record("router/subagent-notes", False, out[:400])
            return
        out = await mcp_call(session, "farm_wait_agent", {
            "ids": [aid], "timeout_seconds": 180})
        record("router/subagent-notes", token in out, out[:400])
    finally:
        _drop_note(saved)


def memory_rank_check() -> None:
    from farm_addons import memory_brain
    token = "PIE-" + uuid.uuid4().hex[:8]
    old = os.environ.get("FARM_MEMORY_DIR")
    root = tempfile.mkdtemp(prefix="farm-matrix-mem-")
    owner = "matrix-" + uuid.uuid4().hex[:12]
    scope = "eval:" + owner
    try:
        os.environ["FARM_MEMORY_DIR"] = root
        memory_brain.remember(
            owner, scope=scope, kind="fact",
            text=f"favorite pie code is {token}", origin="owner",
            importance=10, unique=True)
        memory_brain.remember(
            owner, scope=scope, kind="fact",
            text="matrix fake memory low importance", origin="owner",
            importance=1, unique=True)
        memory_brain.remember(
            owner, scope=scope, kind="fact",
            text="matrix fake memory medium importance", origin="owner",
            importance=5, unique=True)
        memory_brain.remember(
            owner, scope=scope, kind="fact",
            text="matrix fake memory high importance", origin="owner",
            importance=10, unique=True)
        token_hits = memory_brain.recall(
            owner, scopes=[scope], query=token, k=4)
        rank_hits = memory_brain.recall(
            owner, scopes=[scope], query="matrix fake memory", k=4)
        token_ok = bool(token_hits) and token in token_hits[0].get("text", "")
        rank_ok = bool(rank_hits) and "high" in rank_hits[0].get("text", "")
        record("memory/token-save-recall", token_ok,
               f"owner={owner} token={token} hits={len(token_hits)}")
        record("memory/importance-rank", rank_ok,
               "order=" + " | ".join(h.get("text", "")[:40]
                                     for h in rank_hits[:3]))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        if old is None:
            os.environ.pop("FARM_MEMORY_DIR", None)
        else:
            os.environ["FARM_MEMORY_DIR"] = old


async def suite() -> None:
    async with streamablehttp_client(BASE + "/mcp", headers=HEADERS,
                                     httpx_client_factory=_factory) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()

            out = await mcp_call(s, "farm_skill_list", {})
            record("skills/list", out.count('"slug"') >= 1, out[:200])

            out = await mcp_call(s, "farm_agent_list", {})
            record("agents/list", "project-manager" in out, out[:200])

            out = await mcp_call(s, "farm_machine_list", {})
            record("machines/list", "farm" in out.lower() or "mainrig" in out.lower(), out[:200])

            out = await mcp_call(s, "farm_companion_info", {})
            record("companion/info", bool(out.strip()), out[:200])

            # New board + card lifecycle.
            out = await mcp_call(s, "farm_board_new", {"name": "e2e-agent-matrix"})
            board_id = ""
            try:
                board_id = str(json.loads(out).get("id") or "")
            except Exception:
                pass
            out = await mcp_call(s, "farm_board_create", {
                "title": "e2e card", "body": "created by agent_prompt_matrix",
                "board_id": board_id})
            card_id = ""
            try:
                card_id = str(json.loads(out).get("id") or "")
            except Exception:
                pass
            record("board/create", bool(card_id), out[:300])
            if card_id:
                out = await mcp_call(s, "farm_board_update", {
                    "card_id": card_id, "status": "done"})
                record("board/update", "done" in out or '"ok"' in out, out[:300])
            if board_id:
                out = await mcp_call(s, "farm_board_delete",
                                     {"board_id": board_id})
                record("board/delete",
                       "deleted" in out.lower() and "false" not in out.lower(),
                       out[:300])

            # Automation create/run/delete.
            out = await mcp_call(s, "farm_automation_create", {
                "name": "e2e-hello", "command": "echo hello",
                "cron": "*/5 * * * *", "trigger_type": "cron",
                "target": "sandbox", "enabled": False})
            auto_id = ""
            try:
                auto_id = str(json.loads(out).get("id") or "")
            except Exception:
                pass
            record("automation/create", bool(auto_id), out[:300])
            if auto_id:
                out = await mcp_call(s, "farm_automation_run", {"id": auto_id})
                record("automation/run", '"ok"' in out or "run" in out.lower(), out[:300])
                out = await mcp_call(s, "farm_automation_delete", {"id": auto_id})
                record("automation/delete", '"ok"' in out or "deleted" in out.lower() or not out.strip(), out[:200])

            # Skill read.
            out = await mcp_call(s, "farm_skill_list", {})
            slug = ""
            try:
                rows = json.loads(out)
                if isinstance(rows, list) and rows:
                    slug = str(rows[0].get("slug") or "")
            except Exception:
                pass
            if slug:
                out = await mcp_call(s, "farm_skill_read", {"slug": slug})
                record("skill/read", len(out) > 40, out[:200])
            else:
                record("skill/read", False, "no skill slug")

            # Sub-agent on the role-assigned model (DeepSeek for developer).
            out = await mcp_call(s, "farm_spawn_agent", {
                "task": "Reply with the single word READY.",
                "agent": "developer", "name": "e2e-developer"})
            aid = ""
            try:
                aid = str(json.loads(out).get("id") or "")
            except Exception:
                pass
            record("subagent/spawn", bool(aid), out[:300])
            if aid:
                out = await mcp_call(s, "farm_wait_agent",
                                     {"ids": [aid], "timeout_seconds": 120})
                record("subagent/report", "READY" in out.upper(), out[:300])

            await note_router_subagent(s)

            # Same sub-agent on llama.cpp via llama-swap (Qwen 3 4B config 1).
            out = await mcp_call(s, "farm_spawn_agent", {
                "task": "Do not call any tools. Reply with the single word READY.",
                "agent": "developer", "name": "e2e-qwen",
                "model": "qwen3-5-4b-q4-0--config-1"})
            qid = ""
            try:
                qid = str(json.loads(out).get("id") or "")
            except Exception:
                pass
            record("subagent/llama-swap-spawn", bool(qid), out[:300])
            if qid:
                out = await mcp_call(s, "farm_wait_agent",
                                     {"ids": [qid], "timeout_seconds": 180})
                record("subagent/llama-swap-report",
                       "qwen3-5-4b" in out and "done" in out.lower(),
                       out[:300])

            # MainRig Desktop listing when connected.
            machines = await mcp_call(s, "farm_machine_list", {})
            target = "mainrig" if "mainrig" in machines.lower() else ""
            if target:
                await mcp_call(s, "farm_machine_select", {"machine": target})
                out = await mcp_call(s, "farm_companion_list",
                                     {"path": "Desktop", "limit": 50})
                record("companion/desktop", "error" not in out.lower(), out[:300])

    memory_rank_check()

    # Chat turns: Claude Code harness, Ollama Cloud, and llama.cpp/llama-swap.
    ok, detail = chat_turn("Reply with the single word READY.", "claude-code",
                           "ollama:deepseek-v4.1-flash",
                           harness_id="farm-host")
    record("chat/claude-harness", ok and "READY" in detail.upper(), detail[:300])
    ok, detail = chat_turn("Reply with the single word READY.", "farm",
                           "ollama:deepseek-v4.1-flash")
    record("chat/ollama-cloud", ok and "READY" in detail.upper(), detail[:300])
    ok, detail = chat_turn("Reply with the single word READY.", "farm",
                           "qwen3-5-4b-q4-0--config-1", tools=False)
    record("chat/llama-swap-qwen", ok and "READY" in detail.upper(), detail[:300])

    note_router_main("farm", "ollama:deepseek-v4.1-flash")

    ok, detail = ask_user_turn("farm", "ollama:deepseek-v4.1-flash")
    record("ask_user/roundtrip", ok and "Blue" in detail, detail[:400])


def main() -> int:
    if not KEY:
        print("FARM_KEY (or /tmp/lrf_key.txt) is required", file=sys.stderr)
        return 2
    started = time.time()
    asyncio.run(suite())
    ok = sum(1 for r in RESULTS if r["ok"])
    summary = {"base": BASE, "ok": ok, "total": len(RESULTS),
               "seconds": round(time.time() - started, 1), "results": RESULTS}
    with open("/tmp/agent_prompt_matrix_results.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(f"\n{ok}/{len(RESULTS)} checks passed in {summary['seconds']}s")
    print("results: /tmp/agent_prompt_matrix_results.json")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
