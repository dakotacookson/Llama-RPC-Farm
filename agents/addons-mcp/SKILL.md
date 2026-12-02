---
name: addons-mcp
description: Farm Addons MCP hosting — the lifecycle manager, per-upstream session actor, one aggregated /mcp endpoint, registry/runtime/dependency provisioning, and the /api/addons/mcp control surface. Load when touching upstream sessions, tool namespacing/grants, MCP install/registry/updates, or Docker-backed dependencies.
area: farm-addons
files:
  - src/farm_addons/manager.py
  - src/farm_addons/upstream.py
  - src/farm_addons/aggregator.py
  - src/farm_addons/asgi.py
  - src/farm_addons/registry.py
  - src/farm_addons/runtimes.py
  - src/farm_addons/deps.py
  - src/farm_addons/recipes.py
  - src/farm_addons/popularity.py
  - src/farm_addons/updates.py
  - src/routes/addons_mcp.py
  - docs/mcp-addons.md
---

# Addons MCP — one endpoint, many upstream servers

## What it is

Mental model: every upstream MCP server is owned by ONE long-lived asyncio
task on a dedicated loop; web requests only submit commands and await
results. `aggregator.build_server()` wraps the allowed connections into a
single MCP `Server` mounted at `/mcp` by `asgi.py`. Tools are namespaced
`<namespace>__<tool>`. Per-key grants are enforced in the aggregator via
`scoping`. Registry installs resolve a runtime (`npx/uvx/pipx/docker/dnx/
mcpb`), optionally provision Docker dependencies, and store secret env
encrypted.

## Ownership map

| File | Owns |
|---|---|
| `src/farm_addons/manager.py` | `Manager`: dedicated loop/thread, connect/disconnect/restart, `call_tool`/resources/prompts, health loop, startup/shutdown |
| `src/farm_addons/upstream.py` | `UpstreamConnection` actor, `sanitized_env`, transport build, serialized command queue |
| `src/farm_addons/aggregator.py` | MCP `Server` (meta-tools, `<ns>__<tool>`, resources, prompts), grant/destructive checks, structured errors |
| `src/farm_addons/asgi.py` | Streamable-HTTP session manager + Host/Origin DNS-rebinding settings |
| `src/farm_addons/runtimes.py` | runtime detect + registry package → launch spec (`resolve_launch`, `package_options`), optional sandbox |
| `src/farm_addons/deps.py` | Docker dependency provisioning + env wiring |
| `src/farm_addons/recipes.py` | known dependency recipes (searxng/qdrant/ollama/…) |
| `src/farm_addons/registry.py` | official MCP registry client + disk catalog |
| `src/farm_addons/updates.py` | notify-only version checks (1h cache) |
| `src/farm_addons/popularity.py` | npm/PyPI download signal |
| `src/routes/addons_mcp.py` | `/api/addons/mcp/*` CRUD, setup, registry stream/search, updates |

Single sources of truth: `config.servers()` for persisted servers;
`manager` for live connections; `runtimes.resolve_launch()` for a launch
spec; `aggregator.build_server()` for the exposed tool set.

## Invariants & traps

- **One dedicated loop owns all sessions.** `Manager._ensure_loop()` starts a
  daemon thread running `loop.run_forever`; `_submit`/`_await` marshal work
  onto it (`manager.py:31-50`). Never open an upstream `ClientSession` in a
  web request task.
- **anyio context must stay in one task.** Each upstream runs inside
  `UpstreamConnection._run()` with one `AsyncExitStack`; all ops go through
  `_queue` (`upstream.py:121-198`). Entering/using/exiting a transport across
  tasks corrupts the stdio/HTTP session.
- **Environment is sanitized.** `sanitized_env()` forwards only a safe base
  allowlist + `mcp.env_allowlist` + declared server env
  (`upstream.py:22-58`). Farm secrets (`FARM_SECRET_KEY`, `HF_TOKEN_ENC`,
  tokens) must never reach upstream code. Declared values win.
