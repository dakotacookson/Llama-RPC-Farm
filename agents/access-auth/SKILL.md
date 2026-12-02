---
name: access-auth
description: The access-key identity gate (default-deny middleware, key-vs-IP scoping, admin flags, memory_pools, sessions, bootstrap). Load when editing src/access.py, routes/auth.py, routes/views.py, web_shared.py, access_keys in settings.yaml, or debugging 401/404/visibility/login/setup loops.
area: backend/access
files:
  - src/access.py
  - src/routes/auth.py
  - src/routes/views.py
  - src/web_shared.py
  - config/settings.yaml
  - docs/access.md
  - tests/test_access_gate.py
  - tests/test_auth_bootstrap.py
  - tests/test_memory_pools.py
---

# Access & auth — key identity and the default-deny gate

Identity is an **access key** (`access_keys:` in `config/settings.yaml`) or a
web-login session cookie that resolves to one key. IPs grant nothing (loopback
only anchors the operator console). `app.py`'s `IpGateMiddleware` sets
per-request contextvars, then returns 401 (HTTP) / close 1008 (WS) when a path
needs auth and no valid credential is present. Visibility scoping is layered on
top of that gate, not a substitute.

## Ownership map

| File | Owns |
|---|---|
| `src/access.py` | Key table normalization, contextvars, `path_needs_auth`, `first_run`, `restrict_scope_from_key`, quotas, memory/MCP/skills grants, proxy/forwarded-IP policy. |
| `src/routes/auth.py` | `/api/auth/{me,login,logout,bootstrap,my-key,change-password}`, users CRUD, usage endpoints. |
| `src/routes/views.py` | Access tab: list/generate/update/revoke/reveal keys. |
| `src/web_shared.py` | Model-list filtering, gateway URL/headers, `LOGIN_COOKIE`, token masking, raw private lookup. |
| `config/settings.yaml` | `access_keys` (plaintext keys, grants, limits, per-key `ui`), legacy `views`. |
| `docs/access.md` | User-facing identity, client, limits, memory-pool docs. |

Single sources of truth: **`access.access_keys()`** parses the key table;
**`access.restrict_scope_from_key`** is the one identity seam; **`access.path_needs_auth`**
is the only public-path allowlist; **`web_shared._access_filter_models`** is the
model-list filter.

## Invariants & traps

- **Default-deny.** `path_needs_auth` returns True for everything except `/`,
  `/static/*`, `/skills*`, and the tiny API allowlist
  (`src/access.py:688-708`). `/docs` and `/openapi.json` are disabled in app.py.
  A new route is gated automatically; do not "helpfully" add it to the public
  list.
- **No keys configured = bootstrap window open.** `first_run()`
  (`src/access.py:711-715`) is true only when `access_keys` is empty, so the
  create-admin flow is reachable. Once any key/login exists the strict gate
  takes over (`src/access.py:740-802`).
- **Loopback is console visibility, not a credential.** Keyless loopback stays
  unscoped but does not authenticate under the strict gate
  (`src/access.py:754-761`); non-loopback keyless is restricted.
- **Key beats IP.** `admin: true` is a KEY FLAG (`src/access.py:24-26,657-669`).
  Legacy `admin_ips`/`views`-by-IP grant nothing (`src/access.py:522-560`).
- **`models:` are exact grants.** A bare `mid` grants only the base entry, not
  its variants; `mid--label` grants that variant. `_filtered_variants`
  (`src/config_loader.py:693-722`) enforces the same on the detail path.
- **`admin_unrestricted: false` (strict admin)** keeps control surfaces open but
  keeps model visibility scoped to grants (`src/access.py:785-798`). The record
  exposes both spellings (`unrestricted` / legacy `admin_unrestricted`).
- **`private: true` composes after scoping** and can only narrow
  (`config_loader._is_private_visible`, `src/config_loader.py:480-516`).
- **`memory_pools` is the current memory grant.** Flat list `"*"` or
  `["qdrant:<c>","obsidian:<v>"]`; legacy `memory:`/`qdrant:` still parsed
  (`src/access.py:221-264`). `request_memory_allow` derives per-provider grants
  (`417-440`). Absent/empty = no memory access; admin = all. The Memory tab
  hides when `/api/addons/memory/access` says none.
- **Session cookies are vault-backed and restart-safe.** `farm_session` →
  `WEB_SESSION_<sid>` → login's mapped key (`src/access.py:311-354`). The cookie
  is HttpOnly/SameSite=Lax; `secure` is derived from a trusted HTTPS proxy or
  `FARM_COOKIE_SECURE` (`src/access.py:494-504`). Never put a key in a URL.
- **Bootstrap writes the first key + login and only marks the wizard on a
  genuine fresh install.** `auth_bootstrap` sets `setup_wizard_done: false`
  only when there were no logins and no keys (`src/routes/auth.py:421-433`);
  later calls require admin/console. Never reset the marker for existing
  installs.
- **Forwarded headers are trusted only from loopback/`FARM_TRUSTED_PROXIES`**
  (`src/access.py:443-482`). Never trust `X-Forwarded-For` from the actual peer.
- **Raw tokens never leave the server.** List endpoints mask
  (`web_shared._mask_token`, `src/web_shared.py:86-89`); reveal is admin-only
  (`src/routes/views.py:99`); `/api/auth/my-key` returns only the caller's own.
- **Every quota check counts generation requests only.** `limits` are
  `{day,week,month}`, missing/0 = unlimited (`src/access.py:52-70`); enforcement
  is in the gateway, not these routes.

## Recipes

### Add a per-key grant (e.g. a new capability)

1. Add the field in the `access_keys()` normalization (`src/access.py:185-281`)
   and expose it on the record.
2. Add a `request_<x>_allow(request)` helper mirroring `request_memory_allow`.
3. Set the relevant contextvar in `restrict_scope_from_key` (if the grant is
   per-request) or read the record in the route.
4. Surface it in `GET /api/views` and the Access tab; add a `test_*` to
   `tests/test_memory_pools.py`-style isolated settings tests.

### Add a public endpoint

1. Add the exact path to `_PUBLIC_API_PATHS` or `_PUBLIC_PATHS` in
   `src/access.py:688-697`.
2. Justify it in the docstring and `docs/access.md`; default-deny is the rule.
3. Add a gate test (unauthenticated request must get the documented status).

### Change the bootstrap/setup flow

1. Account creation is `/api/auth/bootstrap`; storage/engines steps live in
   `routes/setup.py` (see `onboarding-quickstart`).
2. Keep `setup_wizard_done` semantics: only set False on a truly fresh install.
3. Update `docs/access.md` and `docs/setup.md`.

## Persistence / config / secrets

Access keys are plaintext in `config/settings.yaml` (git-ignored, `0600`).
Login password hashes, key mappings, and sessions live in `.env` via
`secrets_vault`. Per-key theme/background state is `access_keys.<key>.ui`.
Never put a raw key in a skills URL; derived tokens use
`skills_token_secret`. Do not log keys; mask them.

## Verify

```bash
.venv/bin/python -m py_compile src/access.py src/routes/auth.py src/routes/views.py src/web_shared.py
.venv/bin/python -m pytest tests/test_access_gate.py tests/test_auth_bootstrap.py tests/test_memory_pools.py tests/test_selfservice.py
```

## Sync obligations

Update `docs/access.md`, `docs/api.md`, `docs/public-api.md` when auth/endpoints
change; `farmctl` must pass a key (API-only); sync the sibling site per
`AGENTS.md`.
