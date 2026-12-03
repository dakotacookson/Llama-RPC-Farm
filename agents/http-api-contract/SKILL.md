---
name: http-api-contract
description: The FastAPI control-plane contract — router assembly, shared auth/identity/headers/filter helpers in web_shared.py, the default-deny gate, and the docs/farmctl/test wire contracts. Load before adding, renaming, or reshaping any /api route, response field, or farmctl call.
area: api/control-plane
files:
  - src/web_shared.py
  - src/app.py
  - src/farmctl.py
  - docs/api.md
  - docs/cli.md
  - tests/test_web_server.py
  - tests/test_import_surface.py
  - tests/test_farmctl.py
---

# HTTP API contract — control plane

Everything the UI, `farmctl`, and local scripts call goes through one FastAPI
app (`src/app.py`, :8199). Route modules own behavior; `web_shared.py` owns
cross-router HTTP policy. `farmctl` is **API-only** — it never reads config or
peers, so every route it calls is a hard wire contract.

## Ownership map

| File | Owns |
|---|---|
| `src/app.py` | App assembly, `include_router` list, `IpGateMiddleware`, embedded gateway lifecycle, index page, cache headers, `__main__` singleton guard. |
| `src/web_shared.py` | `_access_filter_models`, `LOGIN_COOKIE`, `_gateway_url`, `_gateway_headers`, `_raw_is_private`, `_mask_token`. |
| `src/routes/*.py` | Feature routers (machines, models, swap, launch, chat, inference, settings, install, endpoints, …). Imported and mounted once in app.py. |
| `src/farmctl.py` | CLI client: `Client.request/get/post/stream`, `cmd_*` handlers, snapshot redaction. |
| `docs/api.md` / `docs/cli.md` | Route reference / CLI reference — both must match code. |
| `src/access.py` | Identity seam (`gate_open`, `view_allow`, `request_key`, `path_needs_auth`) consumed by the gate and helpers. |

**Single sources of truth:** auth/identity = `src/access.py`; per-router model
filtering = `web_shared._access_filter_models` (never re-implement); gateway URL
= `web_shared._gateway_url`; CLI contracts = `src/farmctl.py` path strings.

## Invariants & traps

- **`/docs`, `/redoc`, `/openapi.json` are disabled.** FastAPI is built with
  `docs_url=None, redoc_url=None, openapi_url=None` (`src/app.py:49-50`). Do not
  re-enable them; the control plane is default-deny.
- **Default-deny is middleware, not decorators.** `IpGateMiddleware` runs
  before every http/ws scope, gathers `authorization`/`x-api-key`/
  `x-farm-session`/`cookie`, and 401s (close 1008 for WS) any `/api` or `/ws`
  path that needs auth unless `restrict_if_foreign(scope)` authenticated it or
  `access.first_run()` is true (`src/app.py:554-590`).
- **Request-local gate hygiene.** The middleware always resets
  `view_allow`/`mcp_allow`/`restricted`/request-auth in `finally`
  (`src/app.py:580-588`). A route must not assume gate state survives.
- **Auth forwarding goes through the gateway.** `_gateway_headers` copies the
  caller's session cookie and Bearer key so usage/grants attribute to them
  (`src/web_shared.py:50-70`). Never expose the raw key to JS.
- **Filtering helper is exact-token.** `_access_filter_models` returns
  everything under `gate_open()`, nothing without grants, else granted base ids
  plus granted variants (`src/web_shared.py:12-38`). Variant grant tokens are
  `mid--label`; base grant does not widen to variants.
- **Private models need the raw-YAML probe.** `_raw_is_private` reads
  `config/models/<id>.yaml` because `get_model` returns None under the gate
  (`src/web_shared.py:73-84`). Match by base id (`mid.split("--")[0]`).
- **Router list is explicit.** New routers must be imported and added to the
  `for _router in (...)` tuple (`src/app.py:87-99`); importing alone mounts
  nothing.
- **Response shapes are asserted.** Tests pin `GET /` 200 + HTML
  (`tests/test_web_server.py:142`), app object/port (`:121`, `:130`), import
  surface (`tests/test_import_surface.py:72`), and exact farmctl paths/bodies
  (`tests/test_farmctl.py`). Changing a payload means updating the test.
- **`farmctl` bare `launch` is invalid** (exit 2) by design; `start` starts the
  daemon, `launch --model` warms one model (`tests/test_farmctl.py:208`).
- **Snapshot redaction is load-bearing.** Password/token fields are stripped
  and file mode is 0600 (`tests/test_farmctl.py:130-150`); keep `secret_fields`
  policy.

## Recipes

### Add a route

1. Put the handler in the owning `src/routes/<feature>.py`; import shared
   policy from `web_shared`, never copy it.
2. If it is a new router, add import + tuple entry in `src/app.py:52-99`.
3. Document it in `docs/api.md` (and `docs/cli.md` if scriptable).
4. Add a `src/farmctl.py` command only when scriptable; wire contract test in
   `tests/test_farmctl.py`.
5. Run the area verify block.

### Change a response shape

1. Update the route and every consumer (`ui/static/app.js`, `src/farmctl.py`).
2. Update `docs/api.md` and any exact-string test.
3. Add/adjust a farmctl contract test if the CLI reads it.

### Add a shared helper

1. Add it to `src/web_shared.py` only if used by 2+ routers (`app.py` or
   `routes/*`); keep it dependency-light and route-free.
2. Import it by name in each router; do not duplicate filtering/auth logic.

## Persistence / config / secrets

- Route config lives in `config/*.yaml` via `config_loader`; the running app
  holds in-memory state, so external edits need a restart.
- Secrets (HF token, per-machine agent tokens) live only in the Fernet vault;
  API responses expose `agent_token_set`/`hf_token_set` flags, never values.
- `farmctl` reads no config; all identity goes through API keys
  (`FARMCTL_KEY`/`FARM_API_KEY`/`FARM_ACCESS_KEY`).

## Verify

```bash
.venv/bin/python -m py_compile src/app.py src/web_shared.py src/routes/<touched>.py src/farmctl.py
.venv/bin/python -m pytest tests/test_web_server.py tests/test_import_surface.py tests/test_farmctl.py
.venv/bin/python -m pytest tests/test_access_gate.py tests/test_proxy_trust.py
node --check ui/static/app.js   # if a UI consumer changed
```

## Sync obligations

User-facing route/CLI changes require `docs/api.md`, `docs/cli.md` when
scriptable, root `README.md`, and the sibling `../llama-rpc-farm-site` repo.
See `AGENTS.md` ("CLI, docs, and public-site sync").
