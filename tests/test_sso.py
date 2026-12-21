"""Single sign-on (src/sso.py + routes/sso.py) against a fake OIDC provider.

Drives the real middleware and routes with a TestClient: start -> provider
redirect -> callback -> farm_session -> /api/auth/me. The provider is faked
at sso._http_get/_http_post with a real RSA key, so signature, audience,
issuer, nonce, state and PKCE handling are all exercised. Password login must
keep working next to SSO."""
import base64
import hashlib
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import access
import secrets_vault
import settings_store
import sso

ISS = "https://idp.test"
ADMIN_KEY = "sk-admin-sso-test-0000000000000000000000"
USER_KEY = "sk-user-sso-test-00000000000000000000000"


def _rsa():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM,
                          serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption())
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(k.public_key(), as_dict=True)
    return pem, jwk


class FakeIdP:
    def __init__(self):
        self.pem, jwk = _rsa()
        jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
        self.jwks = {"keys": [jwk]}
        self.claims = {}
        self.sign_pem = self.pem
        self.alg = "RS256"
        self.last_token_form = None
        self.nonce = ""

    def disc(self):
        return {"issuer": ISS,
                "authorization_endpoint": ISS + "/authorize",
                "token_endpoint": ISS + "/token",
                "jwks_uri": ISS + "/jwks",
                "userinfo_endpoint": ISS + "/userinfo"}

    def get(self, url, headers=None):
        if url == ISS + "/.well-known/openid-configuration":
            return self.disc()
        if url == ISS + "/jwks":
            return self.jwks
        if url == ISS + "/userinfo":
            return {"sub": self.claims.get("sub")}
        raise sso.SSOError("unreachable", url)

    def post(self, url, data, headers=None):
        assert url == ISS + "/token"
        self.last_token_form = dict(data)
        now = int(time.time())
        claims = {"iss": ISS, "aud": "farm", "sub": "u-1", "iat": now,
                  "exp": now + 300, "nonce": self.nonce,
                  "email": "alice@example.com", "email_verified": True,
                  "name": "Alice"}
        claims.update(self.claims)
        claims = {k: v for k, v in claims.items() if v is not None}
        key = self.sign_pem if self.alg != "HS256" else "x" * 32
        tok = jwt.encode(claims, key, algorithm=self.alg,
                         headers={"kid": "k1"})
        return {"id_token": tok, "access_token": "at",
                "token_type": "Bearer"}


@pytest.fixture
def farm(tmp_path, monkeypatch):
    s = tmp_path / "settings.yaml"
    s.write_text(
        "access_groups:\n"
        "  users:\n    name: Users\n    models: [m1]\n"
        "  staff:\n    name: Staff\n    models: ['*']\n"
        "access_keys:\n"
        f"  {ADMIN_KEY}:\n    name: admin\n    admin: true\n"
        f"  {USER_KEY}:\n    name: user\n    admin: false\n")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(s))
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", str(s))
    monkeypatch.setattr(secrets_vault, "ENV_PATH", str(tmp_path / "v.env"))
    before = set(os.environ)
    idp = FakeIdP()
    monkeypatch.setattr(sso, "_http_get", idp.get)
    monkeypatch.setattr(sso, "_http_post", idp.post)
    sso._DISCOVERY.clear()
    sso._JWKS.clear()
    sso._STATES.clear()
    sso.save_config({"enabled": True, "providers": [{
        "id": "idp", "label": "Test IdP", "type": "oidc", "issuer": ISS,
        "client_id": "farm", "client_secret": "s3cret",
        "allowed_domains": ["example.com"], "default_group": "users",
        "admin_emails": ["boss@example.com"],
        "group_map": {"eng": "staff"}}]})
    yield idp
    for k in set(os.environ) - before:
        if k.startswith(("LOGIN_", "WEB_SESSION", "SSO_")):
            os.environ.pop(k, None)


@pytest.fixture
def client(farm):
    import app as app_module
    from fastapi.testclient import TestClient
    return TestClient(app_module.app)


def _start(client, idp, pid="idp"):
    r = client.get(f"/api/auth/sso/{pid}/start", follow_redirects=False)
    assert r.status_code == 302, r.text
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(
        r.headers["location"]).query))
    idp.nonce = q.get("nonce", "")
    return q


