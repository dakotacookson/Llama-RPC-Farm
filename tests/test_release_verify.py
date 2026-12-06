"""Signed release checksums gate every self-update download."""
import hashlib
import os

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

import release_verify as rv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _release(files):
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    sums = "".join(f"{hashlib.sha256(b).hexdigest()}  ./dist/{n}\n"
                   for n, b in files.items()).encode()
    sig = priv.sign(sums)
    served = {"SHA256SUMS.txt": sums, "SHA256SUMS.sig": sig}
    fetch = lambda url: served[url.rsplit("/", 1)[1]]
    return pub, fetch, served


@pytest.fixture(autouse=True)
def _no_cache():
    rv._CACHE.clear()
    yield
    rv._CACHE.clear()


def test_bundled_key_matches_repo_pem():
    with open(os.path.join(ROOT, "release-signing-public.pem"), "rb") as f:
        assert f.read().strip() == rv.RELEASE_PUBLIC_KEY.strip()


def test_matching_asset_verifies():
    data = b"wheel-bytes"
    pub, fetch, _ = _release({"a.whl": data})
    assert rv.verify_bytes("1.0", "a.whl", data, fetch=fetch,
                           public_key=pub) == hashlib.sha256(data).hexdigest()


def test_tampered_asset_refused():
    pub, fetch, _ = _release({"a.whl": b"good"})
    with pytest.raises(rv.ReleaseVerifyError, match="mismatch"):
        rv.verify_bytes("1.0", "a.whl", b"evil", fetch=fetch, public_key=pub)


def test_unlisted_asset_refused():
    pub, fetch, _ = _release({"a.whl": b"good"})
    with pytest.raises(rv.ReleaseVerifyError, match="not listed"):
        rv.expected_sha256("1.0", "b.whl", fetch=fetch, public_key=pub)


def test_forged_sums_refused():
    pub, fetch, served = _release({"a.whl": b"good"})
    served["SHA256SUMS.txt"] = (hashlib.sha256(b"evil").hexdigest()
                                + "  a.whl\n").encode()
    with pytest.raises(rv.ReleaseVerifyError, match="signature"):
        rv.verify_bytes("1.0", "a.whl", b"evil", fetch=fetch, public_key=pub)


def test_missing_sums_refused():
    def fetch(url):
        raise OSError("404")
    with pytest.raises(rv.ReleaseVerifyError, match="no signed checksums"):
        rv.signed_sums("1.0", fetch=fetch)
