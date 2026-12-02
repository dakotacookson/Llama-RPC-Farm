---
name: app-runtime
description: FastAPI process assembly, startup ordering, feature flags, and the embedded :8090 gateway. Load when editing src/app.py, runtime_paths.py, features.py, startup/shutdown hooks, router registration, or debugging "my change isn't live" / port takeover / stale gateway behaviour.
area: backend/runtime
files:
  - src/app.py
  - src/runtime_paths.py
  - src/features.py
  - src/update_state.py
  - src/build_info.py
  - src/version.py
  - config/runtime.env.example
---

# App runtime — process assembly and boot order

`src/app.py` is the single FastAPI app: it builds the ASGI app, installs the
access middleware, mounts static/templates, registers every `routes/*` router,
and starts the long-lived background services (embedded gateway, reaper, stats
history, captures, boot reconcile). It is also the `__main__` launcher with the
`:8199` singleton guard. There is **no hot reload**: only `index.html`
re-renders live (`templates.env.auto_reload = True`, `src/app.py:47`); any
`src/*.py` change needs a restart.

## Ownership map

| File | Owns |
|---|---|
| `src/app.py` | App construction, middleware, router list, startup/shutdown events, embedded `:8090` gateway lifecycle, static mounts, `__main__` singleton bind + `uvicorn.run`. |
| `src/runtime_paths.py` | `load_runtime_env`, `asset_dir` (read-only bundle), `data_dir` (writable state; `LLAMA_FARM_DATA_DIR` override), `ensure_runtime_layout` default configs. |
| `src/features.py` | Farm-wide feature flags: `settings.yaml:features:` with `FARM_ASSISTANT_ENABLED` env override; code default on. |
| `src/update_state.py` | `_LLAMA_UPDATES_LOCK` — one shared lock for update/install jobs. |
| `src/build_info.py` | Generated release/commit stamp (git-ignored). |
| `src/version.py` | Generated `__version__` (stamped). |
| `config/runtime.env.example` | Template for the per-install runtime env (copy to `config/runtime.env`). |

Single sources of truth: **`runtime_paths.data_dir()`** decides where all
writable state lives (source checkout root, or platform app-data dir in frozen
builds); **`app.py`'s router list** is the only place routers are included;
**`features.assistant_enabled()`** is the only feature-gate function.

## Invariants & traps

- **`load_runtime_env()` must run before access/gateway constants import.**
  `src/app.py:18-19` calls it at the very top, before `access`, `swap_gateway`,
  or routes read `FARM_TRUSTED_PROXIES` / `FARM_GATEWAY_*`. Do not move it below
  imports; a compiled install would lose the env silently.
- **Embedded gateway takes over a stale standalone listener.** Startup calls
  `start_swap_gateway()` (`src/app.py:275`). If `:8090` answers, it only kills a
  process whose cmdline contains `swap_gateway.py` / `llama-rpc-farm-gateway`
  (`_stop_stale_gateway`, `src/app.py:236-272`); an unrelated owner is left
  alone and the embedded gateway stays off. `FARM_GATEWAY_DISABLE=1` opts out
  (`src/app.py:289`). Tests skip the bind when `PYTEST_CURRENT_TEST` is set
  (`src/app.py:293`).
- **No hot reload.** `uvicorn.run(..., reload=False)` at `src/app.py:708`.
  Use `./restart.sh --ui` after Python edits; full `./restart.sh` if the
  swap/RPC plan changed.
- **Singleton guard owns the port.** `__main__` probes `:8199` with
  `SO_REUSEADDR` for ~10 s and exits `2` if still bound (`src/app.py:659-706`).
  Only the port owner survives, so a detached orphan can never re-push a stale
  swap config behind the live app.
- **Router registration is manual.** Add a new router to the import block and
  the `for _router in (...)` tuple (`src/app.py:52-99`); importing the module
  without adding it to that tuple exposes nothing.
