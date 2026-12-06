"""Standalone sidecar mode (SPEC-COMPANION-STANDALONE-MODE-001, phases 1-3).

Covers: the capability registry, the environment profile (loopback, random
ports, no gateway/TLS/service install), the stable-profile-key vs per-launch
token split (history must survive a restart with a new token), the DNS
rebinding host guard, server-only paths being absent (404) while Harness
boot paths stay reachable, and farm mode being unchanged.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import access  # noqa: E402
import standalone  # noqa: E402

# Paths the Harness (web GUI in the companion + TUI) needs at boot.
HARNESS_BOOT_PATHS = [
    "/api/assistant/config", "/api/assistant/chats", "/api/assistant/settings",
    "/api/assistant/commands", "/api/settings", "/api/themes",
    "/api/addons/skills", "/api/addons/mcp/servers", "/api/models/icons",
    "/api/accordion",
]

SERVER_ONLY_PATHS = [
    ("/api/machines", "cluster"), ("/api/machines/aibox1", "cluster"),
    ("/api/discover", "cluster"), ("/api/groups", "cluster"),
    ("/api/rpc-map", "cluster"), ("/api/rpc/stop-all", "cluster"),
    ("/api/fs/browse", "cluster"), ("/ws/flow/sched", "cluster"),
    ("/api/start-all", "cluster"),
    ("/api/swap/status", "serving"), ("/api/swap-groups", "serving"),
    ("/api/launch", "serving"), ("/api/stats", "serving"),
    ("/api/usage", "serving"), ("/ws/logs/stream", "serving"),
    ("/api/models", "models"), ("/api/models/m1/tune/start", "models"),
    ("/api/downloads", "models"), ("/api/hf/search", "models"),
    ("/img-proxy", "models"),
    ("/api/install-llama-cpp", "engines"), ("/api/tools/install", "engines"),
    ("/api/chat", "tests"), ("/api/chat/models", "tests"),
    ("/api/decision/models", "tests"),
    ("/api/views", "access"), ("/api/views/keys/reveal", "access"),
    ("/api/users", "access"), ("/api/onboarding/status", "access"),
    ("/api/setup/status", "access"), ("/api/companion/pair", "access"),
    ("/api/endpoints", "access"), ("/api/restart", "access"),
    ("/api/auth/sso/config", "access"),
    ("/api/terminal/status", "code_terminals"), ("/ws/terminal", "code_terminals"),
]


@pytest.fixture
def farm_mode(monkeypatch):
    monkeypatch.delenv("FARM_MODE", raising=False)
    standalone._PROFILE.clear()
    yield
    standalone._PROFILE.clear()


@pytest.fixture
def sa(monkeypatch, tmp_path):
    """Standalone mode on a tmp data dir with ONE settings file shared by
    settings_store and access (as in production)."""
    import settings_store
    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    settings = data / "config" / "settings.yaml"
    settings.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("FARM_MODE", "standalone")
    monkeypatch.setenv("LLAMA_FARM_DATA_DIR", str(data))
    monkeypatch.setenv(standalone.TOKEN_ENV, "launch-token-one")
    monkeypatch.setenv("FARM_UI_PORT", "51234")
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", str(settings))
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(settings))
    monkeypatch.setattr(access, "_settings_path", lambda: str(settings))
    standalone._PROFILE.clear()
    standalone.ensure_profile()
    yield data
    standalone._PROFILE.clear()


@pytest.fixture
def client(sa):
    from fastapi.testclient import TestClient
    import app as app_module
    # Loopback base URL: the host guard refuses TestClient's "testserver".
    return TestClient(app_module.app, base_url="http://127.0.0.1")


def _auth(token="launch-token-one"):
    return {"Authorization": f"Bearer {token}"}


# ---------------- capability registry ------------------------------------

def test_farm_mode_has_every_capability(farm_mode):
    assert standalone.mode() == "farm"
    assert all(standalone.capabilities().values())
    for path, _cap in SERVER_ONLY_PATHS:
        assert standalone.denied_capability(path) == ""


@pytest.mark.parametrize("path,cap", SERVER_ONLY_PATHS)
def test_server_only_paths_map_to_capability(sa, path, cap):
    assert standalone.denied_capability(path) == cap


@pytest.mark.parametrize("path", HARNESS_BOOT_PATHS + [
    "/api/assistant/chat", "/api/assistant/companion/harness/ws",
    "/api/addons/terminal/artifacts", "/api/models/icons/resolve",
    "/api/audio", "/api/auth/me", "/api/auth/logout", "/api/app-version",
    "/api/views/whoami", "/api/host-deps", "/mcp", "/skills", "/prompts",
    "/agents", "/static/app.js", "/",
])
def test_standalone_keeps_harness_paths(sa, path):
    assert standalone.denied_capability(path) == ""


def test_every_capability_tab_is_a_real_nav_tab():
    """The GUI hides tabs by these ids; a typo would silently leave a
    server-only tab visible."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "ui", "templates", "index.html"),
              encoding="utf-8") as f:
        html = f.read()
    for cap, tabs in standalone.capability_tabs().items():
        for tab in tabs:
            assert f'data-tab="{tab}"' in html, (cap, tab)


