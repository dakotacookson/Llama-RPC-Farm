"""settings.yaml (farm settings + access keys) is edited from worker threads
and async routes; every load..dump holds settings_store.SETTINGS_LOCK, so
concurrent edits never undo each other (e.g. an admin revoke vs. an SSO
login upsert)."""
import contextlib
import threading

import pytest

import settings_store
from routes import assistant as A


def _hammer(n_owners=12, rounds=4):
    def run(i):
        for r in range(rounds):
            A._save_cloud_models([{"name": f"m{i}-{r}", "capabilities": []}], f"owner{i}")
    ts = [threading.Thread(target=run, args=(i,)) for i in range(n_owners)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    settings_store._SETTINGS_CACHE.clear()
    d = settings_store._load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
    return set((d.get("ollama_user_models") or {}).keys())


def test_concurrent_settings_writers_lose_nothing():
    got = _hammer()
    assert got == {f"owner{i}" for i in range(12)}, f"lost: {12 - len(got)} owners"


def test_without_the_lock_writes_are_lost(monkeypatch):
    """Guards the guard: proves the test above can fail."""
    monkeypatch.setattr(settings_store, "SETTINGS_LOCK", contextlib.nullcontext())
    lost_any = False
    for _ in range(8):
        settings_store._SETTINGS_CACHE.clear()
        settings_store._dump_settings_yaml_preserving({}, settings_store.SETTINGS_FILE)
        settings_store._SETTINGS_CACHE.clear()
        if len(_hammer()) < 12:
            lost_any = True
            break
    if not lost_any:
        pytest.skip("race did not reproduce on this machine")