def _signin(client, idp, **claims):
    idp.claims = claims
    q = _start(client, idp)
    r = client.get("/api/auth/sso/idp/callback",
                   params={"code": "c1", "state": q["state"]},
                   follow_redirects=False)
    return q, r


def _keys():
    return settings_store._load_settings_yaml_preserving(
        settings_store.SETTINGS_FILE).get("access_keys") or {}


def _sso_keys():
    return {t: e for t, e in _keys().items() if e.get("sso")}


# ---------------- happy path ----------------

def test_authorize_redirect_has_pkce_state_nonce(client, farm):
    q = _start(client, farm)
    assert q["client_id"] == "farm" and q["response_type"] == "code"
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert "openid" in q["scope"].split()
    assert q["redirect_uri"] == "http://testserver/api/auth/sso/idp/callback"
    assert client.cookies.get(sso.STATE_COOKIE) == q["state"]


def test_full_sign_in_creates_key_and_session(client, farm):
    q, r = _signin(client, farm)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.cookies.get("farm_session")
    # PKCE verifier sent to the token endpoint matches the challenge
    v = farm.last_token_form["code_verifier"]
    assert base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()
                                    ).rstrip(b"=").decode() == \
        q["code_challenge"]
    assert farm.last_token_form["client_secret"] == "s3cret"
    keys = _sso_keys()
    assert len(keys) == 1
    (tok, ent), = keys.items()
    assert ent["name"] == "alice@example.com"
    assert ent["groups"] == ["users"] and ent["admin"] is False
    link = dict(ent["sso"])
    assert link.pop("last_login") >= int(time.time()) - 60
    assert link == {"provider": "idp", "sub": "u-1", "email": "alice@example.com",
                    "provider_groups": []}
    me = client.get("/api/auth/me").json()
    assert me["logged_in"] and me["name"] == "alice@example.com"
    assert me["admin"] is False
    # a non-admin SSO user hits the admin gate like any other key
    assert client.post("/api/restart").status_code == 403


def test_second_sign_in_reuses_key(client, farm):
    _signin(client, farm)
    _signin(client, farm)
    assert len(_sso_keys()) == 1


def test_group_mapping_and_admin_email(client, farm):
    _signin(client, farm, sub="u-2", email="bob@example.com",
            groups=["eng", "other"])
    ent = next(e for e in _sso_keys().values() if e["sso"]["sub"] == "u-2")
    assert ent["groups"] == ["staff"] and not ent["admin"]
    _signin(client, farm, sub="u-3", email="boss@example.com")
    ent = next(e for e in _sso_keys().values() if e["sso"]["sub"] == "u-3")
    assert ent["admin"] is True


def test_sync_on_login_updates_groups(client, farm):
    _signin(client, farm, groups=["eng"])
    _signin(client, farm, groups=[])
    (ent,) = _sso_keys().values()
    assert ent["groups"] == ["users"]


def test_next_path_is_same_site_only(client, farm):
    for bad in ("//evil.example/x", "https://evil.example", "\\\\evil"):
        assert sso.safe_next(bad) == "/"
    assert sso.safe_next("/#assistant") == "/#assistant"


# ---------------- refusals ----------------

def _err(r):
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/?sso_error=")
    return loc.split("=", 1)[1]


def test_wrong_domain_refused(client, farm):
    _, r = _signin(client, farm, email="eve@evil.example")
    assert _err(r) == "not_allowed"
    assert not _sso_keys()
    assert not client.cookies.get("farm_session")


def test_unverified_email_refused(client, farm):
    _, r = _signin(client, farm, email_verified=False)
    assert _err(r) == "email"


def test_bad_signature_refused(client, farm):
    farm.sign_pem, _ = _rsa()
    _, r = _signin(client, farm)
    assert _err(r) == "token"


def test_wrong_audience_refused(client, farm):
    _, r = _signin(client, farm, aud="someone-else")
    assert _err(r) == "token"


def test_wrong_issuer_refused(client, farm):
    _, r = _signin(client, farm, iss="https://evil.example")
    assert _err(r) == "token"


def test_expired_token_refused(client, farm):
    _, r = _signin(client, farm, exp=int(time.time()) - 3600,
                   iat=int(time.time()) - 7200)
    assert _err(r) == "token"


def test_nonce_mismatch_refused(client, farm):
    farm.claims = {}
    q = _start(client, farm)
    farm.nonce = "not-the-nonce"
    r = client.get("/api/auth/sso/idp/callback",
                   params={"code": "c", "state": q["state"]},
                   follow_redirects=False)
    assert _err(r) == "token"


