"""Trust the farm's own local CA for loopback self-calls.

When the farm is served over HTTPS with the certs from ``scripts/farm-tls.sh``,
the CA is not in the system trust store. In-process callers that dial
``https://127.0.0.1:<port>`` must verify against ``FARM_TLS_CA`` or they fail
with ``CERTIFICATE_VERIFY_FAILED``. Plain-HTTP farms need no context.
"""
import os
import ssl


def https_enabled() -> bool:
    return bool((os.environ.get("FARM_TLS_CERT") or "").strip())


def ca_file() -> str:
    path = (os.environ.get("FARM_TLS_CA") or "").strip()
    return path if path and os.path.isfile(path) else ""


def ssl_context():
    """SSLContext trusting the local CA, or None to fall back to defaults."""
    ca = ca_file()
    if not ca:
        return None
    try:
        return ssl.create_default_context(cafile=ca)
    except (ssl.SSLError, OSError):
        return None


def urlopen_kwargs() -> dict:
    """Extra kwargs for urllib.request.urlopen (empty when no CA)."""
    ctx = ssl_context()
    return {"context": ctx} if ctx is not None else {}


def loopback_base(port) -> str:
    scheme = "https" if https_enabled() else "http"
    return f"{scheme}://127.0.0.1:{port}"
