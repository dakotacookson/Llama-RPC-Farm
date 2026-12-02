"""Creating a model/variant turns it ON in Access for that restricted key."""
import types

from routes import models as m


def _req():
    return types.SimpleNamespace(scope={})


def test_new_variant_is_granted_to_creator(monkeypatch):
    monkeypatch.setattr(m.access, "request_key", lambda r: "tok")
    monkeypatch.setattr(m.access, "request_token_from_scope", lambda s: "")
    monkeypatch.setattr(m.access, "key_record", lambda t: {
        "models": {"base"}, "admin": False, "unrestricted": False})
    data = {"access_keys": {"tok": {"name": "u", "models": ["base"]}}}
    dumped = []
    monkeypatch.setattr(m, "_load_settings_yaml_preserving", lambda p: data)
    monkeypatch.setattr(m, "_dump_settings_yaml_preserving",
                        lambda d, p: dumped.append(True))
    m._grant_models_to_current_key(_req(), ["base--variant"])
    assert data["access_keys"]["tok"]["models"] == ["base", "base--variant"]
    assert dumped


def test_grant_skipped_for_admin_or_unrestricted(monkeypatch):
    monkeypatch.setattr(m.access, "request_key", lambda r: "tok")
    monkeypatch.setattr(m.access, "request_token_from_scope", lambda s: "")
    dumped = []
    monkeypatch.setattr(m, "_dump_settings_yaml_preserving",
                        lambda d, p: dumped.append(True))
    for rec in ({"admin": True, "unrestricted": True},
                {"admin": False, "unrestricted": True},
                {"admin": False, "unrestricted": False, "models": None}):
        monkeypatch.setattr(m.access, "key_record", lambda t, rec=rec: rec)
        m._grant_models_to_current_key(_req(), ["base--x"])
    assert not dumped


def test_grant_skipped_without_key(monkeypatch):
    monkeypatch.setattr(m.access, "request_key", lambda r: "")
    monkeypatch.setattr(m.access, "request_token_from_scope", lambda s: "")
    dumped = []
    monkeypatch.setattr(m, "_dump_settings_yaml_preserving",
                        lambda d, p: dumped.append(True))
    m._grant_models_to_current_key(_req(), ["base--x"])
    assert not dumped
