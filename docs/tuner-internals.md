# Auto-tuner internals

This is the implementation-level guide to the model auto-tuner in
`src/tuner.py`. For the short workflow see [tuner.md](tuner.md).

The tuner is **math-first, then live-verified**. It never silently changes
the user's `ctx-size`; it optimizes placement, KV cache, MTP/draft settings,
ubatch/batch, MoE placement/cache, and CPU threads around it.

## Inputs and one-button flow

The model form must already have:

- `base_path` (the GGUF / model path)
- at least one `servers` entry
- the `device_order` hardware chips selected

Tune runs as one operation:

```
safe defaults -> seed reference -> priors -> baseline -> LIGHT -> THOROUGH -> save winner
```

`start_tune()` allows one job per model id and runs it in a background
thread. A dedicated bench server is started on port **18399** and
health-checked for up to **900 s** per trial.

## Phase 1: safe defaults and math estimate (zero loads)

`safe_defaults()` fills only missing values. It preserves a previously
tuned winner and never changes `ctx-size`.

`estimate()` reads GGUF metadata and hardware facts:

- model weight bytes (including shards)
- `mmproj` bytes for multimodal models
- KV bytes/token for the selected cache type
- SSM state for hybrid/SSM architectures
- MTP draft overhead (about 6% extra weights heuristic)
- usable VRAM = selected GPU capacity × **0.90** headroom
- RAM-only placement uses **0.80** of total RAM

It walks `CTX_LADDER` (`262144 … 4096`) to find the largest context that
fits. It also computes integer split weights per device and a safe
`ubatch-size`.

Decode-speed prediction is bandwidth-bound: `BANDWIDTH_GBS` predicts per-GPU
speed and identifies the slowest pipeline hop. `SLOW_GPU_DERATE` gives
GTX 10-series / lower RTX tiers a lower split weight (for example GTX 1080
= **0.6**, RTX 2060/3050 = **0.8**).

For remote models, `probe_link_mbps()` measures master → peer throughput
through the peer agent's `/speedtest`; the 7-day cache lives in
`config/net_speed_cache.json`. A failed probe is treated as zero and never
blocks tuning.

API: `/api/safe-defaults`, `/api/models/{id}/tune/estimate`,
`/api/tune/estimate`.

## Phase 2: the live search

### Benchmarking TPS and prefill PP

Every rung runs with `cache_prompt: false` so prompt-cache reuse cannot
inflate prefill numbers. `_bench_tps()` measures:

- decode speed: server-reported `predicted_per_second`, with a long
  deterministic generation and a <16-token validity guard
- short/medium prefill: ~512-token prompt, 1 generated token
- long prefill: ~3–4k-token prompt, 1 generated token
- run-to-run noise from two consecutive measurements

The ranking score is a **balanced geometric objective**:

```text
pp_score = sqrt(pp_tps * pp_tps_long)   # when both probes exist
score    = sqrt(tps * pp_score)         # otherwise falls back to tps
```

`eff` is still recorded for reporting, but `score` is what ranks rungs.
A configuration cannot win by collapsing either decode or prefill.

### Job lifecycle

`start_tune(model_id, target_tps=None, ...)`:

1. Creates the job record (`state`, `log`, `target_tps`, `port`).
2. Applies safe defaults and saves the model config.
3. Detects modality. Audio/ASR is non-generative: safe defaults are kept
   and decode tuning is skipped. Embeddings use the embedding benchmark
   instead of chat tok/s.
4. Runs a drift check against the frozen `.seed` config.
5. Runs static validation. Any error stops before a load.
6. Copies model files to local SSD cache when possible.
7. Measures trials and saves the winner.

The default target is topology-based:

- **25 tok/s** for a single-box/local run
- **20 tok/s** for a multi-box/RPC run

Every trial records `tps`, effective request throughput (`eff`, prompt +
generation when available), and measurement noise. A winner must beat the
incumbent by a noise margin clamped to **1.5%–8%**. A lower-precision KV
candidate must clear **twice** that margin.

### Ranking and safety

- `best`: highest balanced TPS×PP score.
- `best_safe`: highest balanced score with at least **0.75 GB** free VRAM.
- A frozen seed is trusted production truth and is exempt from the
  headroom gate.
- If no safe candidate exists, the fastest unsafe config is saved and the
  result is marked `safe: false`.
- A candidate within 5% of the incumbent but with **more context** wins the
  tie-break.

The winner is merged into `config/models/<id>.yaml`:

- `flags`
- `tensor_split_mode`, `tensor_split`
- `device_order`, `device_order_policy`
- `fit_margin`
- `expose`

