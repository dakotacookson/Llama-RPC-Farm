---
name: ui-shell
description: Llama RPC Farm UI shell — nav/sections, shared app.js core (api/session/auth, tab dispatch, login + setup wizard, user/access/settings/client-config), and the global style.css layout. Load when changing nav tabs, login/bootstrap, /api/settings, themes wiring, the tab click handler, cache-busted assets, or any "one tab won't load / auth loop / settings not saving" symptom.
area: frontend
files:
  - ui/templates/index.html (nav 26-105, login/setup modals 1534-1652; sections tab-user 1167-1278, tab-settings 1279-1426, tab-access 1427-1652, tab-client-config 1109-1166)
  - ui/static/app.js (api 61-83, session 26-60, tab dispatch 339-475, user 477-777, access 778-1283, loadSettings 8624-8761, endpoints 8515-8622, login 5951-6090, setup wizard 6091-6340)
  - ui/static/style.css (base tokens 1-60, curated themes 60-508, sidebar 542-820, cards/inputs/buttons 820-1040, tabs 1971-2084, login/status 3085-3106)
  - src/routes/ui_state.py
  - src/routes/settings.py
  - src/routes/auth.py
  - src/routes/views.py
  - src/app.py (index render / _asset_version 612-632)
  - docs/development.md
---

# UI shell — app frame, identity, settings, navigation

## What it is

The shell is everything that is not a single feature tab: the FastAPI-rendered
`index.html` frame, the shared JS core every tab calls, the nav/tab dispatcher,
authentication + first-run wizard, and the global layout/theme layer. Read this
before touching nav, `api()`, `/api/settings`, login/bootstrap, or a tab that
"loads but does nothing".

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Shared HTTP/identity | `api()` 61-83, `setFarmSession` 26-33, `setAccessKey` 53-60 | — | — | `routes/auth.py`, `web_shared.py` |
| Nav + tab dispatch | click handler 396-475, `switchToTab` 348-356, `triggerTabEnter` 339-347, `_reloadSwapTab` 357-365, `ensureSwapUp` 366-395 | sidebar `nav` 26-105, `section#tab-*` per page | tabs 1971-2084 | — |
| Login / bootstrap | `showLogin` 5951-5986, `doLogin` 6022-6049, `doBootstrap` 6056-6090, `doLogout` 6012-6021 | `#login-modal` ~1580 | login modal 3085-3106 | `routes/auth.py` (`/api/auth/*`) |
| Setup wizard | 6091-6340 (`setupStep`, `showSetupWizard`, `saveSetupStorage`, `installSetupEngines`, `applySetupRecipe`, `completeSetup`) | `#setup-modal` ~1620 | — | `routes/onboarding.py`, `routes/setup.py` |
| User tab | `loadUser` 477-541, `loadUserAccessChipsLite` 731-758, `loadMyKey` 782-810, usage 542-730 | `#tab-user` 1167-1278 | usage gauges 3028-3085 | `routes/auth.py` (`/api/auth/me`, `/api/usage*`, `/api/users`) |
| Access tab | `loadAccess` 872-922, `renderAccessKeys` 923-993, key editor 1026-1161, model grid 811-865/1162-1283 | `#tab-access` 1427-1652 | access cards 1861-1880 | `routes/views.py` (`/api/views*`) |
| Settings | `loadSettings` 8624-8761, `loadToolStatus` 8762-8786, theme wiring (themes skill) | `#tab-settings` 1279-1426 | theme picker 2084-2233 | `routes/settings.py` |
| Client config | `loadEndpoints` 8588-8598, `_endpointCard` 8556-8573 | `#tab-client-config` 1109-1166 | — | `routes/endpoints.py`, `routes/onboarding.py` |

`app.js`, `style.css`, and `index.html` are **shared** with every other UI-area
skill. Always cite the function range you touched; never assume the whole file
is yours.

## Invariants & traps

- **One giant app.js, no bundler.** One script at `index.html:2507`
  (`/static/app.js?v={{ asset_v }}`); a top-level throw kills every later
  button. Keep top-level code defensive — `on()` (`app.js:8-13`) exists so a
  missing element never aborts later wiring. New static assets are linked with
  `?v={{ asset_v }}`; `asset_v` = mtime + boot id (`src/app.py:612-632`,
  `docs/development.md:27-30`). Hard-reload after a UI restart.
- **Tab activation owns page-scoped polling.** The click handler
  (`app.js:396-475`) starts/stops every per-tab timer and WS (dashboard,
  visualizer, logs, activity `sm*`, perf, downloads, user `_userTimer`). A new
  poller needs a matching `else stop…` branch or it leaks across tabs.
- **`data-tab` is the contract.** `data-tab="x"` ↔ `#tab-x`. `applyEngineHints`
  (`app.js:5746-5853`) hides engine-exclusive nav+sections via `hidden_tabs` and
  force-deactivates them; the Access tab is deliberately excluded
  (`app.js:5797-5812`) because it is trust-gated, not engine-gated.
