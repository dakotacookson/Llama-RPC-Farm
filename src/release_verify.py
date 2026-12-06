"""Signed release checksums for self-updates.

CI (rolling-main.yml) writes SHA256SUMS.txt over every release asset and signs
it with Ed25519 into SHA256SUMS.sig. Updates (app wheel, agent wheel, agent
binary) must match an entry in a correctly signed SHA256SUMS.txt before they
are installed; a swapped release asset or a tampered download is refused.

The public key is built in (same value as release-signing-public.pem at the
repo root; a test keeps them equal), so a compromised download host cannot
also supply the key.
"""
import hashlib
import os
import threading
import time
import urllib.request

RELEASE_PUBLIC_KEY = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAhhPbB51OdaZLx9yucUs8QmZ8SsxWArH/YBFoe/laatM=
-----END PUBLIC KEY-----
"""

_REPO = "dakotacookson/Llama-RPC-Farm"
_CACHE = {}
_LOCK = threading.Lock()
_TTL = 600


class ReleaseVerifyError(RuntimeError):
    pass


def parse_sums(text):
    """sha256sum output -> {basename: hex}."""
    out = {}
    for line in str(text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            continue
        try:
            int(parts[0], 16)
        except ValueError:
            continue
        name = parts[1].lstrip("*").strip()
        out[os.path.basename(name)] = parts[0].lower()
    return out


def verify_signature(sums, sig, public_key=RELEASE_PUBLIC_KEY):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    try:
        load_pem_public_key(public_key).verify(sig, sums)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "llama-rpc-farm"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def signed_sums(version, repo=_REPO, fetch=_fetch,
                public_key=RELEASE_PUBLIC_KEY):
    """{asset: sha256} from the release's signed SHA256SUMS.txt."""
    key = (repo, str(version))
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    base = f"https://github.com/{repo}/releases/download/release-{version}"
    try:
        sums = fetch(f"{base}/SHA256SUMS.txt")
        sig = fetch(f"{base}/SHA256SUMS.sig")
    except Exception as e:
        raise ReleaseVerifyError(
            f"release {version} has no signed checksums ({e}); refusing to "
            "install") from e
    if not verify_signature(sums, sig, public_key):
        raise ReleaseVerifyError(
            f"release {version} checksum signature is invalid; refusing to "
            "install")
    table = parse_sums(sums.decode("utf-8", "replace"))
    with _LOCK:
        _CACHE[key] = (now, table)
    return table


def expected_sha256(version, asset, **kw):
    want = signed_sums(version, **kw).get(os.path.basename(asset))
    if not want:
        raise ReleaseVerifyError(
            f"{asset} is not listed in release {version}'s signed checksums; "
            "refusing to install")
    return want


def verify_bytes(version, asset, data, **kw):
    want = expected_sha256(version, asset, **kw)
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise ReleaseVerifyError(f"{asset} checksum mismatch; refusing to install")
    return got


def verify_file(version, asset, path, **kw):
    want = expected_sha256(version, asset, **kw)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != want:
        raise ReleaseVerifyError(f"{asset} checksum mismatch; refusing to install")
    return want