def test_symmetric_alg_refused(client, farm):
    farm.alg = "HS256"
    _, r = _signin(client, farm)
    assert _err(r) == "token"


def test_state_must_match_browser_cookie(client, farm):
    q = _start(client, farm)
    import app as app_module
    from fastapi.testclient import TestClient
    other = TestClient(app_module.app)  # victim browser, no state cookie
    r = other.get("/api/auth/sso/idp/callback",
                  params={"code": "c", "state": q["state"]},
                  follow_redirects=False)
    assert _err(r) == "state"


def test_state_is_one_time(client, farm):
    q, r = _signin(client, farm)
    assert r.status_code == 303 and "sso_error" not in r.headers["location"]
    client.cookies.set(sso.STATE_COOKIE, q["state"],
                       path="/api/auth/sso/")
    r = client.get("/api/auth/sso/idp/callback",
                   params={"code": "c", "state": q["state"]},
                   follow_redirects=False)
    assert _err(r) == "state"


def test_provider_error_is_reported(client, farm):
    q = _start(client, farm)
    r = client.get("/api/auth/sso/idp/callback",
                   params={"error": "access_denied", "state": q["state"]},
                   follow_redirects=False)
    assert _err(r) == "provider"


# ---------------- toggles and the password path ----------------

def test_global_toggle_off(client, farm):
    c = sso.config()
    c["enabled"] = False
    sso.save_config(c)
    assert client.get("/api/auth/sso/providers").json()["providers"] == []
    r = client.get("/api/auth/sso/idp/start", follow_redirects=False)
    assert _err(r) == "disabled"


def test_password_login_unaffected(client, farm):
    secrets_vault.set_web_login("carol", "correct horse battery", USER_KEY)
    r = client.post("/api/auth/login", json={
        "username": "carol", "password": "correct horse battery"})
    assert r.status_code == 200
    assert client.get("/api/auth/me").json()["name"] == "user"


def test_sso_login_row_has_no_password(client, farm):
    _signin(client, farm)
    name = sso.login_name("idp", "u-1")
    rec = secrets_vault.get_web_login(name)
    assert rec and rec["hash"].startswith("sso$")
    for guess in ("", "sso$idp", "idp", rec["hash"]):
        assert not secrets_vault.verify_password(guess, rec["hash"])
    import app as app_module
    from fastapi.testclient import TestClient
    r = TestClient(app_module.app).post("/api/auth/login", json={
        "username": name, "password": "x"})
    assert r.status_code == 401


def test_sso_namespace_reserved_for_local_users(client, farm):
    h = {"Authorization": f"Bearer {ADMIN_KEY}"}
    for name in ("sso-idp-x", "sso_idp", "SSO idp"):
        r = client.post("/api/users", headers=h, json={
            "username": name, "password": "longenough1"})
        assert r.status_code == 400, name


def test_key_editor_keeps_sso_link(client, farm):
    _signin(client, farm)
    (tok, _), = _sso_keys().items()
    from web_shared import _mask_token
    import app as app_module
    from fastapi.testclient import TestClient
    admin = TestClient(app_module.app)
    r = admin.post(f"/api/views/keys/{_mask_token(tok)}/update",
                   headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                   json={"name": "alice", "models": ["m1"]})
    assert r.status_code == 200, r.text
    assert _keys()[tok]["sso"]["sub"] == "u-1"


# ---------------- admin config ----------------

def test_config_requires_admin_and_hides_secret(client, farm):
    import app as app_module
    from fastapi.testclient import TestClient
    c = TestClient(app_module.app)
    assert c.get("/api/auth/sso/config", headers={
        "Authorization": f"Bearer {USER_KEY}"}).status_code == 403
    assert c.get("/api/auth/sso/config").status_code == 401
    r = c.get("/api/auth/sso/config", headers={
        "Authorization": f"Bearer {ADMIN_KEY}"})
    assert r.status_code == 200
    assert "s3cret" not in r.text
    assert r.json()["providers"][0]["client_secret_set"] is True


def test_admin_test_endpoint(client, farm):
    r = client.post("/api/auth/sso/idp/test", headers={
        "Authorization": f"Bearer {ADMIN_KEY}"})
    assert r.status_code == 200 and r.json()["ok"], r.json()
    assert r.json()["redirect_uri"].endswith("/api/auth/sso/idp/callback")


