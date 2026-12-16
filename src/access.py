"""API-key identity gate.

Identity = `Authorization: Bearer <key>` / `X-Api-Key` header, resolved
against the ACCESS KEYS table in config/settings.yaml (`access_keys:`
block) — edited from the Access tab, never hard-coded:

    access_keys:
      sk-dad-a1b2c3:            # the literal token clients send
        name: Dad               # label only
        models:                 # EXACT grants: mid or mid--variant
          - Huihui-Qwen3.6-35B-A3B-Q4_K-128k--dad
          - laya-q8-0
        admin: false            # true = control surfaces (Access tab...)

Same visibility mechanism as before: config_loader._is_private_visible
consults contextvars per request, set by app.py's IpGateMiddleware from
the resolved key. A key with `models:` sees ONLY those tokens (exact
grants — bare mid = base entry only, mid--label = that variant). Keys
with NO `models:` (or any request with NO key once keys exist) see
everything per the open-mode semantics. In-process callers (boot
reconcile, tuner, stats, agent housekeeping) see everything — the gate is
opt-in hiding, never an accidental lockout.

Admin status is a KEY FLAG, not an IP: `admin: true` keys open control
surfaces (Access tab & its APIs) independent of what `models:` scopes.

Loopback stays trusted for the operator console (farm's own fetches —
tuner, boot reconcile, stats collectors — present no key by design).

`private: true` composes unchanged: such a model is invisible to every
key-scoped request regardless of grant membership (scoping can only
narrow, never widen past the private gate).

Behavior for missing/unknown keys matches the OLD unknown-IP behavior:
_restricted True (private gate closed), allow None (no list narrowing).
With NO keys configured at all: everything open (pre-Access farm).

Thread-model: gate state is a contextvar, so concurrent requests can't
see each other's scope, and worker threads spawned inside a scoped
request inherit it (run_in_threadpool copies context).
"""
import contextvars
import hashlib
import os
import re
import time
import secrets

from runtime_paths import data_dir

VIEWS_SETTINGS_KEY = "views"            # legacy block, read for migration view
ADMIN_IPS_SETTINGS_KEY = "admin_ips"    # legacy, no longer grants trust
ADMINS_UNRESTRICTED_KEY = "admins_unrestricted"  # legacy flag, moot under keys
KEYS_SETTINGS_KEY = "access_keys"
GROUPS_SETTINGS_KEY = "access_groups"
ADDON_IDS = ("mcp", "skills", "prompts", "agents", "plugins", "memory",
             "terminal")
CATALOG_IDS = ("mcp", "skills", "prompts", "plugins")
SURFACE_IDS = ("tests", "serve", "logs", "code_terminals", "machines", "groups")
QUOTA_WINDOWS = ("day", "week", "month")


