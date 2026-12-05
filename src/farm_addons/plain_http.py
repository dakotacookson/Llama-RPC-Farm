"""Plain-HTTP addon surface (no TLS) for local/LAN clients.

The dashboard/control plane stays HTTPS. This surface exposes only the
content endpoints that MCP/Skills/Prompts/Agents clients need, with the same
access-key and grant checks. Bind defaults to 0.0.0.0 for trusted LAN use;
set FARM_ADDONS_HTTP=0 to disable or FARM_ADDONS_HTTP_BIND=127.0.0.1 to keep it
local-only.
"""
from __future__ import annotations

import asyncio
import os

_APP = None
_SERVER = None
_TASK = None


def enabled() -> bool:
    env = os.environ.get("FARM_ADDONS_HTTP")
    if env is not None and str(env).strip() != "":
        return str(env).strip().lower() not in ("0", "false", "no", "off")
    try:
        import settings_store
        import yaml
        with open(settings_store.SETTINGS_FILE, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        v = data.get("addons_plain_http", True)
        return bool(v)
    except Exception:
        return True


def port() -> int:
    try:
        return max(1, min(65535, int(os.environ.get("FARM_ADDONS_HTTP_PORT") or 8198)))
    except Exception:
        return 8198


def bind() -> str:
    return str(os.environ.get("FARM_ADDONS_HTTP_BIND") or "0.0.0.0").strip() or "0.0.0.0"


def host_for_request(request) -> str:
    host = ""
    try:
        host = str(getattr(getattr(request, "url", None), "hostname", "") or "")
    except Exception:
        host = ""
    if not host or host in ("127.0.0.1", "localhost", "::1"):
        try:
            import local_node
            host = str(local_node.local_ip() or "")
        except Exception:
            host = ""
    if not host:
        host = "127.0.0.1"
    return host


def base_url(request) -> str:
    return f"http://{host_for_request(request)}:{port()}"


def url(request, path: str) -> str:
    p = "/" + str(path or "").lstrip("/")
    return base_url(request).rstrip("/") + p


def set_app(app) -> None:
    global _APP
    _APP = app


async def start() -> None:
    global _SERVER, _TASK
    if not enabled():
        return
    if _APP is None:
        return
    if _SERVER is not None:
        return
    import uvicorn
    cfg = uvicorn.Config(_APP, host=bind(), port=port(),
                         log_level="warning", lifespan="off")
    srv = uvicorn.Server(cfg)
    # Two servers share one event loop; the main app owns signal handling.
    srv.install_signal_handlers = lambda: None
    _SERVER = srv
    _TASK = asyncio.create_task(srv.serve())
    print(f"[farm-addons-http] listening on http://{bind()}:{port()} "
          "(MCP /mcp, /skills, /prompts, /agents; no TLS)")


async def stop() -> None:
    global _SERVER, _TASK
    srv = _SERVER
    if srv is not None:
        srv.should_exit = True
        task = _TASK
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5)
            except Exception:
                task.cancel()
    _SERVER = None
    _TASK = None


async def restart() -> None:
    await stop()
    await start()
