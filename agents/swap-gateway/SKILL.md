---
name: swap-gateway
description: The client-facing :8090 gateway — embedded lifecycle/takeover, key/view gating, public-model rewrite, load-balance routing, usage tracking + quota 429s, and trusted-proxy header handling. Load before editing swap_gateway.py, access.py, usage_collector.py, load_balance.py, or the gateway startup in app.py.
area: gateway
files:
  - src/swap_gateway.py
  - src/load_balance.py
  - src/access.py
  - src/usage_collector.py
  - src/app.py
  - docs/access.md
  - docs/reverse-proxy.md
  - docs/public-api.md
  - tests/test_access_gate.py
  - tests/test_proxy_trust.py
  - tests/test_gateway_key_gate.py
  - tests/test_gateway_lifecycle.py
  - tests/test_gateway_cold_serialize.py
---

# Swap gateway — :8090 client edge

The gateway is a FastAPI proxy in front of llama-swap. It authenticates the
caller, filters models by key/view grants, enforces quotas, picks load-balanced
replicas, and records usage. It runs **embedded** inside the farm app.

## Ownership map

| File | Owns |
|---|---|
| `src/swap_gateway.py` | Key/identity (`request_key(_name/_record)`, `allow_for_ip`), trusted-proxy IP (`client_ip`), cold-start serialization (`_cold_send`/`_is_warm`), the `proxy` route, quota 429, load-balance rewrite/retry, `/v1/models` rewrite. |
| `src/access.py` | Control-plane identity seam, view/allow context vars, memory/qdrant grants, `path_needs_auth`, `restrict_scope_from_key`, `gate_open`. |
| `src/usage_collector.py` | Usage rows store, aggregation, per-key quota windows (`quota_state`, `check_quota`). |
| `src/load_balance.py` | Replica catalog, `choose`/`release`, `collapse`/`public_id`, `rewrite_model_list`. |
| `src/app.py` | Embedded lifecycle: `start_swap_gateway` / `stop_swap_gateway`, stale-listener takeover. |

**Single sources of truth:** client identity = `access.py`; grant matching =
`swap_gateway._mid_allowed` (web_shared imports it); quota windows =
`usage_collector`; replica keys = `load_balance.replica_key`.

## Invariants & traps

- **Embedded lifecycle with deliberate takeover.** App startup stops a stale
  standalone `swap_gateway.py` listener but leaves unrelated port owners alone;
  `FARM_GATEWAY_DISABLE=1` opts out (`src/app.py:236-328`). Tests:
  `tests/test_gateway_lifecycle.py`.
- **View vs key gating are different layers.** `allow_for_ip` returns the key's
  model allowlist or `None` (unrestricted/no keys/admin-unscoped/console)
  (`src/swap_gateway.py:303-341`). Model-scoped paths 401 when scoped and empty;
  `/v1/models` returns an empty list (`:536-566`).
- **Strict key gate once keys exist.** Unscoped known keys and the loopback
  console are unrestricted; unknown/missing keys are refused, not "open"
  (`tests/test_gateway_key_gate.py`).
- **Public model id rewrite.** Replica ids never leak: `POST` bodies (JSON and
  form) are rewritten to the chosen replica key, and `/v1/models` is rewritten
  to expose one public id per load-balanced model (`:606-620`, `:720-749`;
  `load_balance.rewrite_model_list`).
- **Quota = 429 + Retry-After, protocol-shaped.** `check_quota` runs before the
  hop on generate paths; `_quota_error` emits OpenAI shape or the Anthropic
  error envelope with `Retry-After` + rate-limit headers
  (`src/swap_gateway.py:405-424,601-603`). Model lists/status are not counted.
- **Cold starts serialize, warm runs don't.** `_cold_send` admits one cold model
  load at a time; a 5xx is not cached warm; a failed probe bypasses the lock
  (`:114-131`; `tests/test_gateway_cold_serialize.py`).
