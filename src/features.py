"""Farm-wide feature flags.

Source of truth is settings.yaml ``features:`` (a flat name->bool map).
An environment override may be set for deployments, e.g.
``FARM_ASSISTANT_ENABLED=0``. Missing keys fall back to the code default.
"""
import os

import settings_store

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _settings_flag(name: str, default: bool) -> bool:
    try:
        data = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE)
        feats = data.get("features") or {}
        if isinstance(feats, dict) and name in feats:
            return bool(feats[name])
    except Exception:
        pass
    return default


def assistant_enabled() -> bool:
    env = os.environ.get("FARM_ASSISTANT_ENABLED")
    if env is not None:
        val = env.strip().lower()
        if val in _TRUE:
            return True
        if val in _FALSE:
            return False
    return _settings_flag("assistant", True)
