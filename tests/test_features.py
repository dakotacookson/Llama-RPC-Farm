"""Feature flags: settings.yaml features: + env override."""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import features
import settings_store


def _point_at(monkeypatch, tmp_path, body):
    path = tmp_path / "settings.yaml"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", str(path))


def test_default_assistant_on(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path, "engine: llama_cpp\n")
    monkeypatch.delenv("FARM_ASSISTANT_ENABLED", raising=False)
    assert features.assistant_enabled() is True


def test_settings_flag_off(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path,
              "features:\n  assistant: false\n")
    monkeypatch.delenv("FARM_ASSISTANT_ENABLED", raising=False)
    assert features.assistant_enabled() is False


def test_env_overrides_settings(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path,
              "features:\n  assistant: true\n")
    monkeypatch.setenv("FARM_ASSISTANT_ENABLED", "0")
    assert features.assistant_enabled() is False
    monkeypatch.setenv("FARM_ASSISTANT_ENABLED", "1")
    assert features.assistant_enabled() is True
