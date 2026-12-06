"""Admin-by-default control gate (access.admin_denial_for_path, enforced by
app.IpGateMiddleware after the surface check).

Regression for the audit finding that every authenticated key could call
/api/restart, /api/app/update, installs and downloads, and that a key with no
`surfaces` list could add/edit machines and rotate agent tokens."""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

import access

USER = {"admin": False}
ADMIN = {"admin": True}


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/restart"),
    ("POST", "/api/app/update"),
    ("POST", "/api/install-llama-swap"),
    ("POST", "/api/downloads"),
    ("POST", "/api/settings"),
    ("POST", "/api/rpc/stop-all"),
    ("POST", "/api/start-all"),
    ("POST", "/api/machines"),
    ("PUT", "/api/machines/aibox3"),
    ("DELETE", "/api/machines/aibox3"),
    ("POST", "/api/machines/aibox3/rotate-token"),
    ("POST", "/api/machines/rotate-agent-tokens"),
    ("POST", "/api/machines/aibox3/update-agent"),
    ("POST", "/api/tools/install"),
    ("POST", "/api/swap/settings"),
    ("POST", "/api/groups/g1/update-llama-cpp"),
    ("POST", "/api/some/future/route"),
    ("GET", "/api/fs/browse"),
])
def test_non_admin_denied_control(method, path):
    assert access.admin_denial_for_path(path, USER, method) == "admin"
    assert access.admin_denial_for_path(path, ADMIN, method) == ""


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/machines"),
    ("GET", "/api/models"),
    ("POST", "/api/assistant/chat"),
    ("DELETE", "/api/assistant/chats/abc"),
    ("POST", "/api/addons/mcp/servers"),
    ("POST", "/api/auth/change-password"),
    ("POST", "/api/companion/pair"),
    ("POST", "/api/views/whoami"),
    ("POST", "/api/models/icons/resolve"),
    ("POST", "/api/chat"),
    ("POST", "/api/models/m1/test"),
    ("POST", "/api/launch"),
    ("POST", "/api/swap/load/m1"),
    ("POST", "/api/swap/evict-all"),
    ("PUT", "/api/swap-groups/g"),
    ("POST", "/api/groups"),
    ("POST", "/api/machines/probe"),
    ("POST", "/api/machines/aibox3/detect"),
    ("DELETE", "/api/terminal/sessions/s1"),
])
def test_non_admin_allowed_user_and_surface_ops(method, path):
    assert access.admin_denial_for_path(path, USER, method) == ""


def test_no_record_is_left_to_the_auth_gate():
    # first-run / public paths have no record; the 401 gate owns those.
    assert access.admin_denial_for_path("/api/restart", {}, "POST") == ""


# ---------------- through the real middleware ----------------

USER_KEY = "sk-user-test-000000000000000000000000"
ADMIN_KEY = "sk-admin-test-00000000000000000000000"


@pytest.fixture
def client(tmp_path, monkeypatch):
    s = tmp_path / "settings.yaml"
    s.write_text(
        "access_keys:\n"
        f"  {USER_KEY}:\n    name: user\n    admin: false\n"
        f"  {ADMIN_KEY}:\n    name: admin\n    admin: true\n")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(s))
    import app as app_module
    from fastapi.testclient import TestClient
    return TestClient(app_module.app)


def test_middleware_blocks_non_admin_restart(client):
    r = client.post("/api/restart",
                    headers={"Authorization": f"Bearer {USER_KEY}"})
    assert r.status_code == 403
    assert "admin" in r.json()["detail"]


def test_middleware_blocks_non_admin_fs_browse(client):
    r = client.get("/api/fs/browse?path=/etc",
                   headers={"Authorization": f"Bearer {USER_KEY}"})
    assert r.status_code == 403


def test_middleware_blocks_non_admin_machine_edit(client):
    r = client.put("/api/machines/aibox3",
                   headers={"Authorization": f"Bearer {USER_KEY}"},
                   json={"name": "aibox3", "ip": "10.0.0.66",
                         "agent_tls": False})
    assert r.status_code == 403


def test_middleware_lets_non_admin_whoami(client):
    r = client.post("/api/views/whoami",
                    headers={"Authorization": f"Bearer {USER_KEY}"})
    assert r.status_code != 403


# ---------------- cross-site cookie (CSRF / CSWSH) check ----------------

def _h(**kw):
    base = {"cookie": "farm_session=abc", "host": "farm.lan:8199"}
    base.update({k.replace("_", "-"): v for k, v in kw.items()})
    return base


def test_cross_site_cookie_post_refused():
    assert access.cross_site_cookie_request(
        "POST", _h(origin="https://evil.example"))
    assert access.cross_site_cookie_request("POST", _h(origin="null"))


def test_cross_site_cookie_websocket_refused():
    assert access.cross_site_cookie_request(
        "GET", _h(origin="https://evil.example"), websocket=True)


def test_same_origin_and_non_browser_allowed():
    assert not access.cross_site_cookie_request(
        "POST", _h(origin="https://farm.lan:8199"))
    assert not access.cross_site_cookie_request("POST", _h())  # no Origin
    assert not access.cross_site_cookie_request(
        "GET", _h(origin="https://evil.example"))  # read, not WS
    # behind a proxy that rewrites Host but forwards the public host
    assert not access.cross_site_cookie_request(
        "POST", _h(origin="https://farm.example.com",
                   host="127.0.0.1:8199",
                   x_forwarded_host="farm.example.com"))


def test_key_authenticated_requests_ignore_origin():
    h = _h(origin="https://evil.example")
    h["authorization"] = "Bearer sk-x"
    assert not access.cross_site_cookie_request("POST", h)
    h = {"origin": "https://evil.example", "host": "farm.lan"}
    assert not access.cross_site_cookie_request("POST", h)  # no cookie


def test_security_headers_on_responses(client):
    r = client.get("/api/version")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "frame-ancestors 'self'" in r.headers.get(
        "content-security-policy", "")
    assert r.headers.get("referrer-policy") == "same-origin"
