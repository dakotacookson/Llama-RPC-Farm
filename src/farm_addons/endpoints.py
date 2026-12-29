"""Where clients can reach the keyed Farm Addons endpoint (/mcp).

Besides the farm's own listeners (plain HTTP on the addons port, HTTPS on the
app port) a client may come in through:

- a public URL the admin configured (``endpoint.public_url`` in the addons
  config), e.g. a reverse proxy with a public certificate;
- ``tailscale serve`` on this host, which terminates HTTPS with a publicly
  trusted certificate for the tailnet name and proxies to one of the farm's
  loopback ports.

Both give a URL that needs no private CA. They are offered to clients first,
and their host names are accepted by the MCP Host check (asgi), so a request
that arrives through them is not refused as a DNS-rebinding attempt.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit

from . import config

_TTL = 60.0
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "urls": []}

_LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _farm_ports() -> set[int]:
    ports = set()
    for env, default in (("FARM_ADDONS_HTTP_PORT", "8198"),
                         ("FARM_UI_PORT", None), ("LLAMA_FARM_PORT", None)):
        raw = os.environ.get(env) or default
        try:
            if raw:
                ports.add(int(raw))
        except ValueError:
            pass
    if not (os.environ.get("FARM_UI_PORT") or os.environ.get("LLAMA_FARM_PORT")):
        ports.add(8199)
    return ports


def _serves_mcp(path: str, proxy: str, ports: set[int]) -> bool:
    """A serve handler reaches /mcp when it proxies to one of the farm's
    loopback ports, either at /mcp itself or at the root (so /mcp passes
    through)."""
    try:
        u = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    except ValueError:
        return False
    if (u.hostname or "") not in _LOOPBACK and u.netloc.split(":")[0] not in _LOOPBACK:
        return False
    try:
        port = u.port or (443 if u.scheme in ("https", "https+insecure") else 80)
    except ValueError:
        return False
    if port not in ports:
        return False
    target = (u.path or "/").rstrip("/")
    path = (path or "/").rstrip("/")
    return (path == "/mcp" and target in ("/mcp", "")) or (path == "" and target == "")


def parse_tailscale_serve(status: dict, ports: set[int] | None = None) -> list[str]:
    """MCP URLs from `tailscale serve status --json` output."""
    ports = ports if ports is not None else _farm_ports()
    out = []
    for hostport, web in ((status or {}).get("Web") or {}).items():
        host, _, port = str(hostport).rpartition(":")
        if not host:
            host, port = str(hostport), "443"
        handlers = (web or {}).get("Handlers") or {}
        if any(_serves_mcp(p, (h or {}).get("Proxy") or "", ports)
               for p, h in handlers.items()):
            base = f"https://{host}" if port in ("", "443") else f"https://{host}:{port}"
            out.append(f"{base}/mcp")
    return sorted(set(out))


def _tailscale_urls() -> list[str]:
    exe = shutil.which("tailscale")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "serve", "status", "--json"], capture_output=True,
                           text=True, timeout=4)
        if r.returncode != 0 or not r.stdout.strip():
            return []
        return parse_tailscale_serve(json.loads(r.stdout))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def tailscale_urls(refresh: bool = False) -> list[str]:
    with _lock:
        if refresh or time.time() - _cache["at"] > _TTL:
            _cache["urls"] = _tailscale_urls()
            _cache["at"] = time.time()
        return list(_cache["urls"])


def public_url() -> str:
    raw = str(((config.load().get("endpoint") or {}).get("public_url")) or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    raw = raw.rstrip("/")
    return raw if raw.endswith("/mcp") else raw + "/mcp"


def trusted_urls(refresh: bool = False) -> list[str]:
    """Publicly trusted URLs, best first: the configured public URL, then
    tailscale serve URLs."""
    urls = []
    pub = public_url()
    if pub:
        urls.append(pub)
    for u in tailscale_urls(refresh):
        if u not in urls:
            urls.append(u)
    return urls


def host_patterns(urls: list[str]) -> set[str]:
    """MCP Host-check entries for URLs: the bare host (default port, as a
    proxy on 443 sends it) and host:* (explicit port)."""
    hosts = set()
    for u in urls:
        try:
            h = urlsplit(u).hostname
        except ValueError:
            h = None
        if h:
            h = f"[{h}]" if ":" in h else h
            hosts.update((h, f"{h}:*"))
    return hosts