- **Tool names are `<namespace>__<tool>`.** `list_tools`/`call_tool` split on
  `__`; an unknown namespace/tool returns a structured `isError` result, not
  fake success (`aggregator.py:160-198`, `_error` at `aggregator.py:51`).
- **Grant checks happen per request.** `allowed_server_ids()` gates
  connections; `tool_allowed` gates tools; destructive tools require
  `scoping.destructive_allowed()` (`aggregator.py:163-183`).
  `tool_is_destructive` uses the upstream `destructiveHint` plus admin
  `mcp.destructive_tools` glob patterns (`aggregator.py:68-80`).
- **The endpoint is stateless with DNS-rebinding protection.** `asgi.py`
  builds allowed hosts from loopback + LAN IPs + `endpoint.allowed_hosts`
  (`asgi.py:57-79`) and runs the session manager for the app lifetime
  (`asgi.py:101-126`). A `421` means the Host header is not allowlisted.
- **Resources use synthetic URIs.** `farm-resource://<namespace>/<b64url>`
  (`aggregator.py:16-29`); prompt names are `<namespace>__<prompt>`.
- **Dependencies are user-editable Docker services.** `deps.setup_server`
  provisions each `auto_start` dependency, resolves the host port, waits on
  the health check, and writes wired env encrypted via
  `config.encrypt_secret` (`deps.py:149-242`). Never hardcode a probe; use
  the declared `dependencies`/`recipes.matching`.
- **Registry install policy.** `mcp.allowed_publishers` (prefix) and
  `mcp.require_confirm` (HTTP 428) are enforced in
  `_check_install_allowed` (`routes/addons_mcp.py:103-119`).
- **Catalog pagination is cursor-based and disk-cached.** `registry.search`
  caps at 100/page; `browse_all` walks until the cursor stops advancing
  (`registry.py:113-173`). The stream endpoint emits NDJSON progress
  (`routes/addons_mcp.py:373-453`).
- Updates are notify-only, cached 1h (`updates.py:10-38`); apply is admin-only (`routes/addons_mcp.py:542-570`).

## Recipes

### Add a new MCP control endpoint
1. Add the route to `routes/addons_mcp.py`; wrap admin mutations in
   `_require_admin()`.
2. Persist through `config.save_server` / `config.delete_server`; return
   `config.public_server(...)` so `env_enc` never leaks.
3. If it changes connections, go through `manager` (async), never a raw
   session.

### Add/adjust a runtime or registry package mapping
1. Edit `_pick`/`package_options`/`resolve_launch` in `runtimes.py`.
2. Keep the Windows `.cmd/.bat` COMSPEC shim (`runtimes.py:271-275`); test
   in `tests/test_farm_addons.py`.

### Add a dependency recipe
1. Append to `recipes.RECIPES` with `match_env`, `match_names`, and a `dep`
   spec (`recipes.py:24-85`).
2. Wiring goes in `wires`; values are encrypted on setup and covered in
   `tests/test_addons_hardening.py`.

## Persistence / config / secrets

- Servers live in `config/farm_addons/addons.yaml` under `mcp.servers` (git-ignored, 0600) via `config.py`.
- Secret env is stored as `env_enc` Fernet `enc:` strings; API views expose
  only `env_keys`/`env_set`.
- Docker dependencies write `dep_state` (container, host_port, url) back onto the server; env wiring is encrypted.
- Disk catalog `registry_catalog.json.gz`; MCP logs under
  `<data>/generated/farm_addons/mcp/<id>.log`.

## Verify

```bash
.venv/bin/python -m py_compile src/farm_addons/manager.py \
  src/farm_addons/upstream.py src/farm_addons/aggregator.py \
  src/farm_addons/asgi.py src/farm_addons/runtimes.py \
  src/farm_addons/deps.py src/routes/addons_mcp.py
.venv/bin/python -m pytest tests/test_farm_addons.py \
  tests/test_addons_hardening.py
```

## Sync obligations

Update `docs/mcp-addons.md` and `docs/api.md` for endpoint/behavior changes;
update `farmctl` if a new operation is scriptable; update the sibling
`../llama-rpc-farm-site`. See `AGENTS.md`.