Then swap scripts are pushed so the next load uses the winner. Already
loaded instances keep serving until evicted.

## Search stages

### Stage 0: seed reference

If a `.seed` snapshot exists, it is measured first. The live config must
beat it; a drifted baseline cannot re-cement itself.

### Priors

Successful rungs are stored in `generated/tune-priors.json` keyed by model
architecture + GPU set. Priors order candidates best-first on the next run.
Every measured rung updates the prior maximum for that stage.

### Stage 1: baseline

The model as saved is measured at the locked user `ctx-size` and current
KV pair. This is both the number to beat and the fallback that can never
be lost.

### LIGHT pass

- MTP `n-max=2` if the file carries MTP tensors.
- `plain` placement (llama.cpp defaults / explicit order, no fit).
- One ubatch neighbor of the current value (from `UB_LADDER`).

If a SAFE rung reaches the decode target **and** its short-prompt PP is
within 95% of the baseline PP, the winner is saved and the run ends.
Otherwise the search continues into THOROUGH.

### THOROUGH pass

Runs only if LIGHT falls short.

1. **Stage 2 — MTP numerics:** live `n-max` ± 1 clamped to 1–4, a
   no-draft-ngl variant, and the MTP + ngram combo.
2. **Stage 2c — draft device:** pins `--spec-draft-device` to the fastest
   master GPU when MTP is active and the build supports it.
3. **Stage 2b — KV pairs:** uniform and mixed k/v cache types
   (`q8_0/q8_0`, `f16/f16`, `q4_0/q4_0`, q8/f16 mixes, bf16, and native
   FP8 when supported). Candidates that cannot fit are math-skipped.
4. **Stage 3 — split:** fit, math integer split, master-heavy, and
   host-first placements.
5. **Stage 3b — fit margin:** dynamic margin neighbors, only in fit mode.
6. **Stage 3c — device-set hill climb:** solo master GPUs, master-only,
   master + peer subsets, then the full set. A non-improving shrink stops
   the climb (backoff).
7. **Stage 3d — context balance walk:** up to two steps up/down from the
   locked `ctx-size`. Bigger context must cost no more than **3%** speed;
   smaller context must strictly improve speed or it is reverted.
8. **Stage 4 — ubatch:** dynamic neighbors of the current winning ubatch.
9. **Stage 4b — batch:** dynamic neighbors, constrained to `batch >=
   ubatch`.
10. **Stage 4c — prefill grid:** deduped `(ubatch, batch)` combinations
    such as `(256,4096)`, `(512,4096)`, `(1024,4096)`, `(512,8192)`,
    `(1024,8192)`, and `(2048,8192)` to catch interactions the
    one-dimensional walks miss. Skipped for embedding models.
11. **Stage 5b — MoE expert placement:** for MoE models, tries
    `--n-cpu-moe` layer fractions and `--cpu-moe`.
12. **Stage 5c — MoE expert cache:** when experts are CPU-resident, tries
    `--moe-cache-mib` (`2048/4096/8192/12288`) and
    `--moe-cache-cpu-share` (`0.0/0.5/1.0`).
13. **Stage 5d — threads:** CPU-bound models only (experts on CPU or
    `n-gpu-layers=0`), tries full cores, 75%, and 50%.
14. **Stage 5 — SWA:** full-size sliding-window cache rung when the
    architecture declares SWA.

Every stage composes from the **current SAFE winner**, not the original
config, so earlier wins persist. Identical configurations dedupe by
`trial_signature()` and never burn a second load.

## Cancellation, drift, platforms

- `cancel_tune()` kills the bench server on POSIX. On Windows the bench
  process is allowed to die by timeout instead.
- Tuning is refused from a Windows master because it needs POSIX scripts.
- `drift_check()` compares seed vs live placement and flags high-severity
  drift for order, numbering, and mode.
- `snapshot_seed()` freezes a known-good config as the seed.

## Outputs

- `generated/tune-history.csv` — every trial (tps, pp_tps, long PP,
  balanced score, placement, temps, hardware fingerprint, safety).
  Older headers are moved to `tune-history.csv.legacy` on first append.
- `generated/tune-priors.json` — per-architecture/hardware priors.
- `config/models/<id>.yaml` — winning flags/placement.
- `config/models/<id>.seed` — optional frozen baseline.
- `GET /api/models/{id}/tune/status` — live state, log, trials, winner.
- `GET /api/models/{id}/tune/drift` — seed-vs-live comparison.

## Limits

The tuner optimizes measured throughput and safety. It does not decide
whether a model is appropriate, does not change the user's context size
silently, and cannot guarantee a target on hardware slower than the
physics allows. A result under target is still saved with a clear
`best <target>` detail.
