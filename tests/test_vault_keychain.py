"""Phase 10: the standalone vault key lives in the OS keychain when usable."""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import vault_keychain as V  # noqa: E402


class FakeKC(V.Backend):
    name = "fake-keychain"

    def __init__(self, broken=False):
        self.store, self.broken, self.calls = {}, broken, 0

    def get(self, account):
        self.calls += 1
        return self.store.get(account, "")

    def set(self, account, secret):
        if self.broken:
            raise OSError("locked")
        self.store[account] = secret


def _io(tmp_path):
    p = tmp_path / "vault.key"
    return (p, lambda: p.read_text().strip() if p.exists() else "",
            lambda v: p.write_text(v + "\n"), lambda: p.unlink())


def test_new_install_puts_the_key_in_the_keychain_and_no_file(tmp_path):
    p, r, w, rm = _io(tmp_path)
    kc = FakeKC()
    key, where = V.resolve("acct", r, w, rm, lambda: "K1", kc)
    assert (key, where) == ("K1", "fake-keychain")
    assert kc.store == {"acct": "K1"} and not p.exists()
    assert V.resolve("acct", r, w, rm, lambda: "K2", kc) == ("K1", "fake-keychain")


def test_existing_file_key_moves_into_the_keychain(tmp_path):
    p, r, w, rm = _io(tmp_path)
    p.write_text("OLD\n")
    kc = FakeKC()
    assert V.resolve("acct", r, w, rm, lambda: "NEW", kc) == ("OLD", "fake-keychain")
    assert kc.store["acct"] == "OLD" and not p.exists()


def test_a_different_keychain_key_never_discards_the_file_key(tmp_path):
    p, r, w, rm = _io(tmp_path)
    p.write_text("FILEKEY\n")
    kc = FakeKC()
    kc.store["acct"] = "OTHER"
    key, where = V.resolve("acct", r, w, rm, lambda: "X", kc)
    assert key == "FILEKEY" and p.exists() and "differs" in where


def test_unusable_keychain_falls_back_to_the_file(tmp_path):
    p, r, w, rm = _io(tmp_path)
    key, where = V.resolve("acct", r, w, rm, lambda: "K", FakeKC(broken=True))
    assert (key, where) == ("K", "file") and p.read_text().strip() == "K"
    key, where = V.resolve("acct", r, w, rm, lambda: "Z", None)
    assert (key, where) == ("K", "file")


def test_keychain_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("FARM_VAULT_KEYCHAIN", "off")
    assert V.detect() is None


def test_no_secret_tool_means_no_keychain_on_linux(monkeypatch):
    monkeypatch.delenv("FARM_VAULT_KEYCHAIN", raising=False)
    monkeypatch.setattr(V.sys, "platform", "linux")
    monkeypatch.setattr(V.shutil, "which", lambda n: None)
    assert V.detect() is None


def test_standalone_vault_uses_the_keychain_once_per_process(monkeypatch, tmp_path):
    import secrets_vault as SV
    import standalone
    kc = FakeKC()
    monkeypatch.setattr(V, "detect", lambda: kc)
    monkeypatch.setattr(standalone, "enabled", lambda: True)
    monkeypatch.setenv("FARM_VAULT_KEY_DIR", str(tmp_path))
    monkeypatch.delenv("FARM_SECRET_KEY", raising=False)
    SV._FERNET_CACHE.clear()
    tok = SV.encrypt_value("secret")
    calls = kc.calls
    for _ in range(5):
        assert SV.decrypt_value(tok) == "secret"
    assert kc.calls == calls, "the key is cached, not re-read from the keychain"
    assert SV.VAULT_KEY_STORE == "fake-keychain"
    assert not any(f.endswith(".key") for f in os.listdir(tmp_path))
    SV._FERNET_CACHE.clear()
    SV.VAULT_KEY_STORE = ""