@pytest.mark.parametrize("patch,msg", [
    ({"allowed_domains": [], "admin_emails": [], "group_map": {}},
     "restrict who may sign in"),
    ({"default_group": "nope"}, "does not exist"),
    ({"issuer": "http://idp.example"}, "https"),
    ({"client_id": ""}, "client ID"),
])
def test_config_validation(farm, patch, msg):
    import yaml
    path = settings_store.SETTINGS_FILE
    data = yaml.safe_load(open(path))
    data["access_groups"]["staff"].pop("sso", None)   # the group-side link restricts too
    open(path, "w").write(yaml.safe_dump(data))
    p = dict(sso.config()["providers"][0], **patch)
    with pytest.raises(ValueError, match=msg):
        sso.save_config({"enabled": True, "providers": [p]})


def test_allow_any_is_explicit(farm):
    p = dict(sso.config()["providers"][0], allowed_domains=[],
             admin_emails=[], group_map={}, allow_any=True)
    sso.save_config({"enabled": True, "providers": [p]})
    groups, admin = sso.authorize(sso.config()["providers"][0], {
        "sub": "x", "email": "anyone@anywhere.test",
        "email_verified": True, "groups": []})
    assert groups == ["users"] and not admin


def test_public_paths():
    assert not access.path_needs_auth("/api/auth/sso/providers")
    assert not access.path_needs_auth("/api/auth/sso/google/start")
    assert not access.path_needs_auth("/api/auth/sso/google/callback")
    assert access.path_needs_auth("/api/auth/sso/config")
    assert access.path_needs_auth("/api/auth/sso/google/test")


# ---------------- GitHub ----------------

def test_github_org_mapping(farm, monkeypatch):
    p = {"id": "gh", "label": "GitHub", "type": "github",
         "client_id": "ghid", "client_secret": "ghsecret",
         "group_map": {"acme": "users", "acme/infra": "staff"},
         "admin_groups": ["acme/owners"]}
    sso.save_config({"enabled": True, "providers": [p]})
    calls = {}

    def post(url, data, headers=None):
        assert url == sso.GITHUB_TOKEN
        calls["form"] = data
        return {"access_token": "gho"}

    def get(url, headers=None):
        return {
            sso.GITHUB_API + "/user": {"id": 42, "login": "octo"},
            sso.GITHUB_API + "/user/emails": [
                {"email": "octo@acme.dev", "primary": True,
                 "verified": True}],
            sso.GITHUB_API + "/user/orgs?per_page=100": [{"login": "acme"}],
            sso.GITHUB_API + "/user/teams?per_page=100": [
                {"slug": "infra", "organization": {"login": "acme"}}],
        }[url]
    monkeypatch.setattr(sso, "_http_post", post)
    monkeypatch.setattr(sso, "_http_get", get)
    prov = sso.provider("gh")

    class Req:
        scope = {"scheme": "https", "client": ("1.2.3.4", 1),
                 "headers": [(b"host", b"farm.example")]}
    url, state = sso.start(Req(), "gh")
    assert url.startswith(sso.GITHUB_AUTHORIZE)
    assert "read%3Aorg" in url
    _p, ident, _n = sso.finish(Req(), "gh", "code", state, state)
    assert ident["sub"] == "42" and ident["email"] == "octo@acme.dev"
    groups, admin = sso.authorize(prov, ident)
    assert groups == ["users", "staff"] and not admin
    assert calls["form"]["client_secret"] == "ghsecret"


def test_ui_has_sso_login_and_admin_card(client):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "ui/templates/index.html")).read()
    js = open(os.path.join(root, "ui/static/app.js")).read()
    assert 'id="login-sso"' in html and 'id="sso-card"' in html
    assert "/api/auth/sso/providers" in js and "loadSsoConfig()" in js
    # the password form is still there
    assert 'id="login-user"' in html and 'id="login-pass"' in html
    assert client.get("/").status_code == 200


def test_group_without_models_list_is_refused(farm, tmp_path):
    import yaml
    path = settings_store.SETTINGS_FILE
    data = yaml.safe_load(open(path))
    data["access_groups"]["open"] = {"name": "Open"}   # no models list
    open(path, "w").write(yaml.safe_dump(data))
    p = dict(sso.config()["providers"][0], default_group="open")
    with pytest.raises(ValueError, match="no models list"):
        sso.save_config({"enabled": True, "providers": [p]})


