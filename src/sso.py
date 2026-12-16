"""Single sign-on for the web login: OpenID Connect providers and GitHub.

SSO is an ADDITIONAL way to get the same session the password login issues.
Nothing about username/password logins, access keys, farmctl, or the gateway
changes: a successful SSO sign-in maps the provider identity to an access key
and stores a vault login row whose password field is an unusable marker, then
`set_web_session` issues the normal `farm_session` cookie.

Configuration lives in settings.yaml under `sso:` (edited from Access ->
Single sign-on, admin only); each provider's client secret lives in the vault
(`SSO_<ID>_CLIENT_SECRET_ENC`), never in YAML or API responses.

    sso:
      enabled: true                 # global toggle (password login unaffected)
      public_url: https://farm.example.com   # optional; else derived
      providers:
        - id: google
          label: Google
          type: oidc                # oidc | github
          enabled: true
          issuer: https://accounts.google.com
          client_id: 1234.apps.googleusercontent.com
          allowed_domains: [example.com]
          default_group: users      # access group for allowed users
          admin_emails: [me@example.com]

Security model:
- Authorization-code flow with PKCE (S256), a one-time `state` bound to the
  browser by a short-lived cookie, and an OIDC `nonce`.
- ID tokens are verified against the issuer's JWKS: asymmetric algorithms
  only, exact issuer, audience = client_id (azp when several), exp/iat.
- Discovery must report the configured issuer exactly; endpoints must be
  HTTPS (loopback HTTP is allowed for local test IdPs).
- Who may sign in is explicit: an enabled provider must restrict by email
  domain/address or provider group, or set `allow_any: true` on purpose.
  Email rules only match a VERIFIED email unless `require_verified_email` is
  turned off (Microsoft Entra ID tokens carry no email_verified claim).
- Each identity is keyed by (provider id, subject), never by email, so a
  changed or recycled email address cannot take over another user's key.
  An admin's invite (a pending entry with an email) binds once, to the first
  sign-in whose email is trusted (verified, or the provider is set not to
  require it); after that the subject decides.

Who lands in which access group is set on the GROUP (Access -> group ->
Members from single sign-on), stored as the group's `sso:` block:

    access_groups:
      engineers:
        models: ["*"]
        sso:
          links: ["google:eng@example.com", "github:my-org/devs", "*:farm-users"]
          emails: [someone@example.com]     # trusted email -> this group
          domains: [example.com]

A link is "<provider id>:<provider group>" ("*" = any provider). A
provider's older `group_map` is moved onto the groups when SSO is saved.
Each SSO user's key carries `sso: {provider, sub, email, last_login,
provider_groups, groups_locked, pending}`; `groups_locked` keeps the groups
and admin flag set in the farm instead of following the provider, and a
key's `disabled: true` refuses it everywhere and ends its sessions.
"""
import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time
import urllib.parse

import access
import settings_store

SETTINGS_KEY = "sso"
TYPES = ("oidc", "github")
LOGIN_PREFIX = "sso-"
PASS_MARKER = "sso$"
STATE_COOKIE = "farm_sso_state"
STATE_TTL = 600
_MAX_STATES = 2000
_ALGS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512",
         "ES256", "ES384", "ES512")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_API = "https://api.github.com"

ERRORS = {
    "disabled": "Single sign-on is turned off for this provider.",
    "state": "The sign-in request expired or was not started in this "
             "browser. Please try again.",
    "provider": "The identity provider returned an error.",
    "unreachable": "The farm could not reach the identity provider.",
    "token": "The identity provider's response could not be verified.",
    "email": "Your account has no verified email address.",
    "not_allowed": "Your account is not allowed to sign in to this farm.",
    "config": "Single sign-on is not configured correctly.",
    "disabled_user": "Your farm account has been turned off by an admin.",
}


class SSOError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code = code if code in ERRORS else "config"
        self.detail = detail


# ---------------- configuration ----------------

