"""One-shot text completions from a cloud harness (``harness:<backend>[:model]``).

Background memory work (fact extraction, Dream) needs a plain prompt -> text
call. A harness is an agent, so it is run here as narrowly as possible:

- no farm MCP server, so no farm_* tools;
- every permission request is refused (edits, shell, network fetches);
- the working folder is a fresh empty temp dir, removed afterwards;
- the prompt asks for a direct answer without tools.

Callers are synchronous (background threads), so ``complete`` runs the ACP
session on its own event loop in a worker thread and blocks until it ends.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import shutil
import tempfile

import assistant_acp
import harness_local

_PREFACE = ("Answer directly from the text below. Do not use any tools, do "
            "not read or write files, and do not run commands. Reply with "
            "the answer only.\n\n")


def parse(model_id: str) -> tuple:
    """Split ``harness:<backend>[:<model>]`` into (backend, model)."""
    parts = str(model_id or "").split(":", 2)
    if len(parts) >= 2 and parts[0] == "harness" and parts[1]:
        return parts[1], (parts[2] if len(parts) > 2 else "")
    return "", ""


def available(model_id: str) -> bool:
    backend, _ = parse(model_id)
    if not backend:
        return False
    try:
        return any(b.get("definition") == backend
                   for b in harness_local.detect_backends())
    except Exception:  # noqa: BLE001
        return False


def _refuse(_params):
    """Permission handler: refuse every request (None = cancelled)."""
    return None


async def _run(model_id: str, prompt: str) -> str:
    backend, model = parse(model_id)
    found = next((b for b in harness_local.detect_backends()
                  if b.get("definition") == backend), None)
    if not found:
        raise RuntimeError(f"{backend} is not installed on this host")
    argv = found.get("command") or ["claude-agent-acp"]
    cwd = tempfile.mkdtemp(prefix="farm-oneshot-")
    parts = []

    def on_event(ev):
        if isinstance(ev, dict) and ev.get("type") == "text":
            txt = str(ev.get("text") or "")
            if txt:
                parts.append(txt)

    transport = harness_local.LocalAcpTransport(argv, cwd)
    acp = assistant_acp.AcpSession(transport.send)
    try:
        await transport.start(acp.handle_frame)
        await acp.initialize()
        sid = await acp.new_session(cwd, mcp_servers=[])
        if model:
            try:
                await acp.set_config_option(sid, "model", model)
            except Exception:  # noqa: BLE001
                try:
                    await acp.set_model(sid, model)
                except Exception:  # noqa: BLE001
                    pass
        acp.set_permission_handler(_refuse)
        acp._on_event = on_event
        await acp.prompt(sid, _PREFACE + str(prompt or ""))
        return "".join(parts).strip()
    finally:
        try:
            await acp.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            await transport.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(cwd, ignore_errors=True)


def complete(model_id: str, prompt: str, timeout: float = 300.0) -> str:
    """Blocking one-shot completion. Raises on failure or timeout."""
    def worker():
        return asyncio.run(asyncio.wait_for(_run(model_id, prompt),
                                            timeout=float(timeout)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(worker).result()
