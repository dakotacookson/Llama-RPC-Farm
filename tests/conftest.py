"""Pytest config: make `src/` importable.

Most tests target pure logic (port allocation, command building, device
mapping, script generation) and never touch the network.
"""
import os
import sys
import types

# put src/ on the path so `import rpc_manager` works from the tests dir
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import pytest

# Never let a developer's live config/runtime.env change test behavior.
os.environ.setdefault("FARM_SKIP_RUNTIME_ENV", "1")
# No background agent-token rotation during tests (would touch live peers).
os.environ["FARM_ROTATE_SHARED_AGENT_TOKENS"] = "0"
# IP-heal re-push must never write swap files from a unit test; the
# dedicated test re-enables it and stubs the push.
os.environ["FARM_IP_REPUSH_DISABLE"] = "1"
# Vault key files go to a throw-away dir, never the developer's ~/.config.
import tempfile as _tempfile
os.environ["FARM_VAULT_KEY_DIR"] = _tempfile.mkdtemp(prefix="farm-vault-key-")


class _FakeMachines:
    """Resolves machine names to dicts from an in-memory map, mimicking
    config_loader's machines.require/get/all. Lets tests build peer
    lists by name without the real config files."""
    def __init__(self, by_name):
        self._by = by_name
    def require(self, name):
        if name not in self._by:
            raise ValueError(f"machine '{name}' not found")
        return self._by[name]
    def get(self, name):
        return self._by.get(name)
    def all(self):
        return list(self._by.values())


@pytest.fixture
def stub_cfg(monkeypatch):
    """Patch rpc_manager.cfg.machines with an in-memory map. Returns a
    dict you populate with machine-name -> machine-dict before calling
    code that resolves machines by name."""
    import rpc_manager
    by_name = {}
    fake = types.SimpleNamespace(machines=_FakeMachines(by_name))
    monkeypatch.setattr(rpc_manager, "cfg", fake)
    return by_name


@pytest.fixture(autouse=True)
def _default_engine_llama_cpp(monkeypatch, tmp_path):
    """Engine determinism: every test reads engine from an ISOLATED
    settings file defaulting to llama_cpp, not the farm's live
    config/settings.yaml.

    Before this fixture the engine leaked from the live settings, so the
    suite silently changed behavior when the operator switched engines.
    Tests that need a specific engine write it into their own
    settings_file fixture (which monkeypatches SETTINGS_FILE AFTER this
    fixture, so the test's file wins). Tests that patch load_settings
    directly also win (their setattr runs later)."""
    import engine_registry
    default = tmp_path / "settings.yaml"
    default.write_text("engine: llama_cpp\n")
    monkeypatch.setattr(engine_registry, "SETTINGS_FILE", str(default))


@pytest.fixture(autouse=True)
def _isolate_settings_store(monkeypatch, tmp_path):
    """Keep settings_store / model_sync away from the live settings.yaml."""
    import settings_store
    isolated = tmp_path / "settings-store.yaml"
    isolated.write_text("engine: llama_cpp\n", encoding="utf-8")
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", str(isolated))


@pytest.fixture(autouse=True)
def _isolate_vault(monkeypatch, tmp_path):
    """Per-person vault spaces are created on demand: point them at a tmp
    vault so no test makes folders in a real Obsidian vault."""
    import memory_spaces
    vault = tmp_path / "obsidian-vault"
    vault.mkdir(exist_ok=True)
    monkeypatch.setattr(memory_spaces, "vault_root", lambda: str(vault))
    memory_spaces._PERSON_CACHE.clear()


@pytest.fixture(autouse=True)
def _isolate_activity_log(monkeypatch, tmp_path):
    """The memory activity feed lives in ~/.llama-rpc-farm: keep tests (and
    activity.reset()) away from the live log."""
    from farm_addons import activity
    monkeypatch.setattr(activity, "_PATH", str(tmp_path / "activity.jsonl"))
    monkeypatch.setattr(activity, "_REV_PATH", str(tmp_path / "activity.rev"))


@pytest.fixture(autouse=True)
def _isolate_farm_addons(monkeypatch, tmp_path):
    """Never let tests write into the live Farm Addons stores.

    The skills store ignores FARM_ADDONS_CONFIG_DIR (it resolves via
    FARM_ADDONS_SKILLS_DIR / Settings / the app's real ``.skills``), so a
    test that only isolated the config dir still polluted the operator's
    skills (e.g. code-review-alpha/beta). Point every addon store at a
    per-test tmp dir instead.
    """
    base = tmp_path / "farm_addons"
    (base / "skills").mkdir(parents=True, exist_ok=True)
    (base / "logs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(base))
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(base / "skills"))
    monkeypatch.setenv("FARM_ADDONS_LOG_DIR", str(base / "logs"))


@pytest.fixture(autouse=True)
def _isolate_access_settings(monkeypatch, tmp_path):
    """Never let tests read the developer's live config/settings.yaml.

    Access keys, private-model flags, and theme state are per-install
    data; a test suite that silently changes behavior based on whose
    machine it runs on is not a test. Empty settings = pre-Access farm
    (gate open) for every test. A test that needs keys patches this
    fixture's file or access.access_keys directly."""
    import access
    isolated = tmp_path / "access-settings.yaml"
    isolated.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(isolated))
    monkeypatch.setattr(access, "_settings_path", lambda: str(isolated))

@pytest.fixture(autouse=True)
def _reset_login_throttle():
    """The login throttle is process-global; one test's failed logins
    must not lock out the next test's user."""
    try:
        import routes.auth as _auth
        _auth._login_fail.clear()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _isolated_home(request, tmp_path_factory, monkeypatch):
    """Point HOME at a throwaway dir for every test. llama-swap's config and
    scripts live under ~/.config/llama-swap; any route that ends in a swap
    push (hardware detect, machine edits) would otherwise overwrite the
    developer's LIVE farm config. On 2026-12-29 one did: an empty model list
    went live and llama-swap unloaded every model.
    tests/installer is exempt: it reads HOME once at import and runs on a
    fake filesystem (pyfakefs stubs), so it never reaches a real swap push."""
    if f"{os.sep}installer{os.sep}" in str(request.node.fspath):
        return
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture(autouse=True)
def _no_live_swap_push_from_access_saves(monkeypatch):
    """Access saves rebuild llama-swap's config in a background thread (routes.views._access_save_autopush).
    In a test that rebuild would write the developer's LIVE llama-swap config, so it is a no-op here."""
    try:
        import routes.views as _views
        monkeypatch.setattr(_views, "_access_save_autopush", lambda: None)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_real_upstream_key(monkeypatch):
    """Config pushes in tests build the secrets sidecar, which asks the vault for the farm's
    model-server key; unpatched, the first one minted a key into the real .env encrypted with the
    test's vault key. A fixed cached key keeps tests away from the real vault."""
    import secrets_vault
    monkeypatch.setattr(secrets_vault, "_UPSTREAM_KEY", "sk-farm-up-tests")
