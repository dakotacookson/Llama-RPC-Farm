---
name: tuner
description: The model auto-tuner and placement recommender — math estimate/safe defaults, staged live search on a dedicated bench port, winner write-back, and one-at-a-time safety. Load before editing tuner.py, placement.py, the tune/recommend routes, or tuner docs.
area: core/tuning
files:
  - src/tuner.py
  - src/placement.py
  - src/routes/models.py
  - config/models/
  - docs/tuner.md
  - docs/tuner-internals.md
  - tests/test_tuner.py
  - tests/test_placement.py
---

# Tuner — math-first model auto-tune

Tuning is one button: safe defaults → staged live search → save winner into the
model's YAML. It optimizes placement/KV/MTP/ubatch/split **around** the user's
`ctx-size`; it never changes context.

## Ownership map

| File | Owns |
|---|---|
| `src/tuner.py` | `estimate`, `safe_defaults`, `_cpu_ram_budget`, `start_tune`/`_tune_worker`, `cancel_tune`, `job_status`, `_pick_port`, bench (`_bench_tps`), priors/seed/drift, write-back. |
| `src/placement.py` | `recommend` — pick a baseline placement from GGUF size + live/detected hardware. |
| `src/routes/models.py` | `/api/tune/estimate`, `/api/models/{id}/tune/{estimate,defaults,start,status,cancel,drift,seed}`, `/api/models/recommend`. |
| `config/models/*.yaml` | Tuning results land here (`flags` merge). |
| `docs/tuner.md` / `docs/tuner-internals.md` | Workflow / implementation guide. |

**Single source of truth:** the model config is the winner store; `tuner.py`
owns the search and merge. `placement.recommend` is the initial-placement
recommender, not the live tuner.

## Invariants & traps

- **ctx-size is never changed.** `safe_defaults` keeps an existing ctx and only
  defaults it when absent; live stages treat it as locked
  (`src/tuner.py:243-277`; docs state it repeatedly).
- **CPU/RAM-only is a first-class fallback.** `_cpu_ram_budget` returns usable
  RAM for a GPU-less placement so `estimate` still picks a context
  (`src/tuner.py:209-237`). Do not reintroduce a "no GPUs selected" early raise.
- **One heavy job at a time.** `_TUNE_SERIAL` is a non-blocking lock; a second
  tune is rejected with an explicit "concurrent tunes corrupt measurements"
  message (`src/tuner.py:386,1812-1820`).
- **Dedicated bench port, health-gated.** `_pick_port` avoids ports already
  listening or held by another tune; trials are health-checked up to 900s
  (`src/tuner.py:405,702-722`).
- **Stages compose from the current safe winner.** MTP → KV ladder → split →
  ctx/ubatch neighbors → flash/SWA fallbacks build on `best_safe`, so earlier
  wins are never reverted (module docstring `:10-15`; `_tune_worker`).
- **Winners are written back into the model YAML.** Unsafe winners are marked
  `safe: false`; a frozen seed is exempt from the headroom gate
  (`src/tuner.py:2038`; docs "Ranking and safety"). Do not bypass the merge.
- **Ranking is balanced TPS×PP**, not raw tok/s (`_balanced_score`,
  `src/tuner.py:73`; `tests/test_tuner.py:155`). A config cannot win by
  collapsing prefill.
- **`placement.recommend` never loads anything.** It reads GGUF size + live
  stats and returns a baseline; it is exposed via `POST /api/models/recommend`
  (`src/routes/models.py:657`).
- **Scratch configs are refused for live tune.** `__tune_tmp`/`__ab_single` ids
  are rejected with a "save the form first" hint (`src/routes/models.py:679-687`).
- **Routes are threadpool-wrapped.** Heavy calls run via
  `run_in_threadpool` so the event loop stays free (`src/routes/models.py`).

## Recipes

### Add a tuning stage

1. Add the stage inside `_tune_worker`'s staged search; compose from the current
   `best_safe` so earlier wins persist.
2. Record trials with `tps`/`eff`/score and safety; prefer `_history_log`.
3. Add a regression to `tests/test_tuner.py` (pure logic, fake runners).

### Change the estimate math

1. Edit `estimate`/`safe_defaults`/`_cpu_ram_budget` only; keep ctx locked and
   the 0.90 VRAM / 0.80 RAM headroom constants.
2. Update `tests/test_tuner.py` and `tests/test_arm64_support.py`
   (`test_tuner_estimate_cpu_only_uses_ram`).

### Add a tune route/action

1. Add the handler in `src/routes/models.py`, import `tuner` lazily, wrap in
   `run_in_threadpool`.
2. Mirror the `/api/models/{id}/tune/...` path shape; add a `farmctl tune` flag
   only if scriptable.

### Change placement recommendation

1. Edit `placement.recommend`; keep one-box-preferred then spread logic
   (`src/placement.py:272+`).
2. Update `tests/test_placement.py`.

## Persistence / config / secrets

- Winners merge into `config/models/<id>.yaml` `flags`; `ctx-size` preserved.
- Tune history/cache and `.seed` live in the generated cache dir; prior rates and
  drift data are local.
- No secrets: tuning talks to peers through the agent; no shell transport.

## Verify

```bash
.venv/bin/python -m py_compile src/tuner.py src/placement.py src/routes/models.py
.venv/bin/python -m pytest tests/test_tuner.py tests/test_placement.py
.venv/bin/python -m pytest tests/test_arm64_support.py
.venv/bin/python -m pytest tests/test_engine_registry.py   # /api/settings still loads
```

Live (opt-in, heavy): `FARM_LIVE_TUNE=1`, see `docs/testing.md`.

## Sync obligations

User-facing: update `docs/tuner.md`, `docs/tuner-internals.md`, `docs/api.md`,
`docs/cli.md` (`farmctl tune` flags), and the sibling `../llama-rpc-farm-site`
per AGENTS.md.