def test_deleted_group_fails_closed(client, farm):
    import yaml
    path = settings_store.SETTINGS_FILE
    data = yaml.safe_load(open(path))
    del data["access_groups"]["users"]
    open(path, "w").write(yaml.safe_dump(data))
    _, r = _signin(client, farm)
    assert _err(r) == "config"
    assert not _sso_keys()


# ---------------- groups link to single sign-on; people ----------------

def _admin():
    import app as app_module
    from fastapi.testclient import TestClient
    c = TestClient(app_module.app)
    c.headers["Authorization"] = f"Bearer {ADMIN_KEY}"
    return c


def _set_group_sso(gid, rules):
    r = _admin().get("/api/views/groups").json()
    g = next(x for x in r["groups"] if x["id"] == gid)
    body = dict(g["grants"], sso=rules)
    assert _admin().post(f"/api/views/groups/{gid}", json=body).status_code == 200


def test_provider_group_map_moves_onto_the_group(farm):
    groups = access.access_groups()
    assert groups["staff"]["sso"]["links"] == ["idp:eng"]
    assert sso.config()["providers"][0]["group_map"] == {}


def test_a_group_link_puts_people_in_that_group(client, farm):
    _set_group_sso("staff", {"links": ["idp:eng", "*:ops"]})
    _signin(client, farm, sub="u-5", email="carol@example.com", groups=["ops"])
    ent = next(e for e in _sso_keys().values() if e["sso"]["sub"] == "u-5")
    assert ent["groups"] == ["staff"]
    assert ent["sso"]["provider_groups"] == ["ops"]


def test_an_email_on_a_group_admits_someone_outside_the_allowed_domains(client, farm):
    _, r = _signin(client, farm, sub="u-6", email="dana@elsewhere.org")
    assert _err(r) == "not_allowed"
    _set_group_sso("staff", {"links": ["idp:eng"], "emails": ["dana@elsewhere.org"]})
    _, r = _signin(client, farm, sub="u-6", email="dana@elsewhere.org")
    assert r.status_code == 303 and "sso_error" not in r.headers["location"]
    ent = next(e for e in _sso_keys().values() if e["sso"]["sub"] == "u-6")
    assert ent["groups"] == ["staff"]


def test_group_save_keeps_links_when_the_editor_does_not_send_them(farm):
    body = {k: v for k, v in access.access_groups()["staff"].items() if k != "sso"}
    assert _admin().post("/api/views/groups/staff", json=body).status_code == 200
    assert access.access_groups()["staff"]["sso"]["links"] == ["idp:eng"]
    r = _admin().post("/api/views/groups/staff", json=dict(body, sso={"links": ["no-colon"]}))
    assert r.status_code == 400


def test_an_invite_binds_to_the_first_sign_in_with_that_email(client, farm):
    r = _admin().post("/api/auth/sso/users", json={"email": "Eve@outside.net", "groups": ["staff"]})
    assert r.status_code == 200, r.text
    (u,) = r.json()["users"]
    assert u["pending"] and u["provider"] == "*" and u["groups_locked"]
    # someone else with a different email is not admitted by it
    _, r = _signin(client, farm, sub="u-7", email="mallory@outside.net")
    assert _err(r) == "not_allowed"
    _, r = _signin(client, farm, sub="u-8", email="eve@outside.net", groups=["eng"])
    assert "sso_error" not in r.headers["location"]
    (ent,) = [e for e in _sso_keys().values() if e["sso"].get("sub") == "u-8"]
    assert not ent["sso"].get("pending") and ent["sso"]["provider"] == "idp"
    assert ent["groups"] == ["staff"] and len(_sso_keys()) == 1


def test_an_unverified_email_never_claims_an_invite(client, farm):
    _admin().post("/api/auth/sso/users", json={"email": "frank@example.com", "groups": ["staff"]})
    _signin(client, farm, sub="u-9", email="frank@example.com", email_verified=False)
    assert all(e["sso"].get("pending") for e in _sso_keys().values())


