"""Mutual-TLS front for ggml-rpc-server on a peer.

The RPC server itself stays plain TCP on its existing port. This module
adds a second listener (tls_port_for(port)) that requires a CA-signed
client certificate and forwards decrypted bytes to 127.0.0.1:port.
"""
from __future__ import annotations

import os
import socket
import ssl
import struct
import threading
from pathlib import Path

from .config import AgentConfig

TUNNEL_PORT = 5399
# legacy mapping, kept for compatibility/status callers
TLS_PORT_BASE = 53000
TLS_PORT_RANGE = 500
TLS_PORT_LEGACY_BASE = 53500
PROXY_DIR = ".llama-peer-agent/tls"


TLS_FILES = ("server.crt", "server.key", "ca.crt", "https.enabled")


def _legacy_tls_dirs() -> list:
    """Windows agent running as SYSTEM: the per-user TLS folders an earlier agent (started in a user's
    session) paired into; the logged-in user's first, then every profile, newest certificate first"""
    from . import winuser
    if not winuser.is_system():
        return []
    rel = Path(".cache") / "llama-wrapper" / "tls"
    out = []
    home = winuser.console_user_home()
    if home:
        out.append(Path(home) / rel)
    users = Path(os.environ.get("SystemDrive", "C:") + "\\") / "Users"
    try:
        found = [u / rel for u in users.iterdir() if (u / rel / "server.crt").is_file()]
    except OSError:
        found = []
    found.sort(key=lambda d: (d / "server.crt").stat().st_mtime, reverse=True)
    out += [d for d in found if d not in out]
    return out


def _adopt_legacy_tls(d: Path) -> None:
    """copy a paired certificate set into an empty TLS folder: the Windows update restarts the agent through
    its SYSTEM task, whose home is not the user's, and an agent with no certificate serves no HTTPS (the farm,
    which talks mTLS to it, then cannot reach it at all)"""
    if (d / "server.crt").is_file():
        return
    for src in _legacy_tls_dirs():
        if not ((src / "server.crt").is_file() and (src / "server.key").is_file()):
            continue
        for name in TLS_FILES:
            if (src / name).is_file():
                (d / name).write_bytes((src / name).read_bytes())
        return


def tls_dir(config: AgentConfig) -> Path:
    root = (Path(config.state_dir).expanduser() if config.state_dir
            else Path.home() / ".cache" / "llama-wrapper")
    d = root / "tls"
    d.mkdir(parents=True, exist_ok=True)
    if not config.state_dir:
        try:
            _adopt_legacy_tls(d)
        except OSError:
            pass
    return d


def tls_port_for(rpc_port: int) -> int:
    p = int(rpc_port)
    if 51000 <= p < 51000 + TLS_PORT_RANGE:
        return TLS_PORT_BASE + (p - 51000)
    return TLS_PORT_LEGACY_BASE + (p % TLS_PORT_RANGE)


def cert_paths(config: AgentConfig):
    d = tls_dir(config)
    return d / "server.crt", d / "server.key", d / "ca.crt"


def https_marker(config: AgentConfig) -> Path:
    return tls_dir(config) / "https.enabled"


def https_enabled(config: AgentConfig) -> bool:
    return https_marker(config).is_file()


def mark_https_enabled(config: AgentConfig) -> None:
    p = https_marker(config)
    p.write_text("1\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def clear_https_enabled(config: AgentConfig) -> None:
    try:
        https_marker(config).unlink()
    except OSError:
        pass


def install(config: AgentConfig, cert, key, ca) -> dict:
    crt, key_path, ca_path = cert_paths(config)
    for path, data in ((crt, cert), (key_path, key), (ca_path, ca)):
        if not isinstance(data, (str, bytes)) or not str(data).strip():
            raise ValueError("cert, key, and ca are required PEM strings")
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return {"ok": True, "cert": str(crt), "key": str(key_path),
            "ca": str(ca_path)}


def status(config: AgentConfig) -> dict:
    crt, key, ca = cert_paths(config)
    return {"cert": crt.is_file(), "key": key.is_file(), "ca": ca.is_file(),
            "tunnel": bool(_PROXIES.get("tunnel")),
            "tunnel_port": TUNNEL_PORT,
            "https_port": https_port()}


def https_port() -> int:
    try:
        return int(os.environ.get("PEER_AGENT_TLS_PORT") or 8197)
    except ValueError:
        return 8197


def https_context(config: AgentConfig):
    crt, key, ca = cert_paths(config)
    if not (crt.is_file() and key.is_file() and ca.is_file()):
        raise RuntimeError("TLS certs not installed on this peer")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(crt), str(key))
    ctx.load_verify_locations(str(ca))
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _context(config: AgentConfig):
    return https_context(config)