def _settings_locked(fn):
    """Hold the settings.yaml lock for a whole load..modify..dump."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        with settings_store.SETTINGS_LOCK:
            return fn(*a, **kw)
    return wrapper


def _load():
    return settings_store._load_settings_yaml_preserving(
        settings_store.SETTINGS_FILE)


def _list(v, lower=False):
    if v is None:
        return []
    if isinstance(v, str):
        v = re.split(r"[\s,]+", v)
    out = []
    for x in v:
        s = str(x).strip()
        if lower:
            s = s.lower()
        if s and s not in out:
            out.append(s)
    return out


def _secure_url(url):
    """https, or http to a loopback host (local test IdPs)."""
    try:
        u = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    if u.scheme == "https" and u.hostname:
        return True
    if u.scheme == "http" and u.hostname:
        if u.hostname == "localhost":
            return True
        try:
            return ipaddress.ip_address(u.hostname).is_loopback
        except ValueError:
            return False
    return False


def normalize_provider(p):
    """Validated provider dict (no secret). Raises ValueError."""
    if not isinstance(p, dict):
        raise ValueError("provider must be an object")
    pid = str(p.get("id") or "").strip().lower()
    if not _ID_RE.match(pid):
        raise ValueError("provider id: lowercase letters, digits and '-' "
                         "(max 32)")
    ptype = str(p.get("type") or "oidc").strip().lower()
    if ptype not in TYPES:
        raise ValueError(f"{pid}: type must be one of {', '.join(TYPES)}")
    gmap = p.get("group_map") or {}
    if not isinstance(gmap, dict):
        raise ValueError(f"{pid}: group_map must map provider group -> "
                         "farm group")
    out = {
        "id": pid,
        "label": str(p.get("label") or pid).strip()[:60] or pid,
        "type": ptype,
        "enabled": bool(p.get("enabled", True)),
        "issuer": str(p.get("issuer") or "").strip().rstrip("/"),
        "client_id": str(p.get("client_id") or "").strip(),
        "scopes": str(p.get("scopes") or "").strip(),
        "token_auth": ("basic" if str(p.get("token_auth") or "").lower()
                       == "basic" else "post"),
        "allowed_domains": [d.lstrip("@") for d in
                            _list(p.get("allowed_domains"), True)],
        "allowed_emails": _list(p.get("allowed_emails"), True),
        "blocked_emails": _list(p.get("blocked_emails"), True),
        "admin_emails": _list(p.get("admin_emails"), True),
        "admin_groups": _list(p.get("admin_groups")),
        "groups_claim": str(p.get("groups_claim") or "groups").strip()
        or "groups",
        "group_map": {str(k).strip(): str(v).strip()
                      for k, v in gmap.items()
                      if str(k).strip() and str(v).strip()},
        "default_group": str(p.get("default_group") or "").strip(),
        "require_verified_email": bool(p.get("require_verified_email",
                                             True)),
        "allow_any": bool(p.get("allow_any", False)),
        "sync_on_login": bool(p.get("sync_on_login", True)),
    }
    if ptype == "github":
        out["issuer"] = ""
    return out


_LINK_RE = re.compile(r"^(\*|[a-z0-9][a-z0-9-]{0,31}):(.{1,200})$")


def normalize_group_sso(raw):
    """A group's `sso:` block, validated: {links, emails, domains}, or None when empty. Raises ValueError."""
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise ValueError("sso must be an object with links, emails and domains")
    links = []
    rl = raw.get("links") or []
    for v in (rl.splitlines() if isinstance(rl, str) else rl):
        v = str(v).strip()
        if not v:
            continue
        m = _LINK_RE.match(v)
        if not m or not m.group(2).strip():
            raise ValueError(f"single sign-on link '{v[:60]}': use <provider id>:<provider group>, "
                             "or *:<group> for any provider")
        v = f"{m.group(1)}:{m.group(2).strip()}"
        if v not in links:
            links.append(v)
    emails = _list(raw.get("emails"), True)
    for e in emails:
        if "@" not in e or e.startswith("@") or e.endswith("@"):
            raise ValueError(f"single sign-on email '{e[:60]}' is not an email address")
    domains = [d.lstrip("@") for d in _list(raw.get("domains"), True)]
    out = {"links": links[:200], "emails": emails[:500], "domains": domains[:100]}
    return out if any(out.values()) else None


def group_rules(groups):
    """{group id: its sso block} for groups that have one"""
    out = {}
    for gid, g in (groups or {}).items():
        try:
            r = normalize_group_sso((g or {}).get("sso"))
        except ValueError:
            r = None
        if r:
            out[gid] = r
    return out


def _rules_for(pid, groups):
    """the groups whose rules can admit someone from this provider"""
    return {gid: r for gid, r in group_rules(groups).items()
            if r["emails"] or r["domains"]
            or any(link.split(":", 1)[0] in ("*", pid) for link in r["links"])}


def _links_for(pid, groups):
    return [link.split(":", 1)[1] for r in group_rules(groups).values()
            for link in r["links"] if link.split(":", 1)[0] in ("*", pid)]


def _restricted(p, groups=None):
    return bool(p["allowed_domains"] or p["allowed_emails"]
                or p["group_map"] or p["admin_groups"]
                or p["admin_emails"] or _rules_for(p["id"], groups or {}))


def validate_enabled(p, has_secret, groups):
    """Extra checks for a provider that is switched on. Raises ValueError."""
    pid = p["id"]
    if not p["client_id"]:
        raise ValueError(f"{pid}: client ID is required")
    if p["type"] == "oidc":
        if not _secure_url(p["issuer"]):
            raise ValueError(f"{pid}: issuer must be an https:// URL")
    elif not has_secret:
        raise ValueError(f"{pid}: GitHub needs a client secret")
    if not p["allow_any"] and not _restricted(p, groups):
        raise ValueError(
            f"{pid}: restrict who may sign in (allowed domains/emails or "
            "provider groups), or turn on 'Allow any account' on purpose")
    if not (p["default_group"] or p["group_map"] or p["admin_groups"]
            or p["admin_emails"] or _rules_for(pid, groups)):
        raise ValueError(f"{pid}: choose a default access group, or link provider groups or emails "
                         "on an access group, otherwise nobody can sign in")
    for g in [p["default_group"], *p["group_map"].values()]:
        if g and g not in groups:
            raise ValueError(f"{pid}: access group '{g}' does not exist")
        if g and "models" not in (groups.get(g) or {}):
            # A key with no models list sees every model (legacy rule), and
            # SSO keys take their grants from the group: make it explicit.
            raise ValueError(
                f"{pid}: access group '{g}' has no models list, so its "
                "members would see every model; set its models (use * for "
                "all) before mapping single sign-on users to it")


