---
name: onboarding-quickstart
description: Starter recipes, the one-command quickstart, first-run setup wizard state, pairing command, local onboarding metrics, and the demo container boot. Load when editing onboarding.py, quickstart.py, setup_state.py, routes/onboarding.py, routes/setup.py, scripts/quickstart.*, docker/demo-entrypoint.sh, or debugging a fresh-install walkthrough.
area: backend/onboarding
files:
  - src/onboarding.py
  - src/quickstart.py
  - src/setup_state.py
  - src/routes/onboarding.py
  - src/routes/setup.py
  - scripts/quickstart.sh
  - scripts/quickstart.ps1
  - docker/demo-entrypoint.sh
  - docs/quickstart.md
  - docs/setup.md
---

# Onboarding & quickstart — first model in minutes

`onboarding.py` owns starter recipes, the heavy recipe-apply flow (download →
save model config → launch llama-swap → warm via `:8090`), the pairing command,
safety checks, client snippets, and local-only metrics. `quickstart.py` is the
headless orchestrator. `setup_state.py` + `routes/setup.py` own the first-run
storage step and completion marker; the account step is `/api/auth/bootstrap`.

## Ownership map

| File | Owns |
|---|---|
| `src/onboarding.py` | `RECIPES`, `apply_recipe`/`_apply_worker`, `create_access_key`, `pairing_commands`, client configs, `safety_report`, local metrics (`mark`, `metrics_summary`). |
| `src/quickstart.py` | Headless flow: wait UI → install engines → apply recipe → create key → real completion. |
| `src/setup_state.py` | `FORCE_SETUP_WIZARD` test switch + env override; never changes stored state. |
| `src/routes/onboarding.py` | Recipes, recipe jobs, access-key, pairing-command, clients, test, local-store, safety, mark/metrics, status. |
| `src/routes/setup.py` | `/api/setup/{status,storage,complete}` — storage choice and wizard marker. |
| `scripts/quickstart.sh` / `.ps1` | Clone/reuse checkout, install, start UI, exec `quickstart.py`. |
| `docker/demo-entrypoint.sh` | Demo seed (CPU `gpu_vendor`), start app, run quickstart, keep UI up. |
| `docs/quickstart.md` / `docs/setup.md` | Human walkthroughs. |

Single sources of truth: **`onboarding.RECIPES`** for starters;
**`onboarding.apply_recipe`** for the install job; **`setup_state`** for the
force flag; **`setup_wizard_done`** in settings.yaml for wizard completion.

## Invariants & traps

- **Recipe application is heavy and NOT concurrency-safe.** `apply_recipe`
  starts a daemon thread and records a job (`src/onboarding.py:251-263`), but
  there is no global "one recipe at a time" lock. Do not run two recipes
  concurrently — the download/launch/warm phases fight over the same model,
  swap daemon, and gateway. This is why quickstart runs phases sequentially.
- **Recipe order is fixed: download → save config → `swap_manager.launch()` →
  warm via gateway.** `_apply_worker` (`src/onboarding.py:334-437`) waits for
  bundles, writes a `model_id` config with `store://` base path, launches, then
  retries the gateway completion/warmup (re-launching once to beat boot
  reconcile). Preserve the ordering.
- **The demo recipe is CPU-friendly on purpose.** `demo-0.6b`
  (`src/onboarding.py:34-51`) has `min_vram_gb: 0`, `min_ram_gb: 2`, and the
  worker sets `n-gpu-layers: 0` when no GPU is detected (`onboarding.py:355-359`).
- **The demo container must seed `gpu_vendor: cpu` before boot.** Otherwise the
  engine resolver may download a CUDA build on a GPU-less host
  (`docker/demo-entrypoint.sh:8-25`). Do not remove that seed.
- **The setup marker is only written False on a genuine fresh install.**
  `auth_bootstrap` sets `setup_wizard_done: false` only when there were no
  logins and no keys (`src/routes/auth.py:421-433`); `/api/setup/complete` sets
  it true (`src/routes/setup.py:91-96`). Never reset it for existing installs —
  that re-prompts them. Settings → Setup guide reopens it client-side.
