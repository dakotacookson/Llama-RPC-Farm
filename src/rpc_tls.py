"""Optional mutual-TLS transport for llama.cpp RPC.

llama.cpp RPC itself has no auth and no TLS. This module wraps the raw TCP
stream without touching llama.cpp:

  peer agent:   TLS listener :53000+  -> 127.0.0.1:<existing rpc port>
  master app:   127.0.0.1:<existing rpc port> -> peer:<tls port>

The existing RPC port numbers, hashing, state files, RPC<N> numbering, and
start/stop scripts stay the source of truth. Only the `--rpc` host changes
from `peer-ip` to `127.0.0.1` when secure mode is on.
"""
from __future__ import annotations

import datetime
import ipaddress
import os
import socket
import ssl
import struct
import threading

from runtime_paths import data_dir

RPC_PORT_BASE = 51000
TUNNEL_PORT = 5399
# Legacy per-port mapping retained for older status displays/tests.
TLS_PORT_BASE = 53000
TLS_PORT_RANGE = 500
TLS_PORT_LEGACY_BASE = 53500
CERT_DIR = os.path.join(data_dir(), "config", "rpc_tls")
CA_CRT = os.path.join(CERT_DIR, "ca.crt")
CA_KEY = os.path.join(CERT_DIR, "ca.key")
MASTER_CRT = os.path.join(CERT_DIR, "master.crt")
MASTER_KEY = os.path.join(CERT_DIR, "master.key")


def tls_port_for(rpc_port):
    """Legacy helper retained for callers/tests; live transport uses the
    single TUNNEL_PORT per peer."""
    p = int(rpc_port)
    if RPC_PORT_BASE <= p < RPC_PORT_BASE + TLS_PORT_RANGE:
        return TLS_PORT_BASE + (p - RPC_PORT_BASE)
    return TLS_PORT_LEGACY_BASE + (p % TLS_PORT_RANGE)


def enabled():
    try:
        import settings_store
        s = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE) or {}
        return str(s.get("rpc_security") or "off").lower() == "mtls"
    except Exception:
        return False


def set_enabled(on):
    import settings_store
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        data = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE) or {}
        data["rpc_security"] = "mtls" if on else "off"
        settings_store._dump_settings_yaml_preserving(
            data, settings_store.SETTINGS_FILE)


# ---------------------------------------------------------------------------
# Certificates
# ---------------------------------------------------------------------------

def _cert_paths(name):
    safe = "".join(c if c.isalnum() or c in "-_." else "-"
                   for c in str(name or "peer")).strip("-") or "peer"
    return (os.path.join(CERT_DIR, f"{safe}.crt"),
            os.path.join(CERT_DIR, f"{safe}.key"))


