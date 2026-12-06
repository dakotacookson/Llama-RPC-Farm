"""Login throttle and hashed session storage (security audit follow-up)."""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import secrets_vault
import routes.auth as auth


def test_throttle_per_user(monkeypatch):
    monkeypatch.setattr(auth, "_LOGIN_MAX_PER_USER", 3)
    for i in range(3):
        assert auth._login_retry_after(f"10.0.0.{i}", "Alice", now=100) == 0
        auth._login_failed(f"10.0.0.{i}", "alice", now=100)
    assert auth._login_retry_after("10.0.0.9", "alice", now=101) > 0
    # window expires
    assert auth._login_retry_after(
        "10.0.0.9", "alice", now=100 + auth._LOGIN_WINDOW + 1) == 0


def test_throttle_per_ip_and_success_clears_user(monkeypatch):
    monkeypatch.setattr(auth, "_LOGIN_MAX_PER_IP", 2)
    auth._login_failed("10.0.0.1", "a", now=50)
    auth._login_failed("10.0.0.1", "b", now=50)
    assert auth._login_retry_after("10.0.0.1", "c", now=51) > 0
    auth._login_succeeded("a")
    assert ("user", "a") not in auth._login_fail


def _vault(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets_vault, "ENV_PATH", str(tmp_path / "v.env"))
    monkeypatch.delenv("FARM_SECRET_KEY", raising=False)
    monkeypatch.delenv("FARM_SALT", raising=False)
    for k in list(os.environ):
        if k.startswith("WEB_SESSION_"):
            monkeypatch.delenv(k, raising=False)


def test_session_id_never_stored(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    sid = "raw-session-id-abc123"
    secrets_vault.set_web_session(sid, "alice")
    text = (tmp_path / "v.env").read_text()
    assert sid not in text
    assert "WEB_SESSION_H" in text
    assert secrets_vault.get_web_session(sid) == "alice"
    assert secrets_vault.get_web_session("other") is None
    secrets_vault.delete_web_session(sid)
    assert secrets_vault.get_web_session(sid) is None


def test_purge_drops_legacy_and_expired(tmp_path, monkeypatch):
    import datetime as dt
    _vault(tmp_path, monkeypatch)
    secrets_vault.set_web_session("keep-me", "alice")
    old = (dt.datetime.now() - dt.timedelta(days=40)).isoformat()
    secrets_vault.set_env_value(
        secrets_vault._session_env_key("old"),
        secrets_vault.encrypt_value(f"bob|{old}"))
    secrets_vault.set_env_value(
        "WEB_SESSION_legacyrawsid",
        secrets_vault.encrypt_value(f"bob|{dt.datetime.now().isoformat()}"))
    assert secrets_vault.purge_web_sessions() == 2
    text = (tmp_path / "v.env").read_text()
    assert "legacyrawsid" not in text
    assert secrets_vault.get_web_session("keep-me") == "alice"
    assert "WEB_SESSION_legacyrawsid" not in os.environ


# ---------------- vault key file ----------------

def test_new_vault_key_lives_outside_env(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    monkeypatch.setenv("FARM_VAULT_KEY_DIR", str(tmp_path / "keys"))
    enc = secrets_vault.encrypt_value("hello")
    env_text = (tmp_path / "v.env").read_text() if (tmp_path / "v.env").exists() else ""
    assert "FARM_SECRET_KEY" not in env_text
    kp = secrets_vault.vault_key_path()
    assert kp.startswith(str(tmp_path / "keys"))
    assert oct(os.stat(kp).st_mode & 0o777) == "0o600"
    assert secrets_vault.decrypt_value(enc) == "hello"


def test_legacy_env_key_is_migrated(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    _vault(tmp_path, monkeypatch)
    monkeypatch.setenv("FARM_VAULT_KEY_DIR", str(tmp_path / "keys"))
    key = Fernet.generate_key().decode()
    enc = Fernet(key.encode()).encrypt(b"secret").decode()
    (tmp_path / "v.env").write_text(f"FARM_SECRET_KEY={key}\nX_ENC={enc}\n")
    monkeypatch.setenv("FARM_SECRET_KEY", key)   # as load_dotenv would
    assert secrets_vault.decrypt_value(enc) == "secret"
    assert "FARM_SECRET_KEY" not in (tmp_path / "v.env").read_text()
    assert open(secrets_vault.vault_key_path()).read().strip() == key
    assert "FARM_SECRET_KEY" not in os.environ
    assert secrets_vault.decrypt_value(enc) == "secret"


def test_conflicting_key_file_never_overwritten(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    _vault(tmp_path, monkeypatch)
    monkeypatch.setenv("FARM_VAULT_KEY_DIR", str(tmp_path / "keys"))
    other = Fernet.generate_key().decode()
    os.makedirs(tmp_path / "keys")
    with open(secrets_vault.vault_key_path(), "w") as f:
        f.write(other)
    key = Fernet.generate_key().decode()
    (tmp_path / "v.env").write_text(f"FARM_SECRET_KEY={key}\n")
    enc = Fernet(key.encode()).encrypt(b"s").decode()
    assert secrets_vault.decrypt_value(enc) == "s"
    assert open(secrets_vault.vault_key_path()).read().strip() == other
    assert "FARM_SECRET_KEY" in (tmp_path / "v.env").read_text()