- **`api()` never caches and attaches identity.** `cache:"no-store"` +
  `Authorization: Bearer` + `X-Farm-Session` (`app.js:61-83`); a 401 (except the
  login call) opens the login modal. Use it for every state GET; raw `fetch` is
  only for streaming/credentials.
- **Settings must not flush before the initial GET.** `loadSettings`
  (`app.js:8624-8761`) populates inputs + `applyServerUiSettings`; never
  auto-POST from a handler before it resolves. The Assistant has an explicit
  `settingsReady` guard (`app.js:18013-18018`); HF token inputs are never
  prefilled (`app.js:8651-8661`) — only a `*_set` flag crosses the wire.
- **Engine flip requires a wholesale re-GET.** `#set-save` re-fetches
  `/api/settings` and re-renders models/scan/downloads/launch
  (`app.js:8670-8710`) because POST omits `ui_manifest`. Never merge.
- **Setup wizard ≠ account bootstrap.** Account is `/api/auth/bootstrap`;
  `/api/setup/*` covers storage + `setup_wizard_done`. Never reset the marker on
  existing installs.

## Recipes
### Add a top-level nav tab

1. Add `<button data-tab="mytab">` in the right `nav-sec` (`index.html:26-105`;
   feature gates like `assistant_enabled` 38-40, `hidden` 98-104).
2. Add `<section id="tab-mytab" class="tab">` next to its peers.
3. Add a click-handler branch (`app.js:396-475`): load on enter, stop timers in
   the matching `else`.
4. Add CSS under `style.css:1971-2084`; engine-exclusive tabs go in
   `ui_manifest.hidden_tabs` (`src/engine_manifest.py`), not a JS engine check.
5. Verify `node --check ui/static/app.js`.

### Add/edit a Settings field

1. Add the input to `#tab-settings` (`index.html:1279-1426`).
2. Populate it in `loadSettings` (`app.js:8624-8761`).
3. Include it in the `#set-save` payload (`app.js:8670-8700`) and the
   HF-token-clear payload if applicable.
4. Add the backend field in `routes/settings.py`; scoped identities write their
   own `access_keys.<key>.ui` block, not the shared file. Never echo secrets.

### Change login / bootstrap

1. Login is cookie session (`/api/auth/login|me|logout`), bootstrap is
   `/api/auth/bootstrap` (`routes/auth.py`); update `showLogin`/`doLogin`/
   `doBootstrap` (`app.js:5951-6090`) with the `#login-modal` markup.
2. Setup steps are `app.js:6091-6340` + `#setup-modal`; the account step reuses
   login. Verify `tests/test_auth_bootstrap.py`.

### Remove a tab

1. Delete the nav button, `#tab-*` section, every click-handler branch, its CSS,
   and any `_SWAP_TABS` entry (`app.js:357-365`); drop it from `hidden_tabs`.
## Persistence / config / secrets

- Source of truth is `config/settings.yaml` (via `settings_store.py`); the
  running app holds in-memory state, so external YAML edits need a restart.
- Browser-local: `farm-access-key`, `farm-session`, theme keys in
  `localStorage`; server persists theme/selection via `POST /api/settings`.
- Secrets (HF token, agent tokens) live only in the Fernet vault (`.env`,
  0600). API responses expose `agent_token_set` / `hf_token_set` flags — never
  values. Never put an access key in a URL.
- `index.html` is server-rendered (Jinja) only for `asset_v` and
  `assistant_enabled`; everything else is static markup.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/settings.py src/routes/auth.py \
  src/routes/views.py src/routes/ui_state.py src/app.py
.venv/bin/python -m pytest tests/test_auth_bootstrap.py tests/test_settings_roundtrip.py \
  tests/test_web_server.py
```

Manual: load `/`, sign in, visit every tab once, confirm dashboard polling stops
when leaving it, save Settings → reload → values persist, first-run wizard opens
only on a fresh install.

## Sync obligations

User-facing nav/auth/settings changes require the CLI (`src/farmctl.py` if
scriptable), `docs/*` (`development.md`, `api.md`, setup/access docs), and the
sibling `../llama-rpc-farm-site` repo. See `AGENTS.md` "CLI, docs, and
public-site sync". Restart with `./restart.sh --ui` after Python edits (no hot reload).

## Local-mode parity (required)

The Harness web UI and its `/api/assistant/*` behavior also ship, offline-first,
as the **local Harness** in the companion app:
`../llama-farm-chat-companion/local/` (a copy of this repo). Any change to the
Harness UI or its assistant endpoints MUST be mirrored there in the same
change, or local mode silently drifts:

- `ui/static/app.js`, `ui/static/style.css`
- `src/routes/assistant.py`, `src/assistant_agents.py`, `src/assistant_board.py`,
  `src/farm_addons/aggregator.py`, `src/harness_local.py`, `src/app.py`

Never add online/farm-only features to local mode; mirror only the shared
Harness behavior.
