---
name: load-balance
description: Load-balanced virtual models — per-machine full replicas emitted as model__lb-{machine}, the :8090 replica chooser/rewrite, forced co-serve groups, and sequential replica prewarm. Load before editing load_balance.py, the replica branches of swap_manager/swap_gateway/routes/swap, or the LB editor UI.
area: cluster/load-balance
files:
  - src/load_balance.py
  - src/swap_manager.py
  - src/swap_gateway.py
  - src/routes/swap.py
  - ui/static/app.js
  - docs/model-loading.md
  - tests/test_load_balance.py
  - tests/test_load_fault_rules.py
  - tests/test_gateway_cold_serialize.py
---

# Load balancing — full replicas behind one public id

`load_balance: true` means **one complete model copy per machine**, not RPC
sharding and not variants. The gateway selects a replica per request; clients
only ever see the public model id.

## Ownership map

| File | Owns |
|---|---|
| `src/load_balance.py` | `groups_for_model` (device_order → per-machine replicas), `replica_key` (`model__lb-<machine>`), 3s catalog, `choose`/`release`, `collapse`/`public_id`, `rewrite_model_list`. |
| `src/swap_manager.py` | Replica emission in `launch_plan` (`servers=[machine]`, `launch_mode=local`, keep-warm), forced co-serve groups, `swap:true` forced off. |
| `src/swap_gateway.py` | Request-time replica choice, body/form rewrite to replica key, `/v1/models` collapse, transient 5xx retry. |
| `src/routes/swap.py` | `POST /api/swap/load/{id}` sequential replica prewarm; `/api/swap/loaded` collapse; evict-all-replicas. |
| `ui/static/app.js` | Editor fields `load_balance`/`lb_strategy`/`lb_keep_warm`/`lb_max_inflight`. |

**Single source of truth:** replica keys and grouping = `load_balance`;
physical swap entries = `swap_manager.launch_plan`.

## Invariants & traps

- **Replicas are NOT variants or shards.** Each machine gets a full copy; there
  is no tensor split. Reject any change that treats them as shards or merges
  them into one deployment (`docs/model-loading.md` §4).
- **Ids are `model__lb-<machine>`.** `groups_for_model` splits device tokens at
  the LAST dash and emits one replica per machine (`src/load_balance.py:32-58`).
  `collapse`/`public_id` hide them from loaded lists and activity.
- **Emission sets one local replica per machine.** `launch_plan` pops variants,
  sets `servers=[machine]`, `launch_mode="local"`, honors `lb_keep_warm` by
  `pinned=True, ttl=0`, then calls `_process_one` per replica and skips the
  primary (`src/swap_manager.py:1366-1392`).
- **Co-serve is forced.** A serve group containing a public LB model has
  `swap:true` forced off with a warning, and replicas are expanded into the
  group; if none was configured, a private persistent `lb-<public>` co-serve
  group is synthesized (`src/swap_manager.py:1476-1556`). Without this llama-swap
  swaps one copy out when the next loads.
- **Gateway routes one replica and always releases.** `choose` increments
  in-flight; `release` is called on every return path including streaming close
  (`_CloseBg`) (`src/swap_gateway.py:606-620,882-897`). Leaking the counter
  starves a replica.
- **Public id rewrite is total.** JSON and form request bodies are rewritten to
  the chosen replica key; `/v1/models` exposes the public id and folds replica
  statuses (`src/swap_gateway.py:606-620,720-749`).
- **Prewarm is sequential.** `POST /api/swap/load/{public}` warms every replica
  one after another and aborts on the first failure
  (`src/routes/swap.py:380-402`); never parallelize it (cold loads saturate the
  NAS link).
- **Transient cold-start 5xx is retried.** Only load-balanced requests retry
  (`src/swap_gateway.py:631-655`); cold-load serialization still admits one cold
  start at a time (`tests/test_gateway_cold_serialize.py`).
- **Evict the public id → evict all replicas.** `swap_evict` iterates
  `replica_keys` (`src/routes/swap.py:520-547`); `/api/swap/loaded` collapses to
  the public id.
- **Fault parsing is shared with the flow visualizer.** Load-failure notices come
  from `routes.flow._parse_load_fault`; keep mmproj/MTP/rpc_connect codes precise
  (`tests/test_load_fault_rules.py`).

## Recipes

### Change replica grouping

1. Edit `groups_for_model`; keep one full copy per machine and the
   `__lb-<machine>` key shape.
2. Update `tests/test_load_balance.py` (`test_groups_for_model_splits_by_machine`).

### Change replica emission

1. Edit the `load_balance` branch in `src/swap_manager.py:1366-1392`; preserve
   `launch_mode=local`, keep-warm behavior, and that the primary is skipped.
2. Verify forced co-serve still applies (`:1501-1556`).

### Add an LB editor field

1. Add the input in `ui/templates/index.html` model editor and read it in
   `ui/static/app.js:5118-5121`; wire the load path too.
2. Read it in `src/swap_manager.py`/`src/load_balance.py`; default sensibly.

### Change routing strategy

1. Edit `choose` in `src/load_balance.py`; keep `max_inflight` from
   `lb_max_inflight` (editor keeps it equal to llama.cpp `--parallel`).
2. Keep `release` symmetric.

## Persistence / config / secrets

- LB settings live on the model config (`load_balance`, `lb_strategy`,
  `lb_keep_warm`, `lb_max_inflight`); replicas are generated at push time, not
  stored as separate configs.
- Router/inflight state is in-process memory only (resets on restart).
- No secrets involved.

## Verify

```bash
.venv/bin/python -m py_compile src/load_balance.py src/swap_manager.py src/swap_gateway.py src/routes/swap.py
.venv/bin/python -m pytest tests/test_load_balance.py tests/test_load_fault_rules.py tests/test_gateway_cold_serialize.py
.venv/bin/python -m pytest tests/test_swap_manager.py tests/test_gateway_anthropic.py
node --check ui/static/app.js   # if the editor changed
```

## Sync obligations

User-facing: update `docs/model-loading.md` §4, `docs/topologies.md`,
`docs/api.md` (LB section), and the sibling `../llama-rpc-farm-site` per
AGENTS.md.