- **Startup hooks are ordered and best-effort.** `seed_local_master`
  (`src/app.py:339`) calls `ensure_runtime_layout`, settings privacy, machine
  secret migration, agent-token migration/rotation, gateway, RPC TLS refresh,
  group-engine migration, then backgrounded swap reconcile. Failures are
  swallowed on purpose; do not make any of them fatal to boot.
- **Default-deny is layered on top, not inside routers.** `IpGateMiddleware`
  (`src/app.py:554`) resolves identity then 401/close(1008); see the
  `access-auth` skill. Root routes (e.g. `/img-proxy`, `/mcp`) are gated too.
- **Static/API cache headers are deliberate.** Static files no-cache
  (`src/app.py:496-504`) and `/api/*` `no-store` (`src/app.py:594-606`); an
  `asset_v` buster combines mtimes + boot time (`_asset_version`,
  `src/app.py:612`). Do not weaken these — stale `app.js` broke login before.
- **`features` reads settings fresh each call** (`src/features.py:14`), so a
  flag edit is visible without restart, but the env override wins
  (`src/features.py:29`).

## Recipes

### Add a new HTTP router/feature module

1. Create `src/routes/<name>.py` with `router = APIRouter()`.
2. Add `from routes.<name> import router as <name>_router` and append it to the
   tuple in `src/app.py:87-99`.
3. If it must run under the default-deny gate, add nothing — `/api/*` is
   already protected. If it must be public pre-login, change
   `access.path_needs_auth` (see `access-auth`), not the middleware.
4. `py_compile` the router and `src/app.py`; restart with `./restart.sh --ui`.

### Add a background startup service

1. Define a `start()` in its own module (pattern: `stats_history.start`).
2. Call it inside the `seed_local_master` startup hook inside `try/except`
   that prints and continues (`src/app.py:474-493`).
3. Guard against double-start (module flag) and use a daemon thread; shutdown
   cleanup only if it owns a server handle (see `stop_swap_gateway`).

### Add a feature flag

1. Add the key under `features:` in `config/settings.yaml` and a getter in
   `src/features.py` following `_settings_flag(name, default)`.
2. Optionally allow an env override like `FARM_ASSISTANT_ENABLED`.
3. Gate both backend routes and the nav/tab in `ui/` — a hidden button with a
   live route is an incomplete feature.

### Change runtime.env keys

1. Edit `config/runtime.env.example` (tracked) and document the flag in
   `docs/configuration.md` / `docs/access.md` as appropriate.
2. Read it via `os.environ` at module import (after `load_runtime_env`). Never
   read `config/runtime.env` directly in a route — the loader already merged it
   with real env winning.

## Persistence / config / secrets

`data_dir()` is the writable root: `config/`, `config/models`, `config/usage`,
`generated/`, `.env` vault. `ensure_runtime_layout()` (`src/runtime_paths.py:82`)
creates those dirs and minimal default YAML only when missing. `config/runtime.env`
is git-ignored; `config/runtime.env.example` is tracked. `build_info.py` and
`version.py` are generated by `scripts/stamp_build_info.py` / `stamp_version.py`
— edit the scripts, not the generated files. Secrets never belong in env-file
examples; only flags. The gateway itself is embedded, not a separate service.

## Verify

```bash
.venv/bin/python -m py_compile src/app.py src/runtime_paths.py src/features.py
.venv/bin/python -m pytest tests/test_runtime_env.py tests/test_features.py tests/test_gateway_lifecycle.py
```
Manual: `./restart.sh --ui`, confirm `:8199` serves and `:8090` is owned by the
app (or a deliberate external gateway).

## Sync obligations

Startup/feature/endpoint behaviour is user-facing: update `docs/architecture.md`,
`docs/configuration.md`, `docs/api.md` where relevant, `farmctl` if a command is
affected, and the sibling `../llama-rpc-farm-site` per `AGENTS.md`.