def test_locked_groups_do_not_follow_the_provider(client, farm):
    _signin(client, farm, groups=["eng"])
    (tok, ent), = _sso_keys().items()
    assert ent["groups"] == ["staff"]
    from web_shared import _mask_token
    r = _admin().post(f"/api/auth/sso/users/{_mask_token(tok)}", json={"groups": ["users"]})
    assert r.status_code == 200, r.text
    _signin(client, farm, groups=["eng"])
    assert _keys()[tok]["groups"] == ["users"] and _keys()[tok]["sso"]["groups_locked"]
    _admin().post(f"/api/auth/sso/users/{_mask_token(tok)}", json={"groups_locked": False})
    _signin(client, farm, groups=["eng"])
    assert _keys()[tok]["groups"] == ["staff"]


def test_turning_someone_off_signs_them_out_and_refuses_them(client, farm):
    _signin(client, farm)
    (tok, _), = _sso_keys().items()
    assert client.get("/api/auth/me").json()["logged_in"]
    from web_shared import _mask_token
    r = _admin().post(f"/api/auth/sso/users/{_mask_token(tok)}", json={"disabled": True})
    assert r.status_code == 200 and r.json()["sessions_ended"] == 1
    assert not client.get("/api/auth/me").json().get("logged_in")
    assert access.key_record(tok) is None
    import swap_gateway
    assert swap_gateway._live(swap_gateway.access_keys().get(tok)) is None
    _, r = _signin(client, farm)
    assert _err(r) == "disabled_user"
    # the key table still has keys, so the farm stays locked (never falls open)
    assert not access.first_run()
    _admin().post(f"/api/auth/sso/users/{_mask_token(tok)}", json={"disabled": False})
    _, r = _signin(client, farm)
    assert "sso_error" not in r.headers["location"]


def test_removing_a_user_or_revoking_their_key_signs_them_out(client, farm):
    from web_shared import _mask_token
    _signin(client, farm)
    (tok, _), = _sso_keys().items()
    r = _admin().delete(f"/api/auth/sso/users/{_mask_token(tok)}")
    assert r.status_code == 200 and r.json()["removed"] == 1 and r.json()["sessions_ended"] == 1
    assert not client.get("/api/auth/me").json().get("logged_in")
    _signin(client, farm)
    (tok, _), = _sso_keys().items()
    r = _admin().post("/api/views/keys/revoke", json={"name": _mask_token(tok)})
    assert r.status_code == 200
    assert not client.get("/api/auth/me").json().get("logged_in")


def test_removing_a_provider_signs_its_people_out_and_lists_them_for_clean_up(client, farm):
    _signin(client, farm)
    assert client.get("/api/auth/me").json()["logged_in"]
    r = _admin().post("/api/auth/sso/config", json={"enabled": True, "providers": []})
    assert r.status_code == 200 and r.json()["orphans"] == 1
    assert not client.get("/api/auth/me").json().get("logged_in")
    r = _admin().post("/api/auth/sso/users/cleanup")
    assert r.json()["removed"] == 1 and not _sso_keys()


def test_admin_view_reports_health_users_and_known_groups(client, farm):
    _signin(client, farm, groups=["eng", "ops"])
    _signin(client, farm, sub="u-x", email="x@nowhere.io")
    c = _admin().get("/api/auth/sso/config").json()
    (p,) = c["providers"]
    assert p["users"] == 1 and p["last_login"] > 0
    assert p["health"]["last_ok_at"] and p["health"]["last_error"] == sso.ERRORS["not_allowed"]
    assert c["known_groups"] == {"idp": ["eng", "ops"]}
    assert p["warnings"] == []
    assert "client_secret" not in str(c).replace("client_secret_set", "")


def test_people_endpoints_need_an_admin(client, farm):
    c = client
    c.headers["Authorization"] = f"Bearer {USER_KEY}"
    assert c.get("/api/auth/sso/users").status_code == 403
    assert c.post("/api/auth/sso/users", json={"email": "a@b.co", "groups": ["staff"]}).status_code == 403


@pytest.mark.parametrize("body,msg", [
    ({"email": "not-an-email", "groups": ["staff"]}, "email"),
    ({"email": "a@b.co", "groups": ["nope"]}, "does not exist"),
    ({"email": "a@b.co"}, "at least one access group"),
    ({"email": "a@b.co", "groups": ["staff"], "provider": "nope"}, "no single sign-on provider"),
])
def test_invite_validation(farm, body, msg):
    r = _admin().post("/api/auth/sso/users", json=body)
    assert r.status_code == 400 and msg in r.json()["detail"]