def _relay(a, b):
    """Single-threaded bidirectional relay (one owner of each SSL object).

    The old design ran two `_pump` threads per connection, so one thread did
    `SSL_read` on a socket while another did `SSL_write` on the SAME `SSL*`.
    OpenSSL forbids concurrent use of one SSL object; on Linux the record
    scheduling usually hides it, but on Windows it corrupts/resets the stream
    mid-transfer. This relays both directions from one thread with
    non-blocking sockets + select, drains SSLSocket.pending(), and half-closes
    properly (SHUT_WR on EOF).
    """
    import select
    import ssl as _ssl
    import os as _os, tempfile as _tf, time as _t

    def _rlog(m):
        try:
            with open(_os.path.join(_tf.gettempdir(), "rpc_relay.log"), "a") as f:
                f.write("%s %s\n" % (_t.strftime("%H:%M:%S"), m))
        except OSError:
            pass

    for s in (a, b):
        try:
            s.setblocking(False)
        except OSError:
            pass
    pending = {a: bytearray(), b: bytearray()}
    read_ok = {a: True, b: True}

    def _peer(s):
        return b if s is a else a

    def _drain(s):
        try:
            while getattr(s, "pending", lambda: 0)() > 0:
                more = s.recv(65536)
                if not more:
                    return False
                pending[_peer(s)] += more
        except (BlockingIOError, InterruptedError,
                _ssl.SSLWantReadError, _ssl.SSLWantWriteError):
            pass
        except OSError:
            return False
        return True

    try:
        while True:
            rl = [s for s in (a, b) if read_ok[s]]
            wl = [s for s in (a, b) if pending[s]]
            if not rl and not wl:
                break
            try:
                r, w, _ = select.select(rl, wl, [], 1.0)
            except (OSError, ValueError):
                break
            for s in w:
                buf = pending[s]
                try:
                    n = s.send(buf)
                    if n:
                        del buf[:n]
                except (BlockingIOError, InterruptedError,
                        _ssl.SSLWantReadError, _ssl.SSLWantWriteError):
                    pass
                except OSError:
                    return
            for s in r:
                if not read_ok[s]:
                    continue
                try:
                    data = s.recv(65536)
                except (BlockingIOError, InterruptedError,
                        _ssl.SSLWantReadError, _ssl.SSLWantWriteError):
                    continue
                except OSError:
                    data = b""
                if not data:
                    # Clean EOF from one side: close BOTH promptly. The RPC
                    # client uses short-lived per-op connections and
                    # ggml-rpc-server is SINGLE-CLIENT, so a lingering half-open
                    # socket blocks the next connect -> "send failed
                    # bytes_sent=0" -> abort/502. Full close frees the peer slot.
                    _rlog("eof %s -> full close" % ("a" if s is a else "b"))
                    return
                pending[_peer(s)] += data
                if not _drain(s):
                    _rlog("drain-fail %s -> full close" % ("a" if s is a else "b"))
                    return
    finally:
        _rlog("close both")
        # Deliver any in-flight bytes still queued for the surviving side
        # (e.g. the server's last reply chunk) before tearing the pair down.
        for s in (a, b):
            buf = pending.get(s)
            if buf:
                try:
                    s.setblocking(True)
                    s.settimeout(3)
                    s.sendall(bytes(buf))
                except OSError:
                    pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass


class _Proxy:
    """Single mTLS tunnel port; each connection starts with a 2-byte
    big-endian target RPC port, then is bridged to 127.0.0.1:<target>."""

    def __init__(self, context):
        self.listen_port = TUNNEL_PORT
        self.context = context
        self._sock = None
        self._thread = None
        self._stop = threading.Event()

    def start(self):
        if self._sock is not None:
            return self
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", self.listen_port))
        s.listen(64)
        s.settimeout(0.5)
        self._sock = s
        self._thread = threading.Thread(target=self._serve, daemon=True,
                                        name=f"rpc-tls-{self.listen_port}")
        self._thread.start()
        return self

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        target = None
        try:
            conn = self.context.wrap_socket(conn, server_side=True)
            hdr = conn.recv(2)
            if len(hdr) != 2:
                raise OSError("missing tunnel target")
            target_port = struct.unpack("!H", hdr)[0]
            if not (target_port == 50052
                    or 51000 <= target_port <= 51499
                    or 52000 <= target_port <= 52499):
                raise OSError("tunnel target outside RPC range")
            target = socket.create_connection(
                ("127.0.0.1", target_port), timeout=10)
            _relay(conn, target)
        except Exception:
            for s in (conn, target):
                try:
                    if s:
                        s.close()
                except OSError:
                    pass

    def stop(self):
        self._stop.set()
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        self._sock = None




_PROXIES = {}
_LOCK = threading.Lock()


def ensure_proxy(config: AgentConfig, rpc_port=None) -> dict:
    with _LOCK:
        existing = _PROXIES.get("tunnel")
        if existing is not None:
            return {"running": True, "reused": True,
                    "tls_port": TUNNEL_PORT}
        p = _Proxy(_context(config))
        p.start()
        _PROXIES["tunnel"] = p
        return {"running": True, "reused": False, "tls_port": TUNNEL_PORT}


def stop_proxy(rpc_port=None) -> dict:
    with _LOCK:
        p = _PROXIES.pop("tunnel", None)
    if p:
        p.stop()
    return {"stopped": bool(p), "tls_port": TUNNEL_PORT}


def stop_all() -> dict:
    return stop_proxy()
