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


def _cert_hosts():
    """Names the farm's own TLS certificate is issued for (its DNS and IP
    subject alternative names). A client that reaches the farm by one of
    them (a VPN/MagicDNS name, a short hostname) passed TLS verification
    for that very name, so the DNS-rebinding check must accept it too;
    otherwise /mcp answers 421 on the only HTTPS name that verifies."""
    import os
    path = (os.environ.get("FARM_TLS_CERT") or "").strip()
    if not path:
        return set()
    try:
        from cryptography import x509
        with open(path, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read())
        san = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName).value
    except Exception:
        return set()
    hosts = set()
    # both forms: "name:*" matches an explicit port (":8199"), the bare
    # name a request on the scheme's default port (a reverse proxy or
    # tailscale serve on 443 sends Host without a port)
    for name in san.get_values_for_type(x509.DNSName):
        if name and "*" not in name:
            hosts.update((name, f"{name}:*"))
    for ip in san.get_values_for_type(x509.IPAddress):
        h = f"[{ip}]" if ip.version == 6 else str(ip)
        hosts.update((h, f"{h}:*"))
    return hosts


def _security_settings():
    cfg = config.load()
    ep = cfg.get("endpoint") or {}
    hosts = {"localhost:*", "127.0.0.1:*", "0.0.0.0:*", "[::1]:*"}
    hosts |= _lan_hosts()
    hosts |= _cert_hosts()
    try:
        # names clients reach the farm by through a public URL or
        # tailscale serve (publicly trusted certificates, no private CA)
        from . import endpoints
        hosts |= endpoints.host_patterns(endpoints.trusted_urls())
    except Exception:
        pass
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
        origins.update((f"http://{base}:*", f"https://{base}:*",
                        f"http://{base}", f"https://{base}"))
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(hosts),
        allowed_origins=sorted(origins),
    )


_SECURITY_TTL = 60.0
_security_at = 0.0


def _refresh_security(force: bool = False):
    """Recompute the Host/Origin allowlist at most once a minute. Streamable
    HTTP builds a transport per request from the manager's settings, so a new
    allowed host (endpoint settings, a tailscale serve route, a renewed
    certificate) applies without restarting the farm."""
    global _security_at
    import time
    if _session_manager is None:
        return
    now = time.time()
    if not (force or now - _security_at > _SECURITY_TTL):
        return
    _security_at = now

    def _work():
        try:
            _session_manager.security_settings = _security_settings()
        except Exception:
            pass

    if force:
        _work()
    else:
        # off the event loop: it may run `tailscale serve status`
        import threading
        threading.Thread(target=_work, name="mcp-host-refresh", daemon=True).start()


def _build():
    global _session_manager, mcp_asgi
    server = build_server(_manager)
    _session_manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        security_settings=_security_settings(),
    )
    global _security_at
    import time as _time
    _security_at = _time.time()

    class _App:
        async def __call__(self, scope, receive, send):
            if scope.get("type") != "http":
                return
            _refresh_security()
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