def _secret_env(pid):
    return "SSO_" + re.sub(r"[^A-Z0-9]+", "_", pid.upper()) + \
        "_CLIENT_SECRET_ENC"


def client_secret(pid):
    import secrets_vault as v
    v.reload_env()
    import os
    return v.decrypt_value(os.environ.get(_secret_env(pid)) or "") or ""


def config():
    raw = _load().get(SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    provs = []
    for p in raw.get("providers") or []:
        try:
            provs.append(normalize_provider(p))
        except ValueError:
            continue
    return {"enabled": bool(raw.get("enabled", False)),
            "public_url": str(raw.get("public_url") or "").strip()
            .rstrip("/"),
            "providers": provs}


def admin_view():
    """Config for the admin UI: secrets reduced to a set/unset flag."""
    c = config()
    groups = access.access_groups()
    people = users()
    known = {}
    for u in people:
        for g in u["provider_groups"]:
            known.setdefault(u["provider"], set()).add(g)
    with _HEALTH_LOCK:
        health = {k: dict(v) for k, v in _HEALTH.items()}
    for p in c["providers"]:
        p["client_secret_set"] = bool(client_secret(p["id"]))
        mine = [u for u in people if u["provider"] == p["id"] and not u["pending"]]
        p["users"] = len(mine)
        p["last_login"] = max([u["last_login"] for u in mine] or [0])
        p["health"] = health.get(p["id"], {})
        p["warnings"] = provider_warnings(p, groups, p["client_secret_set"])
    # provider groups seen at sign-in, for the group editor's pickers
    c["known_groups"] = {k: sorted(v) for k, v in known.items()}
    c["orphans"] = sum(1 for u in people if u["orphan"])
    return c


@_settings_locked
def save_config(data):
    """Validate and persist the whole SSO block. Returns admin_view()."""
    import secrets_vault as v
    if not isinstance(data, dict):
        raise ValueError("config must be an object")
    public_url = str(data.get("public_url") or "").strip().rstrip("/")
    if public_url:
        u = urllib.parse.urlsplit(public_url)
        if u.scheme not in ("https", "http") or not u.hostname \
                or u.query or u.fragment:
            raise ValueError("public URL must look like https://farm.example"
                             ".com")
    cur = _load()
    raw_groups = cur.get(access.GROUPS_SETTINGS_KEY) or {}
    if not isinstance(raw_groups, dict):
        raw_groups = {}
    provs, seen, secrets_in = [], set(), {}
    for raw in data.get("providers") or []:
        p = normalize_provider(raw)
        if p["id"] in seen:
            raise ValueError(f"duplicate provider id '{p['id']}'")
        seen.add(p["id"])
        sec = str((raw or {}).get("client_secret") or "")
        if sec:
            secrets_in[p["id"]] = sec
        # a provider's group_map moves onto the access groups (one place to manage who is in a group)
        for ext, gid in p["group_map"].items():
            if gid not in raw_groups:
                raise ValueError(f"{p['id']}: access group '{gid}' does not exist")
            g = dict(raw_groups[gid] or {})
            rules = normalize_group_sso(g.get("sso")) or {"links": [], "emails": [], "domains": []}
            link = f"{p['id']}:{ext}"
            if link not in rules["links"]:
                rules["links"].append(link)
            g["sso"] = rules
            raw_groups[gid] = g
        p["group_map"] = {}
        provs.append(p)
    groups = {str(k): (dict(v) if isinstance(v, dict) else {}) for k, v in raw_groups.items()}
    for p in provs:
        if p["enabled"]:
            validate_enabled(p, bool(secrets_in.get(p["id"]) or client_secret(p["id"])), groups)
    old_ids = {p["id"] for p in config()["providers"]}
    if raw_groups:
        cur[access.GROUPS_SETTINGS_KEY] = raw_groups
    cur[SETTINGS_KEY] = {"enabled": bool(data.get("enabled")),
                         "public_url": public_url, "providers": provs}
    settings_store._dump_settings_yaml_preserving(
        cur, settings_store.SETTINGS_FILE)
    for pid, sec in secrets_in.items():
        v.set_env_value(_secret_env(pid), v.encrypt_value(sec))
    for pid in old_ids - seen:
        try:
            v.delete_env_value(_secret_env(pid))
        except Exception:
            pass
    # a removed provider's people are signed out now; their keys stay, listed for clean-up
    gone = old_ids - seen
    if gone:
        end_sessions([e for e in sso_entries(cur).values() if e["sso"].get("provider") in gone])
    _DISCOVERY.clear()
    _JWKS.clear()
    return admin_view()


def provider(pid, require_enabled=True):
    c = config()
    for p in c["providers"]:
        if p["id"] == pid:
            if require_enabled and not (c["enabled"] and p["enabled"]):
                raise SSOError("disabled")
            return p
    raise SSOError("disabled")


def public_providers():
    """What the login screen shows: enabled providers only, no settings."""
    c = config()
    if not c["enabled"]:
        return []
    return [{"id": p["id"], "label": p["label"], "type": p["type"]}
            for p in c["providers"] if p["enabled"]]


# ---------------- URLs ----------------

def public_base(request):
    base = config()["public_url"]
    if base:
        return base
    scope = getattr(request, "scope", {}) or {}
    h = access._scope_headers(scope)
    scheme = scope.get("scheme") or "http"
    host = h.get("host") or ""
    actual = ((scope.get("client") or (None,))[0] or "")
    if access._is_trusted_proxy(actual):
        scheme = (h.get("x-forwarded-proto") or scheme).split(",")[0].strip()
        host = (h.get("x-forwarded-host") or host).split(",")[0].strip()
    return f"{scheme}://{host}"


def redirect_uri(request, pid):
    return f"{public_base(request)}/api/auth/sso/{pid}/callback"


# ---------------- HTTP (patchable in tests) ----------------

def _http_get(url, headers=None):
    import httpx
    try:
        r = httpx.get(url, headers=headers or {}, timeout=10,
                      follow_redirects=False)
    except Exception as e:
        raise SSOError("unreachable", str(e))
    if r.status_code != 200:
        raise SSOError("unreachable", f"GET {url}: HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise SSOError("token", f"GET {url}: not JSON")


def _http_post(url, data, headers=None):
    import httpx
    try:
        r = httpx.post(url, data=data, headers=headers or {}, timeout=10,
                       follow_redirects=False)
    except Exception as e:
        raise SSOError("unreachable", str(e))
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or not isinstance(body, dict):
        raise SSOError("token", f"token endpoint HTTP {r.status_code}: "
                                f"{body.get('error', '') if isinstance(body, dict) else ''}")
    return body


_DISCOVERY = {}
_JWKS = {}
_CACHE_LOCK = threading.Lock()


def discovery(p, force=False):
    iss = p["issuer"]
    now = time.time()
    with _CACHE_LOCK:
        hit = _DISCOVERY.get(iss)
    if hit and not force and now - hit[0] < 3600:
        return hit[1]
    doc = _http_get(iss + "/.well-known/openid-configuration")
    if not isinstance(doc, dict) or \
            str(doc.get("issuer") or "").rstrip("/") != iss:
        raise SSOError("config", "discovery issuer does not match the "
                                 "configured issuer")
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not _secure_url(doc.get(k)):
            raise SSOError("config", f"discovery {k} missing or not https")
    if doc.get("userinfo_endpoint") and \
            not _secure_url(doc["userinfo_endpoint"]):
        doc = dict(doc)
        doc.pop("userinfo_endpoint")
    with _CACHE_LOCK:
        _DISCOVERY[iss] = (now, doc)
    return doc


def _jwks(uri, force=False):
    now = time.time()
    with _CACHE_LOCK:
        hit = _JWKS.get(uri)
    if hit and not force and now - hit[0] < 600:
        return hit[1]
    doc = _http_get(uri)
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, list):
        raise SSOError("token", "JWKS has no keys")
    with _CACHE_LOCK:
        _JWKS[uri] = (now, keys)
    return keys


# ---------------- state (one-time, browser-bound) ----------------

_STATES = {}
_STATE_LOCK = threading.Lock()


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _new_state(pid, next_path):
    state = secrets.token_urlsafe(32)
    rec = {"pid": pid, "nonce": secrets.token_urlsafe(24),
           "verifier": secrets.token_urlsafe(48), "t": time.time(),
           "next": next_path}
    with _STATE_LOCK:
        now = time.time()
        for k in [k for k, r in _STATES.items() if now - r["t"] > STATE_TTL]:
            _STATES.pop(k, None)
        while len(_STATES) >= _MAX_STATES:
            _STATES.pop(next(iter(_STATES)))
        _STATES[state] = rec
    return state, rec


def _pop_state(state):
    with _STATE_LOCK:
        rec = _STATES.pop(state or "", None)
    if not rec or time.time() - rec["t"] > STATE_TTL:
        return None
    return rec


def safe_next(path):
    """Only same-site relative paths; anything else goes to '/'."""
    p = str(path or "")
    if not p.startswith("/") or p.startswith("//") or "\\" in p \
            or any(ord(c) < 32 for c in p):
        return "/"
    return p[:512]


# ---------------- flow ----------------

def _wants_groups(p):
    """read the user's provider groups: something maps them, and the admin's group pickers list them"""
    return bool(p["group_map"] or p["admin_groups"]
                or _links_for(p["id"], access.access_groups()))


def start(request, pid, next_path="/"):
    """(authorization URL, state) for the browser redirect."""
    p = provider(pid)
    state, rec = _new_state(pid, safe_next(next_path))
    challenge = _b64(hashlib.sha256(rec["verifier"].encode()).digest())
    params = {"response_type": "code", "client_id": p["client_id"],
              "redirect_uri": redirect_uri(request, pid), "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    if p["type"] == "github":
        scope = "read:user user:email"
        if _wants_groups(p):
            scope += " read:org"
        params["scope"] = p["scopes"] or scope
        params["allow_signup"] = "false"
        return GITHUB_AUTHORIZE + "?" + urllib.parse.urlencode(params), state
    disc = discovery(p)
    params["scope"] = p["scopes"] or "openid email profile"
    if "openid" not in params["scope"].split():
        params["scope"] = "openid " + params["scope"]
    params["nonce"] = rec["nonce"]
    sep = "&" if "?" in disc["authorization_endpoint"] else "?"
    return disc["authorization_endpoint"] + sep + \
        urllib.parse.urlencode(params), state


def _token_request(p, token_url, request, code, verifier):
    data = {"grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect_uri(request, p["id"]),
            "code_verifier": verifier, "client_id": p["client_id"]}
    headers = {"Accept": "application/json"}
    sec = client_secret(p["id"])
    if sec:
        if p["token_auth"] == "basic" and p["type"] == "oidc":
            q = urllib.parse.quote
            cred = f"{q(p['client_id'], safe='')}:{q(sec, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(
                cred.encode()).decode()
        else:
            data["client_secret"] = sec
    return _http_post(token_url, data, headers)


def verify_id_token(p, disc, id_token, nonce):
    import jwt
    try:
        header = jwt.get_unverified_header(id_token)
    except Exception:
        raise SSOError("token", "malformed ID token")
    alg = header.get("alg")
    if alg not in _ALGS:
        raise SSOError("token", f"ID token algorithm {alg!r} not allowed")
    kid = header.get("kid")

    def pick(keys):
        cands = [k for k in keys if isinstance(k, dict)
                 and (kid is None or k.get("kid") == kid)
                 and k.get("use", "sig") == "sig"]
        return cands[0] if len(cands) == 1 or (cands and kid) else None

    jwk = pick(_jwks(disc["jwks_uri"]))
    if jwk is None:
        jwk = pick(_jwks(disc["jwks_uri"], force=True))  # key rotation
    if jwk is None:
        raise SSOError("token", "no matching signing key")
    try:
        key = jwt.PyJWK(jwk, algorithm=alg).key
        claims = jwt.decode(
            id_token, key, algorithms=[alg], audience=p["client_id"],
            issuer=disc["issuer"], leeway=60,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError as e:
        raise SSOError("token", f"ID token rejected: {e}")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and \
            claims.get("azp") != p["client_id"]:
        raise SSOError("token", "ID token azp does not match client")
    if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise SSOError("token", "ID token nonce mismatch")
    return claims


def _as_groups(v):
    if isinstance(v, str):
        return [v] if v.strip() else []
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    return []


def _oidc_identity(p, request, code, rec):
    disc = discovery(p)
    tok = _token_request(p, disc["token_endpoint"], request, code,
                         rec["verifier"])
    idt = tok.get("id_token")
    if not idt:
        raise SSOError("token", "no ID token returned")
    claims = verify_id_token(p, disc, idt, rec["nonce"])
    info = {}
    need = (not claims.get("email")
            or (_wants_groups(p) and p["groups_claim"] not in claims))
    if need and disc.get("userinfo_endpoint") and tok.get("access_token"):
        try:
            info = _http_get(disc["userinfo_endpoint"], {
                "Authorization": f"Bearer {tok['access_token']}",
                "Accept": "application/json"})
        except SSOError:
            info = {}
        if not isinstance(info, dict) or \
                str(info.get("sub") or "") != str(claims["sub"]):
            info = {}
    email = str(claims.get("email") or info.get("email") or "").strip()
    verified = claims.get("email_verified",
                          info.get("email_verified", False))
    if isinstance(verified, str):
        verified = verified.lower() == "true"
    return {"sub": str(claims["sub"]), "email": email.lower(),
            "email_verified": bool(verified),
            "name": str(claims.get("name") or info.get("name")
                        or claims.get("preferred_username") or ""),
            "groups": _as_groups(claims.get(p["groups_claim"],
                                            info.get(p["groups_claim"])))}


def _github_identity(p, request, code, rec):
    tok = _token_request(p, GITHUB_TOKEN, request, code, rec["verifier"])
    at = tok.get("access_token")
    if not at:
        raise SSOError("token", f"GitHub: {tok.get('error') or 'no token'}")
    h = {"Authorization": f"Bearer {at}",
         "Accept": "application/vnd.github+json"}
    user = _http_get(GITHUB_API + "/user", h)
    if not isinstance(user, dict) or not user.get("id"):
        raise SSOError("token", "GitHub user lookup failed")
    email, verified = "", False
    try:
        for e in _http_get(GITHUB_API + "/user/emails", h) or []:
            if isinstance(e, dict) and e.get("primary"):
                email = str(e.get("email") or "")
                verified = bool(e.get("verified"))
    except SSOError:
        pass
    groups = []
    if _wants_groups(p):
        for o in _http_get(GITHUB_API + "/user/orgs?per_page=100", h) or []:
            if isinstance(o, dict) and o.get("login"):
                groups.append(o["login"])
        for t in _http_get(GITHUB_API + "/user/teams?per_page=100", h) or []:
            if isinstance(t, dict) and t.get("slug"):
                org = (t.get("organization") or {}).get("login") or ""
                groups.append(f"{org}/{t['slug']}" if org else t["slug"])
    return {"sub": str(user["id"]), "email": email.lower(),
            "email_verified": verified,
            "name": str(user.get("name") or user.get("login") or ""),
            "groups": groups}


def finish(request, pid, code, state, cookie_state):
    """Validate the callback and return (provider, identity, next_path)."""
    if not state or not cookie_state or \
            not hmac.compare_digest(str(state), str(cookie_state)):
        raise SSOError("state")
    rec = _pop_state(state)
    if not rec or rec["pid"] != pid:
        raise SSOError("state")
    p = provider(pid)
    if not code:
        raise SSOError("provider")
    ident = (_github_identity if p["type"] == "github"
             else _oidc_identity)(p, request, code, rec)
    return p, ident, rec["next"]


def _trusted_email(p, ident):
    """the email rules may act on: verified, or the provider is set not to require it"""
    email = ident.get("email") or ""
    return email if (ident.get("email_verified") or not p["require_verified_email"]) else ""


def sso_entries(cur=None):
    """{token: key entry} for every key tied to single sign-on (signed-in users and invites)"""
    keys = (cur if cur is not None else _load()).get(access.KEYS_SETTINGS_KEY) or {}
    if not isinstance(keys, dict):
        return {}
    return {t: e for t, e in keys.items() if isinstance(e, dict) and isinstance(e.get("sso"), dict)}


def _find_entry(entries, p, ident, trusted_email):
    """(token, entry) for this identity: its own key by (provider, subject), else an admin's invite for
    its trusted email (this provider or any). (None, None) when it has neither."""
    for t, e in entries.items():
        s = e["sso"]
        if s.get("provider") == p["id"] and str(s.get("sub") or "") == ident["sub"] and not s.get("pending"):
            return t, e
    if trusted_email:
        for t, e in entries.items():
            s = e["sso"]
            if s.get("pending") and (s.get("email") or "").lower() == trusted_email \
                    and s.get("provider") in ("*", p["id"]):
                return t, e
    return None, None


def matched_groups(p, ident, trusted_email, groups):
    """(access groups this identity belongs in by the groups' own rules, matched by an exact email rule)"""
    ext = set(ident.get("groups") or [])
    domain = trusted_email.rsplit("@", 1)[-1] if "@" in trusted_email else ""
    out, by_email = [], False
    for gid, r in group_rules(groups).items():
        hit = any(link.split(":", 1)[0] in ("*", p["id"]) and link.split(":", 1)[1] in ext
                  for link in r["links"])
        if trusted_email and trusted_email in r["emails"]:
            hit = by_email = True
        if domain and domain in r["domains"]:
            hit = True
        if hit:
            out.append(gid)
    for g in ident.get("groups") or []:   # an older provider-side map (moved onto groups at the next save)
        fg = p["group_map"].get(g)
        if fg and fg not in out:
            out.append(fg)
    return out, by_email


def authorize(p, ident):
    """(farm groups, admin) for an identity, or raise SSOError."""
    email = ident.get("email") or ""
    trusted_email = _trusted_email(p, ident)
    if email and email in p["blocked_emails"]:
        raise SSOError("not_allowed")
    _tok, ent = _find_entry(sso_entries(), p, ident, trusted_email)
    if ent and ent.get("disabled"):
        raise SSOError("disabled_user")
    invited = bool(ent and ent["sso"].get("pending"))
    ext = set(ident.get("groups") or [])
    admin = bool(ext & set(p["admin_groups"])) or bool(
        trusted_email and trusted_email in p["admin_emails"])
    known = access.access_groups()
    matched, by_email = matched_groups(p, ident, trusted_email, known)
    if p["allowed_domains"] or p["allowed_emails"]:
        domain = trusted_email.rsplit("@", 1)[-1] if "@" in trusted_email \
            else ""
        ok = bool(trusted_email) and (domain in p["allowed_domains"]
                                      or trusted_email in p["allowed_emails"])
        # an admin's invite or an exact email on a group names this person on purpose
        if not ok and not admin and not invited and not by_email:
            raise SSOError("email" if email and not trusted_email
                           else "not_allowed")
    elif not p["allow_any"] and not admin and not matched and not invited:
        raise SSOError("not_allowed")
    if ent and ent["sso"].get("groups_locked"):
        # set in the farm: the provider does not move this person's groups or admin flag
        groups = [g for g in ent.get("groups") or [] if g in known]
        admin = bool(ent.get("admin"))
    else:
        groups = list(matched)
        if not groups and p["default_group"]:
            groups = [p["default_group"]]
    if not groups and not admin:
        raise SSOError("not_allowed")
    for g in groups:
        # fail closed if a group was deleted or lost its models list after it was linked
        if g not in known or "models" not in (known.get(g) or {}):
            raise SSOError("config", f"access group '{g}' is missing or "
                                     "has no models list")
    return groups, admin


def login_name(pid, sub):
    digest = hashlib.sha256(f"{pid}\0{sub}".encode()).hexdigest()[:16]
    return f"{LOGIN_PREFIX}{pid}-{digest}"


def is_sso_login(name):
    """True for SSO login rows in any spelling the vault normalizes to
    (LOGIN_SSO_...): 'sso-google-ab12', 'sso_google_ab12', 'SSO google'."""
    n = re.sub(r"[^A-Z0-9]+", "_", str(name or "").upper()).strip("_")
    return n.startswith("SSO_")


def _unique_name(keys, tok, display, pid):
    others = {(e or {}).get("name") for t, e in keys.items()
              if t != tok and isinstance(e, dict)}
    return f"{display} ({pid})" if display in others else display


@_settings_locked
def upsert_key(p, ident, groups, admin):
    """Find or create the access key for (provider, subject); an invite for this person's email is bound
    to them here. Returns (token, changed) where `changed` means grants moved and the caller should run
    the access-save hook."""
    cur = _load()
    keys = cur.get(access.KEYS_SETTINGS_KEY) or {}
    if not isinstance(keys, dict):
        keys = {}
    tok, ent = _find_entry(sso_entries(cur), p, ident, _trusted_email(p, ident))
    old = (ent or {}).get("sso") or {}
    link = {"provider": p["id"], "sub": ident["sub"],
            "email": ident.get("email") or old.get("email") or "",
            "last_login": int(time.time()),
            "provider_groups": [str(g)[:200] for g in (ident.get("groups") or [])][:200]}
    if old.get("groups_locked"):
        link["groups_locked"] = True
    display = ident.get("email") or ident.get("name") or \
        f"{p['id']}:{ident['sub'][:12]}"
    if tok is None:
        tok = access.generate_token()
        keys[tok] = {"name": _unique_name(keys, tok, display, p["id"]), "models": [],
                     "admin": bool(admin), "admin_unrestricted": True, "limits": {},
                     "groups": list(groups), "sso": link}
        changed = True
    else:
        ent = dict(keys[tok])
        before = (ent.get("groups"), ent.get("admin"), ent.get("name"))
        ent["sso"] = link
        if old.get("pending") or (p["sync_on_login"] and not old.get("groups_locked")):
            ent["groups"] = list(groups)
            ent["admin"] = bool(admin)
            ent["name"] = _unique_name(keys, tok, display, p["id"])
        keys[tok] = ent
        changed = bool(old.get("pending")) or before != (ent.get("groups"), ent.get("admin"),
                                                         ent.get("name"))
    cur[access.KEYS_SETTINGS_KEY] = keys
    settings_store._dump_settings_yaml_preserving(
        cur, settings_store.SETTINGS_FILE)
    return tok, changed


# ---------------- people (admin) ----------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def end_sessions(entries):
    """sign these SSO users out everywhere (their web sessions), returning how many ended"""
    import secrets_vault as v
    names = [login_name(e["sso"].get("provider"), e["sso"].get("sub"))
             for e in entries if e["sso"].get("sub")]
    try:
        return v.end_web_sessions(names)
    except Exception:
        return 0


def _forget_logins(entries):
    import secrets_vault as v
    for e in entries:
        if e["sso"].get("sub"):
            try:
                v.delete_web_login(login_name(e["sso"].get("provider"), e["sso"].get("sub")))
            except Exception:
                pass


def users(cur=None):
    """every SSO user and invite, for the admin list (tokens are the caller's to mask)"""
    cur = cur if cur is not None else _load()
    provs = {p["id"]: p for p in config()["providers"]}
    out = []
    for t, e in sso_entries(cur).items():
        s = e["sso"]
        pid = s.get("provider") or ""
        out.append({"token": t, "name": e.get("name") or "", "provider": pid,
                    "provider_label": "any provider" if pid == "*" else (provs.get(pid) or {}).get("label") or pid,
                    "email": s.get("email") or "", "last_login": s.get("last_login") or 0,
                    "provider_groups": list(s.get("provider_groups") or []),
                    "groups": list(e.get("groups") or []), "admin": bool(e.get("admin")),
                    "groups_locked": bool(s.get("groups_locked")), "pending": bool(s.get("pending")),
                    "disabled": bool(e.get("disabled")),
                    "orphan": pid != "*" and pid not in provs})
    out.sort(key=lambda u: (u["orphan"], u["pending"], (u["email"] or u["name"]).lower()))
    return out


@_settings_locked
def invite(email, provider_id="*", groups=(), admin=False, groups_locked=True):
    """Add someone before their first sign-in: an entry that binds to the first sign-in with this trusted
    email (from this provider, or any). Returns the new token."""
    email = str(email or "").strip().lower()
    if not _EMAIL_RE.match(email):
        raise ValueError("enter an email address")
    pid = str(provider_id or "*").strip().lower() or "*"
    if pid != "*" and pid not in {p["id"] for p in config()["providers"]}:
        raise ValueError(f"no single sign-on provider '{pid}'")
    known = access.access_groups()
    groups = [str(g).strip() for g in (groups or []) if str(g).strip()]
    for g in groups:
        if g not in known:
            raise ValueError(f"access group '{g}' does not exist")
        if "models" not in (known.get(g) or {}):
            raise ValueError(f"access group '{g}' has no models list; set its models (use * for all) first")
    if not groups and not admin:
        raise ValueError("pick at least one access group (or make them an admin)")
    cur = _load()
    keys = cur.get(access.KEYS_SETTINGS_KEY) or {}
    if not isinstance(keys, dict):
        keys = {}
    for e in sso_entries(cur).values():
        s = e["sso"]
        if (s.get("email") or "").lower() == email and (pid == "*" or s.get("provider") in ("*", pid)):
            raise ValueError(f"{email} is already {'invited' if s.get('pending') else 'a single sign-on user'}")
    tok = access.generate_token()
    keys[tok] = {"name": _unique_name(keys, tok, email, pid), "models": [], "admin": bool(admin),
                 "admin_unrestricted": True, "limits": {}, "groups": groups,
                 "sso": {"provider": pid, "sub": "", "email": email, "pending": True,
                         "groups_locked": bool(groups_locked)}}
    cur[access.KEYS_SETTINGS_KEY] = keys
    settings_store._dump_settings_yaml_preserving(cur, settings_store.SETTINGS_FILE)
    return tok


@_settings_locked
def update_user(tok, disabled=None, groups_locked=None, groups=None, admin=None):
    """change an SSO user: turning them off signs them out everywhere"""
    cur = _load()
    keys = cur.get(access.KEYS_SETTINGS_KEY) or {}
    ent = keys.get(tok) if isinstance(keys, dict) else None
    if not isinstance(ent, dict) or not isinstance(ent.get("sso"), dict):
        raise KeyError(tok)
    ent = dict(ent)
    ent["sso"] = dict(ent["sso"])
    if groups is not None:
        known = access.access_groups()
        groups = [str(g).strip() for g in groups if str(g).strip()]
        for g in groups:
            if g not in known:
                raise ValueError(f"access group '{g}' does not exist")
        ent["groups"] = groups
        ent["sso"]["groups_locked"] = True   # set by hand: the provider no longer moves them
    if admin is not None:
        ent["admin"] = bool(admin)
        ent["sso"]["groups_locked"] = True
    if groups_locked is not None:
        ent["sso"]["groups_locked"] = bool(groups_locked)
    if disabled is not None:
        if disabled:
            ent["disabled"] = True
        else:
            ent.pop("disabled", None)
    keys[tok] = ent
    cur[access.KEYS_SETTINGS_KEY] = keys
    settings_store._dump_settings_yaml_preserving(cur, settings_store.SETTINGS_FILE)
    ended = end_sessions([ent]) if disabled else 0
    return {"ok": True, "sessions_ended": ended}


@_settings_locked
def remove_users(tokens):
    """remove SSO users (or invites): their keys, logins and open sessions"""
    cur = _load()
    keys = cur.get(access.KEYS_SETTINGS_KEY) or {}
    gone = [keys.pop(t) for t in list(tokens)
            if isinstance(keys.get(t), dict) and isinstance(keys[t].get("sso"), dict)]
    if not gone:
        return {"removed": 0, "sessions_ended": 0}
    cur[access.KEYS_SETTINGS_KEY] = keys
    settings_store._dump_settings_yaml_preserving(cur, settings_store.SETTINGS_FILE)
    ended = end_sessions(gone)
    _forget_logins(gone)
    return {"removed": len(gone), "sessions_ended": ended}


def orphan_tokens():
    return [u["token"] for u in users() if u["orphan"]]


# ---------------- health ----------------

_HEALTH = {}
_HEALTH_LOCK = threading.Lock()


def record_result(pid, ok, code="", detail=""):
    """a sign-in's outcome, for the provider's status in the admin view (since the farm started)"""
    with _HEALTH_LOCK:
        h = _HEALTH.setdefault(pid, {})
        if ok:
            h["last_ok_at"] = int(time.time())
        else:
            h.update(last_error_at=int(time.time()), last_error=ERRORS.get(code, code),
                     last_error_detail=str(detail or "")[:300])


def provider_warnings(p, groups, has_secret):
    """what will stop this provider's people signing in, worded for the admin"""
    out = []
    if p["enabled"] and not p["client_id"]:
        out.append("no client ID")
    if p["enabled"] and p["type"] == "github" and not has_secret:
        out.append("no client secret stored")
    for gid, r in group_rules(groups).items():
        if any(link.split(":", 1)[0] in ("*", p["id"]) for link in r["links"]) \
                and "models" not in (groups.get(gid) or {}):
            out.append(f"access group '{gid}' has no models list: its members are refused")
    if p["default_group"]:
        g = groups.get(p["default_group"])
        if g is None:
            out.append(f"default access group '{p['default_group']}' no longer exists")
        elif "models" not in g:
            out.append(f"default access group '{p['default_group']}' has no models list")
    if p["enabled"] and not (p["default_group"] or p["admin_groups"] or p["admin_emails"]
                             or _rules_for(p["id"], groups)):
        out.append("nobody can sign in: no default group and no group links or emails")
    return out


def create_session(p, ident, tok, admin):
    """Vault login row (unusable password) + a normal web session id."""
    import secrets_vault as v
    name = login_name(p["id"], ident["sub"])
    v.set_web_login(name, None, tok, admin)
    v.set_env_value(f"{v._login_env_key(name)}_PASS", PASS_MARKER + p["id"])
    sid = secrets.token_urlsafe(24)
    v.set_web_session(sid, name)
    return sid
