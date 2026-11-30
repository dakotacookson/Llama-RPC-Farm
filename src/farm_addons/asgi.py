"""ASGI wiring for the single Farm Addons MCP endpoint (mounted at /mcp)."""
import asyncio

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from . import config
from .aggregator import build_server
from .manager import manager as _manager

_session_manager = None
mcp_asgi = None
_task = None
_stop_event = None


def _lan_hosts():
    hosts = set()
    try:
        import local_node
        for ip in local_node.local_ips():
            if ip:
                hosts.add(f"{ip}:*")
        host = local_node.local_hostname()
        if host:
            hosts.add(f"{host}:*")
    except Exception:
        pass
    # Extra host IPv4s via the host OS' own tooling (best-effort; local_node
    # already covers the common case). Chosen by the farm app host's OS.
    try:
        import subprocess
        import re as _re
        from .runtimes import host_os
        osn = host_os()
        if osn == "windows":
            out = subprocess.run(["ipconfig"], capture_output=True, text=True,
                                 timeout=4).stdout
            ips = _re.findall(r"IPv4[^:]*:\s*([0-9.]+)", out)
        elif osn == "macos":
            out = subprocess.run(["ifconfig"], capture_output=True, text=True,
                                 timeout=4).stdout
            ips = _re.findall(r"inet\s+([0-9.]+)", out)
        else:
            out = subprocess.run(["hostname", "-I"], capture_output=True,
                                 text=True, timeout=3).stdout
            ips = out.split()
        for ip in ips:
            ip = ip.strip()
            if ip and not ip.startswith("127."):
                hosts.add(f"{ip}:*")
    except Exception:
        pass
    return hosts


def _security_settings():
    cfg = config.load()
    ep = cfg.get("endpoint") or {}
    hosts = {"localhost:*", "127.0.0.1:*", "0.0.0.0:*", "[::1]:*"}
    hosts |= _lan_hosts()
    for h in (ep.get("allowed_hosts") or []):
        if h:
            hosts.add(str(h))
    origins = set()
    for h in (ep.get("allowed_origins") or []):
        if h:
            origins.add(str(h))
    for h in hosts:
        if h in ("0.0.0.0:*",):
            continue
        base = h[:-2] if h.endswith(":*") else h
        origins.add(f"http://{base}:*")
        origins.add(f"https://{base}:*")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(hosts),
        allowed_origins=sorted(origins),
    )


def _build():
    global _session_manager, mcp_asgi
    server = build_server(_manager)
    _session_manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        security_settings=_security_settings(),
    )

    class _App:
        async def __call__(self, scope, receive, send):
            if scope.get("type") != "http":
                return
            await _session_manager.handle_request(scope, receive, send)

    mcp_asgi = _App()
    return mcp_asgi


async def start():
    """Enter the streamable-HTTP session manager for the app's lifetime."""
    global _task, _stop_event
    if _task is not None:
        return
    _stop_event = asyncio.Event()

    async def _run():
        async with _session_manager.run():
            await _stop_event.wait()

    _task = asyncio.create_task(_run())
    await asyncio.sleep(0)


async def stop():
    global _task, _stop_event
    if _stop_event is not None:
        _stop_event.set()
    if _task is not None:
        try:
            await _task
        except Exception:
            pass
        _task = None
    _stop_event = None


# Build eagerly so app.py can mount it at import time.
_build()