def test_features_mask(sa):
    feats = access.features_for_record({"admin": True})
    assert feats["mode"] == "standalone"
    assert not any(feats["capabilities"].values())
    assert not any(feats["surfaces"].values())
    # Harness + addons stay on for the local admin
    assert feats["assistant"] is True
    assert all(feats["addons"].values())


def test_features_unchanged_on_farm(farm_mode):
    feats = access.features_for_record({"admin": True})
    assert feats["mode"] == "farm"
    assert all(feats["capabilities"].values())
    assert all(feats["surfaces"].values())


# ---------------- environment profile ------------------------------------

def test_prepare_env_forces_loopback_profile(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MODE", "standalone")
    monkeypatch.setenv("LLAMA_FARM_DATA_DIR", str(tmp_path / "d"))
    for k in ("FARM_UI_PORT", "FARM_ADDONS_HTTP_PORT", standalone.TOKEN_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FARM_ADDONS_HTTP_PORT", "8198")        # farm default
    monkeypatch.setenv("FARM_PROVIDER_BRIDGE_PORT", "8197")    # farm default
    monkeypatch.setenv("LLAMA_FARM_HOST", "0.0.0.0")
    monkeypatch.setenv("FARM_TLS_CERT", "/x/cert.pem")
    monkeypatch.setenv("FARM_PUBLIC_URL", "https://farm.example")
    standalone.prepare_env()
    env = os.environ
    assert env["LLAMA_FARM_HOST"] == "127.0.0.1"
    assert env["FARM_ADDONS_HTTP_BIND"] == "127.0.0.1"
    assert env["FARM_UI_PORT"] == env["LLAMA_FARM_PORT"]
    assert env["FARM_ADDONS_HTTP_PORT"] != "8198"
    assert env["FARM_PROVIDER_BRIDGE_PORT"] != "8197"
    assert env["FARM_GATEWAY_DISABLE"] == "1"
    assert env["LLAMA_FARM_NO_SERVICE"] == "1"
    assert "FARM_TLS_CERT" not in env and "FARM_PUBLIC_URL" not in env
    assert len(env[standalone.TOKEN_ENV]) >= 32
    assert os.path.isdir(tmp_path / "d")


def test_prepare_env_noop_on_farm(farm_mode, monkeypatch):
    monkeypatch.setenv("LLAMA_FARM_HOST", "0.0.0.0")
    standalone.prepare_env()
    assert os.environ["LLAMA_FARM_HOST"] == "0.0.0.0"


def test_prepare_env_keeps_spawner_port_and_token(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MODE", "standalone")
    monkeypatch.setenv("LLAMA_FARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FARM_UI_PORT", "45678")
    monkeypatch.setenv(standalone.TOKEN_ENV, "from-the-companion")
    standalone.prepare_env()
    standalone.prepare_env()   # app.py calls it twice (around runtime.env)
    assert os.environ["FARM_UI_PORT"] == "45678"
    assert os.environ[standalone.TOKEN_ENV] == "from-the-companion"


# ---------------- identity: stable profile vs launch token ---------------

def test_profile_is_created_once(sa):
    import settings_store
    key = standalone.profile_key()
    assert key.startswith("local-")
    first = settings_store._load_settings_yaml_preserving(
        settings_store.SETTINGS_FILE)
    assert first["access_keys"][key]["admin"] is True
    assert first["setup_wizard_done"] is True
    standalone._PROFILE.clear()
    standalone.ensure_profile()
    again = settings_store._load_settings_yaml_preserving(
        settings_store.SETTINGS_FILE)
    assert again["standalone"]["profile_key"] == key
    assert again["standalone"]["profile_id"] == first["standalone"]["profile_id"]
    assert list(again["access_keys"]) == [key]


def test_launch_token_resolves_to_profile_key(sa, monkeypatch):
    key = standalone.profile_key()
    assert standalone.resolve_token("launch-token-one") == key
    assert standalone.resolve_token("something-else") == "something-else"
    # a NEW launch token after restart maps to the SAME profile key
    monkeypatch.setenv(standalone.TOKEN_ENV, "launch-token-two")
    assert standalone.resolve_token("launch-token-two") == key
    assert standalone.resolve_token("launch-token-one") == "launch-token-one"


def test_token_alias_is_farm_noop(farm_mode, monkeypatch):
    monkeypatch.setenv(standalone.TOKEN_ENV, "x")
    assert standalone.resolve_token("x") == "x"


def test_harness_owner_survives_restart_with_new_token(client, monkeypatch):
    """A3: history created under one launch token is readable under the
    next launch's token (owner + store key derive from the profile key)."""
    r = client.post("/api/assistant/chats", json={"title": "survives"},
                    headers=_auth())
    assert r.status_code == 200, r.text
    monkeypatch.setenv(standalone.TOKEN_ENV, "launch-token-two")
    r = client.get("/api/assistant/chats", headers=_auth("launch-token-two"))
    assert r.status_code == 200, r.text
    body = r.json()
    chats = body.get("chats", body) if isinstance(body, dict) else body
    assert "survives" in [c.get("title") for c in chats]
    # the previous launch's token is dead
    r = client.get("/api/assistant/chats", headers=_auth("launch-token-one"))
    assert r.status_code == 401


# ---------------- gate behavior over HTTP --------------------------------

def test_no_token_is_401(client):
    for path in ("/api/assistant/config", "/api/assistant/chats"):
        assert client.get(path).status_code == 401


def test_auth_me_reports_standalone_no_login(client):
    me = client.get("/api/auth/me", headers=_auth()).json()
    assert me["logged_in"] is True and me["admin"] is True
    assert me["mode"] == "standalone"
    assert me["needs_setup"] is False
    assert me["setup_wizard_required"] is False
    assert not any(me["capabilities"].values())
    assert me["profile"]["profile_id"]
    assert "profile_key" not in json.dumps(me)
    assert standalone.profile_key() not in json.dumps(me)


@pytest.mark.parametrize("path", HARNESS_BOOT_PATHS)
def test_harness_boot_paths_reachable(client, path):
    r = client.get(path, headers=_auth())
    assert r.status_code == 200, (path, r.status_code, r.text[:200])


@pytest.mark.parametrize("path", [
    "/api/machines", "/api/swap/status", "/api/models", "/api/stats",
    "/api/views", "/api/onboarding/status", "/api/terminal/status",
    "/api/chat/models", "/api/endpoints", "/api/rpc-map",
])
def test_server_only_paths_absent(client, path):
    r = client.get(path, headers=_auth())
    assert r.status_code == 404, (path, r.status_code)
    assert "standalone" in r.json()["detail"]


def test_foreign_host_refused(client):
    r = client.get("/api/auth/me", headers={**_auth(), "Host": "evil.example"})
    assert r.status_code == 403
    r = client.get("/api/auth/me", headers={**_auth(), "Host": "localhost:9"})
    assert r.status_code == 200


@pytest.mark.parametrize("host,ok", [
    ("", True), ("127.0.0.1", True), ("127.0.0.1:5000", True),
    ("localhost", True), ("[::1]:80", True), ("::1", True),
    ("evil.example", False), ("127.0.0.1.nip.io", False),
    ("10.0.0.5:8199", False),
])
def test_host_allowed(sa, host, ok):
    assert standalone.host_allowed(host) is ok


def test_host_guard_off_on_farm(farm_mode):
    assert standalone.host_allowed("farm.lan:8199") is True


def test_index_has_no_remote_fonts_in_standalone(client):
    html = client.get("/", headers=_auth()).text
    assert "fonts.googleapis.com" not in html


def test_index_hides_cluster_status_chips_in_standalone(client):
    html = client.get("/", headers=_auth()).text
    assert 'data-farm-mode="standalone"' in html
    for chip in ("fs-health", "fs-machines", "fs-swap"):
        assert f'id="{chip}" hidden>' in html, chip


def test_status_strip_skips_absent_endpoints_in_standalone():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = open(os.path.join(root, "ui", "static", "app.js"), encoding="utf-8").read()
    assert 'standaloneMode ? null : api("GET", "/api/stats?light=true")' in js
    assert 'standaloneMode ? null : api("GET", "/api/swap/status")' in js


def test_app_version_reports_mode(client, monkeypatch):
    import routes.install as install
    monkeypatch.setattr(install, "_app_version_payload", lambda: {"current": "x"})
    assert client.get("/api/app-version").json()["mode"] == "standalone"


# ---------------- runtime file + lock ------------------------------------

def test_runtime_file_is_private_and_removed_on_exit(sa):
    path = standalone.write_runtime(str(sa))
    doc = json.loads(open(path, encoding="utf-8").read())
    assert doc["url"] == "http://127.0.0.1:51234"
    assert doc["token"] == "launch-token-one"
    assert doc["pid"] == os.getpid()
    if os.name != "nt":
        assert (os.stat(path).st_mode & 0o777) == 0o600
    standalone.clear_runtime(str(sa))
    assert not os.path.exists(path)


def test_clear_runtime_leaves_another_sidecars_file(sa):
    path = standalone.runtime_path(str(sa))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid() + 1}, f)
    standalone.clear_runtime(str(sa))
    assert os.path.exists(path)


def test_lock_is_exclusive(sa, tmp_path):
    import subprocess
    assert standalone.acquire_lock(str(tmp_path))
    code = (
        "import sys; sys.path.insert(0, %r); import standalone; "
        "sys.exit(0 if standalone.acquire_lock(%r) else 3)"
    ) % (os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "src"), str(tmp_path))
    r = subprocess.run([sys.executable, "-c", code], timeout=30)
    assert r.returncode == 3


def test_mcp_server_follows_plain_addon_port(monkeypatch):
    import harness_local
    monkeypatch.setenv("FARM_ADDONS_HTTP_PORT", "43210")
    (srv,) = harness_local.farm_mcp_server("k")
    assert srv["url"] == "http://127.0.0.1:43210/mcp"
