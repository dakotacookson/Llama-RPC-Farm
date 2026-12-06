"""Packaged (frozen) self-update: the branch used to return None. It must
download the platform binary, verify it against the signed release
checksums, replace the executable, and restart."""
import io
import os
import sys

import pytest

import release_verify
import routes.install as inst


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    exe = tmp_path / "llama-rpc-farm-linux-x86_64"
    exe.write_bytes(b"old" * 10)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(inst, "_app_release_info", lambda: {
        "asset": "llama-rpc-farm-linux-x86_64", "url": "https://x/bin",
        "version": "9.9.9"})
    new = b"N" * (2 * 1024 * 1024)
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout=0: io.BytesIO(new))
    restarts = []
    monkeypatch.setattr(inst, "_restart_app_binary",
                        lambda: restarts.append(1))
    return exe, new, restarts


def test_verified_binary_replaces_exe(frozen, monkeypatch):
    exe, new, restarts = frozen
    seen = []
    monkeypatch.setattr(release_verify, "verify_file",
                        lambda v, a, p, **kw: seen.append((v, a)))
    res = inst._update_app_binary()
    assert res["ok"] is True and res["version"] == "9.9.9"
    assert seen == [("9.9.9", "llama-rpc-farm-linux-x86_64")]
    assert exe.read_bytes() == new
    assert os.path.exists(str(exe) + ".old")


def test_unverified_binary_is_refused(frozen, monkeypatch):
    exe, _new, restarts = frozen

    def bad(*a, **kw):
        raise release_verify.ReleaseVerifyError("checksum mismatch")
    monkeypatch.setattr(release_verify, "verify_file", bad)
    res = inst._update_app_binary()
    assert res["ok"] is False and "mismatch" in res["detail"]
    assert exe.read_bytes() == b"old" * 10
    assert not restarts
    leftovers = [n for n in os.listdir(exe.parent) if n.startswith(".farm-update-")]
    assert leftovers == []