- **`FORCE_SETUP_WIZARD` is a test-only switch.** It lives False in committed
  code (`src/setup_state.py:18`); the env `FARM_SETUP_WIZARD_FORCE=1` does the
  same (`:21-25`). It never changes users, the marker, or storage. Leave the
  constant False.
- **The pairing command embeds a ONE-machine token.** `pairing_commands`
  generates a fresh `token_urlsafe(32)`, not the fleet token
  (`src/onboarding.py:460-480`); treat it as a secret and run it on one host.
  Paste the token into that machine's Agent token field.
- **Onboarding metrics are local only.** `_metrics_path` is
  `config/onboarding_metrics.json` (git-ignored) and `mark` rewrites it
  atomically (`src/onboarding.py:957-990`). No external telemetry.
- **Quickstart creates a real access key.** `create_access_key("quickstart")`
  writes into `access_keys` with no model grants (`src/onboarding.py:439-455`);
  the printed key is the user's to keep private. Do not log it.
- **`--no-launch` skips key + completion test.** `quickstart.py` only creates a
  key and tests the endpoint when launching (`src/quickstart.py:166-171`).
- **`/api/setup/storage` writes both `storage_mode` and `model_sync.enabled`.**
  Keep them consistent (`src/routes/setup.py:76-88`); the model-sync reader
  prefers `storage_mode`.

## Recipes

### Add a starter recipe

1. Append a dict to `RECIPES` (`src/onboarding.py:32`) with `id`, `name`,
   `description`, `repo`, `file`, `model_id`, `kind`, `size_gb`,
   `min_vram_gb`, `min_ram_gb`, `tags`, `flags`.
2. `kind` drives warmup (`embeddings` → `/v1/embeddings`, else chat) and special
   flags (`src/onboarding.py:355-374`).
3. Update `docs/quickstart.md`; add a route test in
   `tests/test_onboarding_routes.py` if the surface changes.

### Change the first-run wizard

1. Account step stays `/api/auth/bootstrap`; storage/engines steps live in
   `src/routes/setup.py` + the UI.
2. Keep `setup_wizard_done` semantics; use `setup_state.force_enabled()` only
   for manual testing.
3. Update `docs/setup.md` and `tests/test_auth_bootstrap.py` /
   `tests/test_onboarding_routes.py`.

### Edit the demo container

1. Keep the CPU machine seed and the `FARM_DEMO_AUTO` / `FARM_DEMO_RECIPE` env
   contract (`docker/demo-entrypoint.sh:27-64`).
2. The entrypoint starts `src/app.py`, polls `/api/machines`, then runs
   `src/quickstart.py`; a failed quickstart must still leave the UI up.

### Change quickstart phases

1. Keep the order in `src/quickstart.py:156-202`: wait → install → recipe →
   key → completion → mark.
2. Never add a concurrent recipe phase; phases are sequential by design.
3. Update `scripts/quickstart.sh` / `.ps1` only if flags or the venv path
   contract changes.

## Persistence / config / secrets

Wizard marker and storage choice live in `config/settings.yaml`; stores in
`config/stores.yaml`; recipes are code. Onboarding metrics are local
`config/onboarding_metrics.json` (git-ignored). The pairing token and quickstart
access key are secrets — never commit or log them. `FORCE_SETUP_WIZARD` stays
False in commits.

## Verify

```bash
.venv/bin/python -m py_compile src/onboarding.py src/quickstart.py src/setup_state.py src/routes/onboarding.py src/routes/setup.py
bash -n scripts/quickstart.sh docker/demo-entrypoint.sh
.venv/bin/python -m pytest tests/test_onboarding.py tests/test_onboarding_routes.py tests/test_auth_bootstrap.py
```
## Sync obligations

Update `docs/quickstart.md`, `docs/setup.md`, `docs/api.md`, `farmctl` if a
quickstart action is scriptable, and the sibling public site per `AGENTS.md`.