def normalize_limits(raw):
    """Normalize per-key request limits: {day,week,month} positive ints.

    Missing/zero/negative = unlimited (omitted from the result).
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    for period in QUOTA_WINDOWS:
        try:
            n = int(raw.get(period) or 0)
        except (TypeError, ValueError):
            continue
        if n > 0:
            out[period] = n
    return out

# Always-trusted anchors: loopback (operator console, farm's own
# in-process fetches). Everything else identifies by KEY.
_TRUSTED_ANCHORS = {"127.0.0.1", "::1"}
# Additional reverse proxies allowed to set X-Forwarded-For / Proto
# (comma-separated IPs/CIDRs). Loopback is always trusted as a proxy.
_EXTRA_TRUSTED_PROXIES = {
    x.strip() for x in (os.environ.get("FARM_TRUSTED_PROXIES") or "").split(",")
    if x.strip()
}
_REQUIRE_AUTH = str(os.environ.get("FARM_REQUIRE_AUTH") or "").lower() in (
    "1", "true", "yes", "on")
TRUSTED_IPS = _TRUSTED_ANCHORS  # legacy name kept for callers only

# contextvar: exact-token allowlist for THIS request; None = unrestricted
_view_allow: contextvars.ContextVar = contextvars.ContextVar(
    "access_view_allow", default=None)

# per-request Farm Addons MCP server allowlist: None = all, set = only those
# server ids/namespaces. Set from the key record ("mcp_servers").
_mcp_allow: contextvars.ContextVar = contextvars.ContextVar(
    "access_mcp_allow", default=None)

# per-request Farm Addons tool-level grants: None = all tools, or a dict
# {"allow": set|None, "deny": set} of "<server>::<tool>" / "<tool>" patterns.
_mcp_tools: contextvars.ContextVar = contextvars.ContextVar(
    "access_mcp_tools", default=None)

# whether this key may call tools flagged destructive (default True for
# legacy keys; a key can opt out with mcp_destructive: false).
_mcp_destructive: contextvars.ContextVar = contextvars.ContextVar(
    "access_mcp_destructive", default=True)

_restricted: contextvars.ContextVar = contextvars.ContextVar(
    "access_restricted", default=False)

_key_name: contextvars.ContextVar = contextvars.ContextVar(
    "access_key_name", default=None)

_key_admin: contextvars.ContextVar = contextvars.ContextVar(
    "access_key_admin", default=False)

# raw auth headers of the current request, for server-side calls that must
# re-enter the public Qdrant proxy endpoint with the caller's identity.
_request_auth: contextvars.ContextVar = contextvars.ContextVar(
    "access_request_auth", default=None)
_request_peer: contextvars.ContextVar = contextvars.ContextVar(
    "access_request_peer", default=None)

# strict/unrestricted chip synced from the request's key record (see
# set_key_unrestricted) — admins_unrestricted legacy path reads it too
_key_unrestricted: contextvars.ContextVar = contextvars.ContextVar(
    "access_key_unrestricted", default=True)

# full raw record (incl. per-key `ui:` theme state) resolved at middleware
# time — contextvar so settings endpoints read THEIR caller's ui safely
def raw_key_record():
    """The raw key record resolved for THIS request (middleware), or
    None. Reader seam for identity-scoped surfaces (loaded-model list)."""
    return _raw_key_record.get()

_raw_key_record: contextvars.ContextVar = contextvars.ContextVar(
    "access_key_raw", default=None)


def current_key_record():
    """The caller's raw key record ({name, models, admin, ui}) or None
    (console/loopback, keyless, or in-process callers)."""
    return _raw_key_record.get()


_SETTINGS_CACHE = {"key": None, "data": {}}


def _load_settings():
    try:
        import yaml

        p = os.environ.get("FARM_SETTINGS_FILE") or _settings_path()
        st = os.stat(p)
        key = (p, st.st_mtime_ns, st.st_size)
        if _SETTINGS_CACHE.get("key") == key:
            return _SETTINGS_CACHE["data"]
        with open(p, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        _SETTINGS_CACHE["key"] = key
        _SETTINGS_CACHE["data"] = data
        return data
    except Exception:
        return {}


def _settings_path():
    return os.path.join(data_dir(), "config", "settings.yaml")


def _normalize_mcp_tools(raw):
    """Normalize a key's ``mcp_tools`` grant.

    Accepts a list (allowlist) or a dict ``{allow: [...], deny: [...]}``.
    Patterns are ``<server>::<tool>``, ``<server>::*``, ``*::<tool>``,
    ``<tool>`` or ``*``. Returns ``None`` (unrestricted) or
    ``{"allow": set|None, "deny": set}``.
    """
    if raw is None:
        return None

    def _as_set(val):
        if val is None:
            return None
        if isinstance(val, str):
            val = [val]
        return {str(x).strip() for x in val if str(x).strip()}

    if isinstance(raw, dict):
        allow = _as_set(raw.get("allow")) if "allow" in raw else None
        deny = _as_set(raw.get("deny")) or set()
        if allow is None and not deny:
            return None
        return {"allow": allow, "deny": deny}
    allow = _as_set(raw)
    if not allow:
        return None
    return {"allow": allow, "deny": set()}



def access_groups() -> dict:
    """Access groups from settings.yaml. Groups are additive grants applied
    to every key that lists them; they never replace the key's own grants."""
    raw = _load_settings().get(GROUPS_SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for gid, ent in raw.items():
        gid = str(gid).strip()
        if not gid:
            continue
        out[gid] = dict(ent) if isinstance(ent, dict) else {}
    return out


def _as_list(v):
    if v is None or v == "*":
        return None
    if isinstance(v, str):
        v = [v]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def _merge_allow(current, incoming):
    """Merge an additive allowlist. None means unrestricted."""
    if incoming is None:
        return None
    vals = _as_list(incoming)
    if vals is None:
        return None
    if current is None:
        return None
    out = set(_as_list(current) or [])
    out.update(vals)
    return sorted(out)


def _merge_group_grants(ent: dict, groups: dict) -> dict:
    """Apply group grants as DEFAULTS for absent key fields.

    Once a key has an explicit value (including an empty list), the key wins.
    This lets the UI copy a group's defaults into a new key and then edit them.
    """
    gids = ent.get("groups") or []
    if isinstance(gids, str):
        gids = [gids]
    gids = [str(g).strip() for g in gids if str(g).strip()]
    if not gids:
        return ent
    out = dict(ent)
    out["groups"] = gids
    group_defs = [groups.get(gid) or {} for gid in gids]

    if not out.get("models"):
        model_groups = [g.get("models") for g in group_defs if "models" in g]
        if model_groups:
            star = any(_as_list(v) is None or "*" in (_as_list(v) or [])
                       for v in model_groups)
            if star:
                out["models"] = []
            else:
                merged = set()
                for v in model_groups:
                    merged.update(_as_list(v) or [])
                out["models"] = sorted(merged)

    for field in ("skills", "plugins", "mcp_servers", "prompts", "agents",
                  "harness_backends"):
        if out.get(field) is not None:
            continue
        vals = [g.get(field) for g in group_defs if field in g]
        if not vals:
            continue
        star = any(_as_list(v) is None or "*" in (_as_list(v) or [])
                   for v in vals)
        if star:
            out[field] = None
        else:
            merged = set()
            for v in vals:
                merged.update(_as_list(v) or [])
            out[field] = sorted(merged)

    if out.get("mcp_tools") is None:
        for g in group_defs:
            if "mcp_tools" not in g:
                continue
            inc = g.get("mcp_tools")
            if inc is None or inc == "*":
                out["mcp_tools"] = None
                continue
            if isinstance(inc, list):
                inc = {"allow": inc, "deny": []}
            if isinstance(inc, dict):
                out["mcp_tools"] = {"allow": _as_list(inc.get("allow")),
                                    "deny": _as_list(inc.get("deny")) or []}

    for g in group_defs:
        if "mcp_destructive" in g and "mcp_destructive" not in out:
            out["mcp_destructive"] = bool(g.get("mcp_destructive"))
        if "memory_pools" in g and not out.get("memory_pools"):
            vals = _as_list(g.get("memory_pools"))
            out["memory_pools"] = ["*"] if vals is None or "*" in (vals or []) else vals
        if "memory_scopes" in g and not out.get("memory_scopes"):
            vals = _as_list(g.get("memory_scopes"))
            out["memory_scopes"] = (["*"] if vals is None
                                    or "*" in (vals or []) else vals)
        if "admin" in g and "admin" not in out:
            out["admin"] = bool(g.get("admin"))
        if "terminal" in g and "terminal" not in out:
            out["terminal"] = bool(g.get("terminal"))
        if "assistant" in g and "assistant" not in out:
            out["assistant"] = bool(g.get("assistant"))
        for field in ("addons", "catalogs", "surfaces"):
            if field in g and field not in out:
                vals = _as_list(g.get(field))
                # "*" stays "*" (everything); absent stays absent, which for
                # addons/surfaces means nothing (see _feature_set)
                out[field] = ["*"] if vals is None or "*" in (vals or []) else vals
        if isinstance(g.get("limits"), dict) and "limits" not in out:
            out["limits"] = dict(g["limits"])
        if "harness_backend_default" in g and "harness_backend_default" not in out:
            out["harness_backend_default"] = str(g.get("harness_backend_default") or "")
    return out

def _feature_set(ent: dict, field: str, ids) -> "set | None":
    """A key's addons or surfaces: None = every one ("*"), else the granted set.
    A non-admin key that never had the field (and no group giving it) gets none:
    features are granted, never assumed. Admins see everything regardless."""
    raw = ent.get(field)
    if raw is None:
        return None if ent.get("admin") else set()
    vals = [raw] if isinstance(raw, str) else list(raw or [])
    toks = {str(x).strip() for x in vals if str(x).strip()}
    if "*" in toks:
        return None
    return {x for x in toks if x in ids}


def access_keys():
    """access_keys: table normalized: {token: {name, models(set),
    admin(bool), unrestricted(bool)}}. Bad entries skipped — one typo
    never breaks the gate. The chip reads BOTH spellings it has been
    written under over time (admin_unrestricted legacy, unrestricted
    current) — absent = True (unrestricted), matching legacy keys."""
    raw = _load_settings().get(KEYS_SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for tok, ent in raw.items():
        tok = str(tok).strip()
        if not tok:
            continue
        if not isinstance(ent, dict):
            ent = {}
        ent = _merge_group_grants(ent, access_groups())
        models = ent.get("models") or []
        if isinstance(models, str):
            models = [models]
        models = {str(m).strip() for m in models if str(m).strip()}
        mcp_servers = ent.get("mcp_servers")
        if mcp_servers is None:
            mcp_set = None  # legacy: unrestricted
        else:
            if isinstance(mcp_servers, str):
                mcp_servers = [mcp_servers]
            mcp_set = {str(m).strip() for m in mcp_servers if str(m).strip()}
        mcp_tools = _normalize_mcp_tools(ent.get("mcp_tools"))
        mcp_destructive = bool(ent.get("mcp_destructive", True))
        skills = ent.get("skills")
        if skills is None:
            skills_set = None  # legacy: unrestricted
        else:
            if isinstance(skills, str):
                skills = [skills]
            skills_set = {str(s).strip() for s in skills if str(s).strip()}
        plugins = ent.get("plugins")
        if plugins is None:
            plugins_set = None
        else:
            if isinstance(plugins, str):
                plugins = [plugins]
            plugins_set = {str(x).strip() for x in plugins if str(x).strip()}
        prompts = ent.get("prompts")
        if prompts is None:
            prompts_set = None
        else:
            if isinstance(prompts, str):
                prompts = [prompts]
            prompts_set = {str(x).strip() for x in prompts if str(x).strip()}
        agents = ent.get("agents")
        if agents is None:
            agents_set = None  # legacy: all static/custom agents
        else:
            if isinstance(agents, str):
                agents = [agents]
            agents_set = {str(x).strip() for x in agents if str(x).strip()}
        harness_backends = ent.get("harness_backends")
        if harness_backends is None:
            harness_backends_set = None  # unrestricted: all granted definitions
        else:
            if isinstance(harness_backends, str):
                harness_backends = [harness_backends]
            harness_backends_set = {str(x).strip()
                                    for x in harness_backends if str(x).strip()}
        addons_set = _feature_set(ent, "addons", ADDON_IDS)
        catalogs = ent.get("catalogs")
        if catalogs is None:
            catalogs_set = None
        else:
            vals = ([catalogs] if isinstance(catalogs, str) else list(catalogs or []))
            catalogs_set = {str(x).strip() for x in vals
                            if str(x).strip() in CATALOG_IDS}
        surfaces_set = _feature_set(ent, "surfaces", SURFACE_IDS)
        memory_pools = ent.get("memory_pools")
        mem = {}
        mem_all = False
        if memory_pools is not None:
            vals = ([memory_pools] if isinstance(memory_pools, str)
                    else list(memory_pools or []))
            toks = {str(x).strip() for x in vals if str(x).strip()}
            if "*" in toks:
                mem_all = True
            for pool in toks:
                if pool == "*":
                    continue
                prov, _, name = pool.partition(":")
                if not name:
                    continue
                if prov == "obsidian":
                    mem["obsidian"] = set(mem.get("obsidian") or []) | {name}
                else:
                    mem.setdefault(prov, set()).add(name)
        else:
            memory = ent.get("memory")
            if isinstance(memory, dict):
                for prov, val in memory.items():
                    prov = str(prov).strip()
                    if not prov:
                        continue
                    if val is None:
                        mem[prov] = None
                        continue
                    vals = [val] if isinstance(val, str) else list(val or [])
                    ss = {str(x).strip() for x in vals if str(x).strip()}
                    mem[prov] = None if "*" in ss else ss
            qd = ent.get("qdrant")
            if "qdrant" not in mem and qd is not None:
                vals = [qd] if isinstance(qd, str) else list(qd or [])
                ss = {str(x).strip() for x in vals if str(x).strip()}
                mem["qdrant"] = None if "*" in ss else ss
        memory_scopes = ent.get("memory_scopes")
        if memory_scopes is None:
            scopes_out = None
        else:
            vals = ([memory_scopes] if isinstance(memory_scopes, str)
                    else list(memory_scopes or []))
            ss = {str(x).strip() for x in vals if str(x).strip()}
            scopes_out = ["*"] if "*" in ss else sorted(ss)
        if mem_all or any(v is None for v in mem.values()):
            mem_all = True
            pools_out = ["*"]
        else:
            pools_out = sorted(f"{prov}:{name}"
                               for prov, vals in mem.items()
                               for name in (vals or []))
        qdrant_set = mem.get("qdrant", set())
        out[tok] = {"name": str(ent.get("name") or tok),
                    # a disabled key stays listed (so "keys exist" holds) but no lookup accepts it
                    "disabled": bool(ent.get("disabled")),
                    "models": models,
                    "mcp_servers": mcp_set,
                    "mcp_tools": mcp_tools,
                    "mcp_destructive": mcp_destructive,
                    "skills": skills_set,
                    "plugins": plugins_set,
                    "prompts": prompts_set,
                    "agents": agents_set,
                    "harness_backends": harness_backends_set,
                    "harness_backend_default": str(
                        ent.get("harness_backend_default") or ""),
                    "assistant": bool(ent.get("assistant", True)),
                    "addons": addons_set,
                    "catalogs": catalogs_set,
                    "surfaces": surfaces_set,
                    "terminal": bool(ent.get("terminal", True)),
                    "groups": ent.get("groups") or [],
                    "memory": mem,
                    "memory_pools": pools_out,
                    "memory_scopes": scopes_out,
                    "memory_all": mem_all,
                    "qdrant": qdrant_set,
                    "admin": bool(ent.get("admin", False)),
                    "limits": normalize_limits(ent.get("limits")),
                    "unrestricted": bool(ent.get(
                        "unrestricted",
                        ent.get("admin_unrestricted", True)))}
    return out


def generate_token(prefix="sk-farm"):
    return f"{prefix}-{secrets.token_urlsafe(18)}"


def request_key(request) -> str:
    """Access key from Authorization: Bearer / X-Api-Key (first found)."""
    hdr = (request.headers.get("authorization") or "").strip()
    if hdr.lower().startswith("bearer "):
        hdr = hdr[7:].strip()
    if not hdr:
        hdr = (request.headers.get("x-api-key") or "").strip()
    return hdr


def set_request_auth(headers: dict | None) -> None:
    _request_auth.set(dict(headers or {}))


def request_auth_headers() -> dict:
    """Auth headers (Authorization / X-Api-Key / cookie) of THIS request."""
    return dict(_request_auth.get() or {})


def set_request_peer(peer) -> None:
    """Store the ASGI client (host, port) for THIS request."""
    _request_peer.set(peer)


def request_peer():
    return _request_peer.get()


def reset_request_auth() -> None:
    _request_auth.set(None)
    _request_peer.set(None)


def request_token_from_scope(scope) -> str:
    """Token from a raw ASGI scope: Bearer/X-Api-Key header first, then
    the web-login session cookie (vault resolves login → access key).
    Cookie sessions are how browsers carry identity — same scoping, no
    manual key paste."""
    headers = {k.decode() if isinstance(k, bytes) else k:
               v.decode() if isinstance(v, bytes) else v
               for k, v in (scope.get("headers") or [])}
    auth = (headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if tok:
            return tok
    tok = (headers.get("x-api-key") or "").strip()
    if tok:
        return tok
    # Firefox can reject/drop the HttpOnly session cookie; the UI mirrors
    # the same session id in a header as a fallback.
    sid = (headers.get("x-farm-session") or "").strip()
    if sid:
        return _session_token(sid)
    cookie = (headers.get("cookie") or "")
    for part in cookie.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == "farm_session":
                return _session_token(v.strip())
    return ""


def _session_token(sid: str) -> str:
    """sid -> the access-key token mapped to that login (vault)."""
    try:
        import secrets_vault as _vault
        user = _vault.get_web_session(sid)
        if not user:
            return ""
        _set_session_user(user)  # contextvar for /api/auth/me UI report
        rec = _vault.get_web_login(user)
        if rec and rec.get("key"):
            return rec["key"]  # already decrypted by get_web_login
    except Exception:
        pass
    return ""


# who the COOKIE session belongs to (key model has no user concept; the
# login layer does — surfaced by /api/auth/me only)
_session_user: contextvars.ContextVar = contextvars.ContextVar(
    "access_session_user", default=None)


def _set_session_user(user):
    return _session_user.set(user or None)


def session_user():
    """The logged-in username for THIS request (cookie sessions), or
    None when identity came from a direct key / no identity."""
    return _session_user.get()


def key_record(token: str):
    """{name, models, admin, unrestricted} for a token, or None. `ui` (per-key theme
    state) rides through untouched for the settings endpoints."""
    tok = (token or "").strip()
    raw = _load_settings().get(KEYS_SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        return None
    ent = raw.get(tok)
    if not isinstance(ent, dict) or ent.get("disabled"):
        return None  # unknown, or switched off by an admin: refused everywhere
    out = access_keys().get(tok) or {"name": tok, "models": set(),
                                     "mcp_servers": None, "mcp_tools": None,
                                     "mcp_destructive": True, "skills": None,
                                     "memory": {}, "memory_pools": [],
                                     "memory_scopes": None,
                                     "memory_all": False, "qdrant": None,
                                     "prompts": None, "terminal": True,
                                     "assistant": True, "addons": None,
                                     "catalogs": None, "surfaces": None,
                                     "groups": [], "admin": False}
    # the chip writes `admin_unrestricted` (legacy name for the same
    # switch); expose BOTH spellings so every consumer sees one truth
    unres = ent.get("unrestricted", ent.get("admin_unrestricted", True))
    out["unrestricted"] = bool(unres)
    out["admin_unrestricted"] = out["unrestricted"]
    out["ui"] = ent.get("ui") if isinstance(ent.get("ui"), dict) else {}
    return out


def _fold_name(name) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def person_name(request) -> str:
    """Who this caller is, as a name that never stands for two people: names a
    per-person sandbox home and memory collection.

    A signed-in user is their login name (logins are unique). A key is its
    display name only when that name is unambiguous: no other key, and no other
    person's login, has the same name once case and symbols are folded.
    Otherwise it is a stable id of its own ("k-" + hash), so two keys both
    called "dad" never share a home or a memory. "" when there is no key."""
    try:
        name = (session_user() or "").strip()
    except Exception:
        name = ""
    if name:
        return name
    try:
        tok = (request_key(request) or request_token_from_scope(request.scope) or "").strip()
    except Exception:
        tok = ""
    rec = current_key_record() or {}
    name = str(rec.get("name") or "").strip()
    if not tok:
        return name
    hit = _PERSON_CACHE.get(tok)
    if hit and hit[0] > time.monotonic() and hit[1] == name:
        return hit[2]
    out = _person_for_key(tok, name)
    _PERSON_CACHE[tok] = (time.monotonic() + 30, name, out)
    return out


_PERSON_CACHE: dict = {}


def _person_for_key(tok: str, name: str) -> str:
    own = "k-" + hashlib.sha256(("person:" + tok).encode()).hexdigest()[:12]
    folded = _fold_name(name)
    if not folded:
        return own
    try:
        same = [t for t, e in access_keys().items()
                if _fold_name((e or {}).get("name")) == folded]
    except Exception:
        return own
    if same and same != [tok]:
        return own
    try:
        import secrets_vault
        for login in secrets_vault.list_web_logins():
            if _fold_name(login) == folded:
                if ((secrets_vault.get_web_login(login) or {}).get("key") or "") != tok:
                    return own
    except Exception:
        return own
    return name


def features_for_record(rec: dict) -> dict:
    rec = rec or {}
    if rec.get("admin"):
        return {"assistant": True,
                "addons": {x: True for x in ADDON_IDS},
                "catalogs": {x: True for x in CATALOG_IDS},
                "surfaces": {x: True for x in SURFACE_IDS}}
    addons = rec.get("addons")
    catalogs = rec.get("catalogs")
    surfaces = rec.get("surfaces")
    addons_map = {x: (addons is None or x in addons) for x in ADDON_IDS}
    cat_map = {x: (catalogs is None or x in catalogs) and addons_map.get(x, False)
               for x in CATALOG_IDS}
    surface_map = {x: (surfaces is None or x in surfaces) for x in SURFACE_IDS}
    return {"assistant": bool(rec.get("assistant", True)),
            "addons": addons_map, "catalogs": cat_map,
            "surfaces": surface_map,
            "harness_backends": rec.get("harness_backends"),
            "harness_backend_default": str(
                rec.get("harness_backend_default") or "")}


def features_for_request(request) -> dict:
    tok = (request_key(request)
           or request_token_from_scope(request.scope) or "").strip()
    if not tok:
        return {"assistant": True,
                "addons": {x: True for x in ADDON_IDS},
                "catalogs": {x: True for x in CATALOG_IDS},
                "surfaces": {x: True for x in SURFACE_IDS}}
    rec = key_record(tok)
    return features_for_record(rec) if rec else {
        "assistant": False,
        "addons": {x: False for x in ADDON_IDS},
        "catalogs": {x: False for x in CATALOG_IDS}}


def _addon_for_path(path: str) -> str:
    p = str(path or "")
    if p == "/mcp" or p.startswith("/mcp/") or p.startswith("/api/addons/mcp"):
        return "mcp"
    if p.startswith("/api/addons/skills") or p.startswith("/skills"):
        return "skills"
    if p.startswith("/api/addons/prompts") or p.startswith("/prompts"):
        return "prompts"
    if (p.startswith("/api/addons/agents") or p == "/agents"
            or p.startswith("/agents/")
            or p.startswith("/.well-known/agents")):
        return "agents"
    if p.startswith("/api/addons/plugins"):
        return "plugins"
    if (p.startswith("/api/addons/qdrant") or p.startswith("/api/addons/rag")
            or p.startswith("/api/addons/graph")
            or p.startswith("/api/addons/memory")):
        return "memory"
    if p.startswith("/api/addons/terminal") or p.startswith("/api/terminal"):
        return "terminal"
    return ""


def _catalog_for_path(path: str, addon: str) -> str:
    p = str(path or "")
    if addon == "mcp" and p.startswith("/api/addons/mcp/registry"):
        return "mcp"
    if addon == "skills" and (p.startswith("/api/addons/skills/catalog")
                              or p.startswith("/api/addons/skills/registry")
                              or p.startswith("/api/addons/skills/index")):
        return "skills"
    if addon == "prompts" and p.startswith("/api/addons/prompts/catalog"):
        return "prompts"
    if addon == "plugins" and p.startswith("/api/addons/plugins/catalog"):
        return "plugins"
    return ""


def _surface_for_path(path: str) -> str:
    p = str(path or "")
    if p.startswith("/api/assistant"):
        return ""
    # Farm Addon endpoints have their own gate above; don't classify /api/addons/terminal.
    if p.startswith("/api/addons") or p.startswith("/skills") or p.startswith("/prompts"):
        return ""
    if p == "/ws/logs/stream" or p.startswith("/ws/logs"):
        return "logs"
    if p == "/ws/terminal" or p.startswith("/api/terminal"):
        return "code_terminals"
    if (p.startswith("/api/chat") or p.startswith("/api/vision")
            or p.startswith("/api/audio") or p.startswith("/api/embeddings")
            or p.startswith("/api/decision")
            or (p.startswith("/api/models/") and p.endswith("/test"))):
        return "tests"
    if (p.startswith("/api/launch") or p.startswith("/api/swap-groups")
            or p.startswith("/api/stats/history")
            or p.startswith("/api/swap/activity")
            or p.startswith("/api/swap/launch")
            or p.startswith("/api/swap/stop")
            or p.startswith("/api/swap/load")
            or p.startswith("/api/swap/evict")
            or p.startswith("/api/swap/push")
            or p.startswith("/api/swap/preview")
            or p.startswith("/api/swap/settings")
            or p.startswith("/api/swap/reload-status")
            or p.startswith("/api/swap/capture")
            or (p.startswith("/api/models/") and (p.endswith("/pin") or p.endswith("/swap-disable")))):
        return "serve"
    if (p.startswith("/api/machines") or p.startswith("/api/discover")
            or p.startswith("/api/hardware") or p.startswith("/api/readiness")
            or p.startswith("/api/tools/install") or p.startswith("/api/model-sync")
            or p.startswith("/api/install-llama-cpp")):
        return "machines"
    if p.startswith("/api/groups"):
        return "groups"
    return ""


def feature_denial_for_path(path: str, rec: dict, method: str = "") -> str:
    if not rec or rec.get("admin"):
        return ""
    p = str(path or "")
    if p.startswith("/api/assistant") and not bool(rec.get("assistant", True)):
        return "assistant"
    addon = _addon_for_path(p)
    if addon:
        allowed = rec.get("addons")
        if allowed is not None and addon not in allowed:
            return addon
        cat = _catalog_for_path(p, addon)
        if cat:
            cats = rec.get("catalogs")
            if cats is not None and cat not in cats:
                return "catalog:" + cat
        return ""
    surface = _surface_for_path(p)
    if surface:
        allowed = rec.get("surfaces")
        if allowed is not None and surface not in allowed:
            # Visualizer/dashboard need read-only machine topology even when
            # the Machines editor is not granted. Mutations stay blocked.
            if (surface == "machines" and p.startswith("/api/machines")
                    and str(method or "").upper() in ("GET", "HEAD")):
                return ""
            return surface
    return ""


# ---- admin-by-default control gate -------------------------------------
# `feature_denial_for_path` only narrows the surfaces a key was granted; it
# never decided what a NON-ADMIN may change. Many control routes have no
# surface at all (restart, app/agent/engine updates, installs, downloads,
# settings, start-all/stop-all) and used to be reachable by every key. This
# gate is default-deny for writes: a non-admin key may only mutate the
# user-facing routes below, or the explicitly listed operations of a surface
# it was granted (the surface check itself already ran). Anything else that
# changes state needs an admin key. Reads keep their existing per-route
# scoping, except the file browser, which lists arbitrary host directories.
import re as _re

_MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")
_ADMIN_ONLY_READ_PREFIXES = ("/api/fs/",)
_USER_WRITE_PREFIXES = (
    "/api/assistant",       # Harness (own per-key gates)
    "/api/addons",          # Farm Addons (own per-addon/admin gates)
    "/api/auth/",           # login/logout/change-password/bootstrap
    "/api/companion/pair",  # pair a companion to the caller's own key
)
_USER_WRITE_EXACT = {
    "/api/views/whoami", "/api/accordion", "/api/flow/layout",
    "/api/onboarding/mark",
    "/api/models/icons/resolve",  # cached icon lookup used by every picker
}
# Operational writes a non-admin may perform when its surface is granted.
# Credential/trust operations (add/edit/delete machines, token rotation,
# agent/engine updates, installs, swap binary settings) are NOT listed:
# they stay admin-only even with the surface.
_SURFACE_WRITE_RES = tuple(_re.compile(p) for p in (
    r"^/api/themes/custom(/[^/]+)?$",
    r"^/api/(chat|vision|audio|embeddings|decision)(/.*)?$",
    r"^/api/models/[^/]+/test$",
    r"^/api/launch(/stop)?$",
    r"^/api/swap/(launch|stop|push|evict-all|load/[^/]+|evict/[^/]+)$",
    r"^/api/swap-groups(/[^/]+)?$",
    r"^/api/models/[^/]+/(pin|swap-disable)$",
    r"^/api/stats/history/interval$",
    r"^/api/terminal/sessions/[^/]+$",
    r"^/api/groups(/[^/]+)?$",
    r"^/api/discover$",
    r"^/api/machines/(probe|detect-all|agent-check|[^/]+/detect)$",
))


def admin_denial_for_path(path: str, rec: dict, method: str = "") -> str:
    """'' when allowed, else 'admin' (non-admin key on an admin-only path).

    Runs after `feature_denial_for_path`, so a surface-listed write here has
    already been checked against the key's `surfaces` grant."""
    if not rec or rec.get("admin"):
        return ""
    p = str(path or "")
    m = str(method or "").upper()
    if p.startswith(_ADMIN_ONLY_READ_PREFIXES):
        return "admin"
    if m not in _MUTATING_METHODS:
        return ""
    if p.startswith(_USER_WRITE_PREFIXES) or p in _USER_WRITE_EXACT:
        return ""
    if any(r.match(p) for r in _SURFACE_WRITE_RES):
        return ""
    return "admin"


def _host_of(value: str) -> str:
    v = str(value or "").strip().lower()
    if "://" in v:
        v = v.split("://", 1)[1]
    return v.split("/", 1)[0]


def cross_site_cookie_request(method: str, headers: dict,
                              websocket: bool = False) -> bool:
    """True when a browser sent the session COOKIE (no key header) on a
    state-changing request or WebSocket from another origin.

    SameSite=Lax already stops most cross-site cookie use; this is the
    defence-in-depth check (older browsers, same-site sibling hosts, and
    cross-site WebSocket hijacking, which SameSite does not cover for
    top-level navigations). Requests without an Origin header (CLI tools,
    the companion's native clients) and key-authenticated requests are
    not affected: they carry no ambient credential."""
    h = {str(k).lower(): v for k, v in (headers or {}).items()}
    if not websocket and str(method or "").upper() not in _MUTATING_METHODS:
        return False
    if h.get("authorization") or h.get("x-api-key"):
        return False
    if "farm_session=" not in str(h.get("cookie") or ""):
        return False
    origin = str(h.get("origin") or "").strip()
    if not origin:
        return False
    if origin.lower() == "null":
        return True
    allowed = {_host_of(h.get("host")), _host_of(h.get("x-forwarded-host"))}
    allowed.discard("")
    return _host_of(origin) not in allowed


SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
    (b"content-security-policy",
     b"frame-ancestors 'self'; object-src 'none'; base-uri 'self'"),
)


def request_skills_allow(request):
    """Skill-slug allowlist for THIS request's key.

    None = all skills (no key / console / admin). A set = the exact slugs the
    key may see (empty set when the key is invalid). Mirrors request_key /
    session-cookie resolution so browser sessions and API keys agree.
    """
    tok = (request_key(request)
           or request_token_from_scope(request.scope) or "").strip()
    if not tok:
        return None
    rec = key_record(tok)
    if not rec:
        return set()
    if rec.get("admin"):
        return None
    from farm_addons import skills
    return skills.scope_for_record(rec, tok)


def request_plugins_allow(request):
    """Desktop-plugin allowlist for THIS request's key.

    None = all plugins (console/admin); a set = exact plugin IDs.
    """
    tok = (request_key(request)
           or request_token_from_scope(request.scope) or "").strip()
    if not tok:
        return None
    rec = key_record(tok)
    if not rec:
        return set()
    if rec.get("admin"):
        return None
    val = rec.get("plugins")
    return set(val or [])


def request_prompts_allow(request):
    """Prompt-slug allowlist for THIS request's key.

    None = all prompts (console/admin); a set = exact slugs.
    """
    tok = (request_key(request)
           or request_token_from_scope(request.scope) or "").strip()
    if not tok:
        return None
    rec = key_record(tok)
    if not rec:
        return set()
    if rec.get("admin"):
        return None
    val = rec.get("prompts")
    return set(val or [])


def request_memory_allow(request, provider):
    """Collection allowlist for THIS key and provider (qdrant/obsidian/...).

    None = all (no key / console / admin / explicit "*"). A set = exact names
    (empty set = no access; missing provider = no access).
    """
    tok = (request_key(request)
           or request_token_from_scope(request.scope) or "").strip()
    if not tok:
        return None
    rec = key_record(tok)
    if not rec:
        return set()
    if rec.get("admin"):
        return None
    if rec.get("memory_all"):
        return None
    mem = rec.get("memory") or {}
    val = mem.get(provider, set())
    return val


def request_qdrant_allow(request):
    return request_memory_allow(request, "qdrant")


def _is_trusted_proxy(ip):
    if not ip:
        return False
    if ip in _TRUSTED_ANCHORS or ip in _EXTRA_TRUSTED_PROXIES:
        return True
    try:
        import ipaddress as _ipa
        addr = _ipa.ip_address(ip)
        for item in _EXTRA_TRUSTED_PROXIES:
            try:
                if addr in _ipa.ip_network(item, strict=False):
                    return True
            except ValueError:
                pass
    except ValueError:
        pass
    return False


def _scope_headers(scope):
    return {k.decode() if isinstance(k, bytes) else k:
            v.decode() if isinstance(v, bytes) else v
            for k, v in (scope.get("headers") or [])}


def peer_ip_scope(scope):
    """Real client IP, honoring X-Forwarded-For only from a trusted proxy.

    Without this, nginx on the same host makes every request look like the
    loopback operator console and the UI/gateway would silently skip auth.
    """
    actual = ((scope.get("client") or (None,))[0] or "")
    if not _is_trusted_proxy(actual):
        return actual
    h = _scope_headers(scope)
    for key in ("x-forwarded-for", "x-real-ip"):
        val = (h.get(key) or "").strip()
        if val:
            return val.split(",")[0].strip()
    return actual


def peer_ip(request):
    return peer_ip_scope(getattr(request, "scope", {}) or {})


def request_ip(request):
    """Real client IP for THIS request (proxy-aware when trusted)."""
    return peer_ip(request)


def cookie_secure(request):
    """Set Secure cookies when TLS is terminated by a trusted proxy."""
    if str(os.environ.get("FARM_COOKIE_SECURE") or "").lower() in (
            "1", "true", "yes", "on"):
        return True
    actual = ((getattr(request, "scope", {}).get("client") or (None,))[0] or "")
    if not _is_trusted_proxy(actual):
        return False
    h = _scope_headers(getattr(request, "scope", {}) or {})
    proto = (h.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


# ---- legacy IP-API shims: identity is key-first now; IPs grant nothing ----

def _ip_or_net(ip):
    """ipaddress object for a literal IP or CIDR, else None."""
    import ipaddress as _ipa
    try:
        return _ipa.ip_address(ip)
    except ValueError:
        pass
    try:
        return _ipa.ip_network(ip, strict=False)
    except ValueError:
        return None


def admin_ips():
    """LEGACY: kept for call-site compat. Grants nothing."""
    return set()


def admins_unrestricted():
    """LEGACY: per-key `admin:` flags replaced the global mode."""
    return False


def ip_trusted(ip):
    """Trusted = loopback anchors, a configured admin IP/CIDR, OR a
    non-IP-literal peer token ("testclient" from Starlette's TestClient,
    background threads' missing peer) — in-process callers are never
    accidentally locked out; a real socket request always carries an IP
    literal peer, so this branch can't be reached by a network client."""
    ip = (ip or "").strip()
    if not ip or ip in _TRUSTED_ANCHORS:
        return True
    obj = _ip_or_net(ip)
    if obj is None:
        return True  # not an IP literal -> in-process token, not a peer
    for admin in admin_ips():
        net = _ip_or_net(admin)
        if net is None:
            continue
        if obj == net or (hasattr(net, "netmask") and not hasattr(net, "ip")
                          and obj in net):
            return True
    return False


def request_trusted(request):
    return ip_trusted(request_ip(request))


def view_for_ip(ip):
    """LEGACY: IPs never scope. Returns None always."""
    return None


def view_for_key(token):
    """Grant record {name, models, admin} for a token, or None."""
    return key_record(token)


def set_view_allow(models):
    """Middleware hook: scope THIS request context. None/empty clears."""
    return _view_allow.set(set(models) if models else None)


def view_allow():
    """Exact-token allowlist for the current request, or None = open."""
    return _view_allow.get()


def set_mcp_allow(servers):
    """Middleware hook: MCP server allowlist for THIS request.

    None = unrestricted (legacy/console); a set restricts to those server
    ids/namespaces; an empty set means none.
    """
    if servers is None:
        return _mcp_allow.set(None)
    return _mcp_allow.set(set(servers))


def mcp_allow():
    """MCP server allowlist for the current request, or None = all."""
    return _mcp_allow.get()


def set_mcp_tools(record):
    """Middleware hook: tool-level grant + destructive permission for THIS
    request. ``record`` is a key record (or None for console/unrestricted)."""
    if not record:
        _mcp_tools.set(None)
        return _mcp_destructive.set(True)
    _mcp_tools.set(record.get("mcp_tools"))
    return _mcp_destructive.set(bool(record.get("mcp_destructive", True)))


def mcp_tool_allow():
    """Tool-level grant for the current request, or None = all tools."""
    return _mcp_tools.get()


def mcp_destructive_allow():
    """Whether the current key may call destructive tools (default True)."""
    return _mcp_destructive.get()


def set_restricted(value=True):
    return _restricted.set(bool(value))


def trust_current_thread():
    """Context manager for in-process background threads (boot
    reconcile, tuner, stats): force gate OPEN for this thread's
    context, restore on exit. Background housekeeping must always see
    every model — the HTTP gate is what hides scopes from requests."""
    from contextlib import contextmanager

    @contextmanager
    def _open():
        tok = _restricted.set(False)
        try:
            yield
        finally:
            _restricted.reset(tok)

    return _open()
def gate_open():
    return not _restricted.get()


def set_key_name(name):
    return _key_name.set(name or None)


def key_display_name():
    return _key_name.get()


def set_key_admin(value):
    return _key_admin.set(bool(value))


def set_key_unrestricted(value):
    """Sync the strict/unrestricted chip contextvar from the request's
    key record (restrict_scope_from_key). Default True = unrestricted,
    matching legacy keys that never wrote the chip."""
    return _key_unrestricted.set(bool(value))


def is_admin(request_or_record):
    """Admin check for CONTROL surfaces. Accepts the RESOLVED RECORD
    (dict) — control checks run after the middleware resolved context:
    the contextvar is checked first, then a record/token argument."""
    if _key_admin.get():
        return True
    if isinstance(request_or_record, dict):
        return bool(request_or_record.get("admin"))
    if isinstance(request_or_record, str):
        rec = key_record(request_or_record)
        if rec:
            return rec["admin"]
    return False


def admin_sees_everything():
    """True when THIS context is admin AND its unrestricted chip is on —
    the old 'trusted' meaning for whoami/Live-check rendering. Strict
    admins (chip off) get control surfaces but their model VISIBILITY
    stays scoped to the key's grants — the contextvar is synced in
    restrict_scope_from_key; a direct-record consumer passes the rec."""
    rec = _raw_key_record.get()
    if rec is not None:
        return bool(rec.get("admin")) and bool(rec.get(
            "unrestricted", rec.get("admin_unrestricted", True)))
    return bool(_key_admin.get()) and bool(_key_unrestricted.get())


# Paths reachable WITHOUT a credential. Default-deny: anything not listed
# here (every /api and /ws route, plus root routes like /img-proxy) needs a
# credential. The login/bootstrap UX and the static shell live here.
_PUBLIC_PATHS = {
    "/", "/favicon.ico", "/index.html", "/health", "/sw.js",
    "/skills", "/skills/index.json",
    "/prompts", "/prompts/index.json",
    "/agents", "/agents/index.json",
    "/.well-known/skills", "/.well-known/skills/index.json",
    "/.well-known/agents", "/.well-known/agents/index.json",
    "/companion/pair",
}
_PUBLIC_PREFIXES = ("/static/", "/skills/", "/prompts/", "/agents/",
                    "/.well-known/skills/", "/.well-known/agents/")
_PUBLIC_API_PATHS = {
    "/api/auth/login", "/api/auth/me", "/api/auth/logout",
    "/api/auth/bootstrap", "/api/version", "/api/app-version",
    "/api/companion/pair/exchange",
}


# Single sign-on: the login-screen provider list, and the redirect pair a
# signed-out browser must reach (each validates its own one-time state).
_PUBLIC_SSO_RE = _re.compile(
    r"^/api/auth/sso/(providers|[a-z0-9][a-z0-9-]{0,31}/(start|callback))$")


def path_needs_auth(path: str) -> bool:
    """Default-deny: True unless the path is in the public allowlist."""
    if not path:
        return False
    if path in _PUBLIC_PATHS or path in _PUBLIC_API_PATHS:
        return False
    if _PUBLIC_SSO_RE.match(path):
        return False
    if path.startswith(_PUBLIC_PREFIXES):
        return False
    return True


def first_run() -> bool:
    """No access keys configured yet — there is no credential to demand, so
    the create-admin/bootstrap flow must be reachable. Once any key exists
    (a login or bootstrap creates one) the strict gate takes over."""
    return not access_keys()


def setup_peer_ok(client) -> bool:
    """Whether a peer may use the setup window (no key yet): this machine or a
    private network (LAN, VPN, Tailscale). A farm whose port is reachable from
    the internet is never claimable from there before its first key exists.
    `client` is the ASGI scope's client tuple, or a host string."""
    import ipaddress
    host = client[0] if isinstance(client, (tuple, list)) and client else client
    try:
        ip = ipaddress.ip_address(str(host or "").split("%")[0])
    except ValueError:
        # no network address: a unix socket or an in-process transport. A
        # remote peer always arrives with an IP.
        return True
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return not ip.is_global


def first_run_open(scope) -> bool:
    """first_run() for this request: the setup window, private peers only."""
    return first_run() and setup_peer_ok((scope or {}).get("client"))


def restrict_scope_from_key(scope, token: str) -> bool:
    """THE identity seam: sets _view_allow/_restricted/_key_admin for
    this request scope from the presented key. Returns True when a real
    credential (Bearer/X-Api-Key, or a session cookie that resolves to a
    key) identified this request; False otherwise. Rules:
    - no keys configured ⇒ everything open (pre-Access farm state)
    - loopback peers with no key: console visibility stays open, but this
      is NOT a credential (the strict gate still demands a login/key)
    - known key + models set ⇒ scoped context (restricted + allowlist);
      admin flag still opens control surfaces (contextvar)
    - known key, no models ⇒ unrestricted visibility
    - unknown/missing key once keys exist ⇒ restricted, allow None"""
    if scope.get("type") not in ("http", "websocket"):
        return False
    keys = access_keys()
    set_mcp_allow(None)
    set_mcp_tools(None)
    # NOTE: do NOT clear the session-user contextvar here — the cookie
    # extraction (request_token_from_scope → _session_token) may have
    # just set it for THIS request; only identity-decision paths clear it
    _raw_key_record.set(None)
    peer = peer_ip_scope(scope)
    t = (token or "").strip()
    if not keys:
        # Public/proxied deployments can force auth before keys exist.
        if _REQUIRE_AUTH and peer not in _TRUSTED_ANCHORS:
            set_restricted(True)
            set_view_allow(None)
            set_key_admin(False)
            set_key_name(None)
            return False
        set_restricted(False)
        set_view_allow(None)
        set_key_admin(False)
        set_key_name(None)
        return False
    if not t and peer in _TRUSTED_ANCHORS:
        # Console visibility stays open, but a keyless loopback request is
        # not an authenticated identity under the strict gate.
        set_restricted(False)
        set_view_allow(None)
        set_key_admin(True)
        set_key_name("console")
        return False
    # (no unconditional clears here — the cookie extraction set the
    # session-user for THIS request; the decision paths below own it)
    _raw_key_record.set(None)
    if not t:
        set_restricted(True)
        set_view_allow(None)
        set_key_admin(False)
        set_key_name(None)
        return False
    rec = key_record(t)
    if rec is None:
        set_restricted(True)
        set_view_allow(None)
        set_key_admin(False)
        set_key_name(None)
        _raw_key_record.set(None)
        _set_session_user(None)
        return False
    _raw_key_record.set(rec)
    set_key_name(rec["name"])
    set_key_admin(rec["admin"])
    mcp_scope = rec.get("mcp_servers")
    if not rec.get("admin") and mcp_scope is None:
        mcp_scope = set()
    set_mcp_allow(mcp_scope)
    set_mcp_tools(rec)
    # strict-vs-unrestricted chip: sync the contextvar so
    # admin_sees_everything() reflects THE KEY's choice (the default is
    # unrestricted for legacy keys with no chip written; farmuser-style
    # admin_unrestricted:false keys run strict = their model visibility
    # stays scoped even though control surfaces stay open)
    set_key_unrestricted(bool(rec.get(
        "unrestricted", rec.get("admin_unrestricted", True))))
    if rec["models"]:
        set_restricted(True)
        set_view_allow(rec["models"])
        # strict admin keeps the SCOPED view; unrestricted admin sees all
        if rec.get("admin") and admin_sees_everything():
            set_restricted(False)
            set_view_allow(None)
    else:
        set_restricted(False)
        set_view_allow(None)
    return True


def restrict_if_foreign(scope) -> bool:
    """LEGACY ENTRY POINT kept for app.py's middleware — extracts the
    key from the scope and delegates to restrict_scope_from_key. Returns
    True when a real credential identified the request."""
    if scope.get("type") not in ("http", "websocket"):
        return False
    return restrict_scope_from_key(scope, request_token_from_scope(scope))