- **Ready models go direct (2026-12-29).** `_direct_target` sends a model that
  `/running` reports `ready` with `ttl` 0 straight to its `proxy`, bypassing
  llama-swap's cross-group load lock; connect failure falls back once. A cold
  load first marks its `_swap_victims` draining and `_drain`s their direct
  `_inflight` (released on close or GC: Starlette on ASGI >= 2.4 skips the
  background close on disconnect). No readable llama-swap config = direct off.
  `FARM_GATEWAY_DIRECT=0` disables. Tests: `tests/test_gateway_direct_ready.py`.
- **Stuck-stop watchdog.** `_check_stuck_stops` (gateway startup loop, every
  5 s) ends a model's `start-/stop-<model>.sh` processes (exact basename match)
  after `FARM_GATEWAY_STUCK_STOP_SECONDS` in "stopping" with no direct traffic.
- **Transient replica 5xx is retried.** Only load-balanced cold starts retry
  (match on "starting"/"shutting down"/"exited prematurely"/etc.), max 3
  (`:631-655`).
- **Forwarded headers only from trusted proxies.** `client_ip` honours
  `X-Forwarded-For`/`X-Real-IP` only when the actual peer is loopback or in
  `FARM_TRUSTED_PROXIES` (`:174-204`; `tests/test_proxy_trust.py`). Never trust
  the client's own forwarded header.
- **Usage identity resolved before forwarding.** `request_key_record` /
  `request_key_name` resolve header or session cookie to the key NAME; storage
  never sees raw tokens (`:594-600`).
- **Non-API paths are 404.** Only `v1/`, `models`, `health`, `upstream`,
  root/docs/ui pass (`:536-544`); the gateway is not a UI/logs surface.

## Recipes

### Add a gated model path

1. Add the path to `GENERATE_PATHS`/`MODEL_PATHS` in `src/swap_gateway.py:336-343`
   if it should be model-scoped / counted.
2. Verify `_mid_allowed` handles the model token; add an Anthropic-shape test if
   relevant.

### Change quota behavior

1. Edit `usage_collector.check_quota`/`quota_state`; keep missing/0 = unlimited.
2. Keep the 429 + `Retry-After` contract and both protocol envelopes.

### Change load-balance routing

1. Prefer `load_balance.choose/release`; always release on every return path
   (streaming close uses `_CloseBg`).
2. Keep the public-id rewrite for body and `/v1/models`.

### Add a trusted proxy

1. Add to `FARM_TRUSTED_PROXIES` or `_TRUSTED_ANCHORS` (loopback only there);
   update `docs/reverse-proxy.md`.

## Persistence / config / secrets

- Settings/keys: `config/settings.yaml` (`views`, `access_keys`); usage rows
  under the app data dir via `usage_collector`.
- Env: `GATEWAY_PORT`, `GATEWAY_UPSTREAM`, `FARM_TRUSTED_PROXIES`,
  `FARM_GATEWAY_REQUIRE_KEYS` (the legacy `FARM_REQUIRE_AUTH` gates the :8199
  plane). These are loaded from `config/runtime.env`.
- Keys are stored masked/encrypted; responses never echo raw tokens.

## Verify

```bash
.venv/bin/python -m py_compile src/swap_gateway.py src/load_balance.py src/access.py src/usage_collector.py src/app.py
.venv/bin/python -m pytest tests/test_access_gate.py tests/test_proxy_trust.py tests/test_gateway_key_gate.py tests/test_gateway_lifecycle.py tests/test_gateway_cold_serialize.py
.venv/bin/python -m pytest tests/test_gateway_anthropic.py tests/test_gateway_form_model.py tests/test_load_balance.py
```

## Sync obligations

User-facing: update `docs/access.md`, `docs/reverse-proxy.md`,
`docs/public-api.md`, `docs/api.md`, and the sibling `../llama-rpc-farm-site`
per AGENTS.md.