def _write_private(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _load_or_create_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    if os.path.isfile(CA_CRT) and os.path.isfile(CA_KEY):
        return CA_CRT, CA_KEY
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,
                                         "Llama RPC Farm RPC CA")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None),
                           critical=True)
            .sign(key, hashes.SHA256()))
    _write_private(CA_KEY, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    _write_private(CA_CRT, cert.public_bytes(serialization.Encoding.PEM))
    return CA_CRT, CA_KEY


def issue_cert(common_name, ips=None, client=False):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    ca_crt, ca_key = _load_or_create_ca()
    with open(ca_key, "rb") as f:
        ca_private = serialization.load_pem_private_key(f.read(), None)
    with open(ca_crt, "rb") as f:
        ca_cert = x509.load_pem_x509_certificate(f.read())
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(x509.Name([
                   x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
               .issuer_name(ca_cert.subject)
               .public_key(key.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(minutes=5))
               .not_valid_after(now + datetime.timedelta(days=825)))
    san = []
    for ip in ips or []:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(str(ip).strip())))
        except ValueError:
            pass
    if san:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(san), critical=False)
    eku = (ExtendedKeyUsageOID.CLIENT_AUTH if client
           else ExtendedKeyUsageOID.SERVER_AUTH)
    builder = builder.add_extension(x509.ExtendedKeyUsage([eku]),
                                    critical=False)
    cert = builder.sign(ca_private, hashes.SHA256())
    crt, key_path = _cert_paths(common_name)
    _write_private(key_path, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    _write_private(crt, cert.public_bytes(serialization.Encoding.PEM))
    return crt, key_path


def ensure_ca():
    _load_or_create_ca()
    return CA_CRT


def issue_master_cert():
    if os.path.isfile(MASTER_CRT) and os.path.isfile(MASTER_KEY):
        return MASTER_CRT, MASTER_KEY
    crt, key = issue_cert("llama-rpc-master", client=True)
    os.replace(crt, MASTER_CRT)
    os.replace(key, MASTER_KEY)
    return MASTER_CRT, MASTER_KEY


def issue_peer_cert(machine):
    name = machine.get("name") or "peer"
    ips = [machine.get("ip")] if machine.get("ip") else []
    return issue_cert(f"llama-rpc-peer-{name}", ips=ips, client=False)


def cert_bundle(machine):
    crt, key = issue_peer_cert(machine)
    with open(crt, "rb") as f:
        cert = f.read()
    with open(key, "rb") as f:
        priv = f.read()
    with open(CA_CRT, "rb") as f:
        ca = f.read()
    return {"cert": cert.decode("utf-8", "replace"),
            "key": priv.decode("utf-8", "replace"),
            "ca": ca.decode("utf-8", "replace")}


def _peer_cert_ip_set(name):
    crt, _key = _cert_paths(f"llama-rpc-peer-{name}")
    try:
        from cryptography import x509
        with open(crt, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read())
        san = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName).value
        return {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
    except Exception:
        return set()


def ensure_peer_cert(machine):
    """Self-heal the peer mTLS certificate after an IP change.

    The peer cert's SAN is the machine IP; DHCP drift makes it invalid.
    Re-issue + install + restart HTTPS when the SAN no longer matches.
    No-op for plain-HTTP agents or when mTLS is off.
    """
    if not enabled() or not machine.get("agent_tls"):
        return {"ok": True, "skipped": True}
    ip = str(machine.get("ip") or "").strip()
    name = machine.get("name") or machine.get("id") or "peer"
    if not ip:
        return {"ok": False, "error": "machine has no ip"}
    if ip in _peer_cert_ip_set(name):
        return {"ok": True, "unchanged": True, "ip": ip}
    bundle = cert_bundle(machine)
    import agent_client
    agent_client.tls_install(machine, bundle["cert"], bundle["key"],
                             bundle["ca"])
    started = agent_client.tls_https_start(machine)
    return {"ok": bool(started.get("running")), "reissued": True, "ip": ip,
            "https": started}


def server_context(machine_name):
    from cryptography import x509  # noqa: F401  (import check)
    crt, key = _cert_paths(f"llama-rpc-peer-{machine_name}")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    ctx.load_verify_locations(CA_CRT)
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def client_context():
    issue_master_cert()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(MASTER_CRT, MASTER_KEY)
    ctx.load_verify_locations(CA_CRT)
    ctx.verify_mode = ssl.CERT_REQUIRED
    # Peer IPs can drift; the CA + client cert is the identity gate.
    ctx.check_hostname = False
    return ctx


# ---------------------------------------------------------------------------
# TCP proxy
# ---------------------------------------------------------------------------

def _relay(a, b):
    """Single-threaded bidirectional relay (one owner of each SSL object).

    The old design ran two `_pump` threads per connection, so one thread did
    `SSL_read` on a socket while another did `SSL_write` on the SAME `SSL*`.
    OpenSSL forbids concurrent use of one SSL object; on Linux the record
    scheduling usually hides it, but on Windows it corrupts/resets the stream
    mid-transfer — the "RPC load aborts only over mTLS" bug. Here a single
    thread relays both directions with non-blocking sockets + select, drains
    SSLSocket.pending() (select can't see those bytes), and half-closes
    properly (SHUT_WR on EOF instead of tearing the whole connection down).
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


class TLSProxy:
    """One listener; each accepted connection is bridged to a TCP target."""

    def __init__(self, listen_host, listen_port, target_host, target_port,
                 context, server_side, route_port=None):
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.target_host = target_host
        self.target_port = int(target_port) if target_port else None
        self.context = context
        self.server_side = bool(server_side)
        self.route_port = int(route_port) if route_port else None
        self._sock = None
        self._thread = None
        self._stop = threading.Event()

    def start(self):
        if self._sock is not None:
            return self
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((self.listen_host, self.listen_port))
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
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        target = None
        try:
            if self.server_side:
                conn = self.context.wrap_socket(conn, server_side=True)
                target_port = self.target_port
                if target_port is None:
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
            else:
                target = socket.create_connection(
                    (self.target_host, self.target_port), timeout=10)
                target = self.context.wrap_socket(
                    target, server_hostname=self.target_host)
                if self.route_port:
                    target.sendall(struct.pack("!H", self.route_port))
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


# master-side proxies: (peer_ip, rpc_port) -> TLSProxy
_LOCAL_PROXIES = {}
_LOCAL_LOCK = threading.Lock()


# Extra tunnel routes for remote-local llama-server HTTP ports (52000-52499).
# Filled by swap_manager.launch_plan(); None = no plan has run in this
# process yet, so refresh_local_proxies() builds one to recover the routes.
_HTTP_ROUTES = None


def reset_http_routes():
    global _HTTP_ROUTES
    with _LOCAL_LOCK:
        _HTTP_ROUTES = set()


def add_http_route(peer_ip, port):
    global _HTTP_ROUTES
    with _LOCAL_LOCK:
        if _HTTP_ROUTES is None:
            _HTTP_ROUTES = set()
        _HTTP_ROUTES.add(local_proxy_key(peer_ip, port))


def local_proxy_key(peer_ip, rpc_port):
    return (str(peer_ip), int(rpc_port))


def ensure_local_proxy(peer_ip, rpc_port):
    key = local_proxy_key(peer_ip, rpc_port)
    with _LOCAL_LOCK:
        existing = _LOCAL_PROXIES.get(key)
        if existing is not None:
            return existing
        p = TLSProxy("127.0.0.1", int(rpc_port), str(peer_ip),
                     TUNNEL_PORT, client_context(),
                     server_side=False, route_port=rpc_port)
        p.start()
        _LOCAL_PROXIES[key] = p
        return p


def stop_local_proxy(peer_ip, rpc_port):
    key = local_proxy_key(peer_ip, rpc_port)
    with _LOCAL_LOCK:
        p = _LOCAL_PROXIES.pop(key, None)
    if p:
        p.stop()


def stop_all_local_proxies():
    with _LOCAL_LOCK:
        items = list(_LOCAL_PROXIES.values())
        _LOCAL_PROXIES.clear()
    for p in items:
        p.stop()


def refresh_local_proxies():
    """Start proxies for every configured RPC endpoint, stop stale ones.

    Called at app startup and after config pushes. With security off it
    stops every proxy and returns.
    """
    if not enabled():
        stop_all_local_proxies()
        return {"enabled": False, "proxies": []}
    import config_loader as cfg
    import local_node
    import rpc_manager
    import swap_manager
    host_name = None
    try:
        host_name = swap_manager.load_settings().get("host_name")
    except Exception:
        pass
    if not host_name:
        for m in cfg.machines.all():
            if local_node.is_local(m):
                host_name = m.get("name")
                break
    wanted = {}
    try:
        for model in cfg.list_models():
            deployments = [model]
            for v in (model.get("variants") or []):
                try:
                    deployments.append(rpc_manager._resolve_variant(
                        model, v.get("label")))
                except Exception:
                    pass
            for dep in deployments:
                servers = dep.get("servers") or []
                if not servers:
                    continue
                # Mirror the launch path: it prepends the swap host before
                # splitting, so a config that lists only the peer (e.g.
                # servers: [winbox]) still yields that peer and a real RPC
                # port. Reading `servers` literally here saw no peer and
                # skipped the model, so the master proxy for its port was
                # never created → "Cannot reach an RPC peer".
                if host_name and host_name not in servers:
                    servers = [host_name] + servers
                _master, peers = rpc_manager._split_servers(
                    servers, host_name)
                if not peers:
                    continue
                ports = rpc_manager._model_rpc_ports(dep, peers)
                for p in peers:
                    for (pname, _gname), port in ports.items():
                        if pname == p.get("name") and p.get("ip"):
                            wanted[local_proxy_key(p["ip"], port)] = True
    except Exception as e:
        return {"enabled": True, "error": str(e), "proxies": []}
    if _HTTP_ROUTES is None:
        try:
            swap_manager.launch_plan()
        except Exception:
            pass
    with _LOCAL_LOCK:
        for k in (_HTTP_ROUTES or ()):
            wanted[k] = True
        stale = [k for k in _LOCAL_PROXIES if k not in wanted]
    for ip, port in stale:
        stop_local_proxy(ip, port)
    started = []
    for (ip, port) in wanted:
        try:
            ensure_local_proxy(ip, port)
            started.append({"ip": ip, "port": port,
                            "tls_port": tls_port_for(port)})
        except Exception as e:
            started.append({"ip": ip, "port": port, "error": str(e)})
    return {"enabled": True, "proxies": started}


def status():
    with _LOCAL_LOCK:
        proxies = [{"ip": k[0], "port": k[1], "tls_port": TUNNEL_PORT}
                   for k in _LOCAL_PROXIES]
    return {"enabled": enabled(), "proxies": proxies,
            "tunnel_port": TUNNEL_PORT,
            "ca": os.path.isfile(CA_CRT),
            "master_cert": os.path.isfile(MASTER_CRT)}
