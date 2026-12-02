---
name: stats-telemetry
description: Per-machine hardware stats, rolling history, per-key encrypted usage, request quotas, GPU vendor tokens, and llama-swap activity/captures. Load when editing stats_collector.py, stats_history.py, usage_collector.py, swap_captures.py, gpu_vendor.py, or the usage/activity/metrics routes and docs/api.md.
area: backend/telemetry
files:
  - src/stats_collector.py
  - src/stats_history.py
  - src/usage_collector.py
  - src/swap_captures.py
  - src/gpu_vendor.py
  - src/routes/auth.py
  - src/routes/swap.py
  - docs/api.md
  - tests/test_stats_history.py
  - tests/test_usage_quota.py
  - tests/test_swap_captures.py
  - tests/test_swap_metrics.py
---

# Stats & telemetry — hardware, usage, activity

Two telemetry families live here. **Hardware stats** (`stats_collector`,
`stats_history`, `gpu_vendor`) answer "what is each box doing now / over the
last hour" from local OS probes or the peer agent's `/metrics`. **Usage**
(`usage_collector`) records one encrypted row per gateway request, keyed by
identity name, for per-user graphs and quota windows. **Activity/captures**
(`swap_captures` + `routes/swap`) mirror llama-swap's request log so failed
requests stay inspectable after llama-swap drops their captures.

## Ownership map

| File | Owns |
|---|---|
| `src/stats_collector.py` | GPU/CPU/RAM collection for linux/windows/macos, local vs agent, `ram_gb`, cluster totals, light vs full stats. |
| `src/stats_history.py` | In-memory rolling sampler (default 5 s, keep 1 h), `history()` thinning, `set_interval`. |
| `src/usage_collector.py` | Per-key encrypted JSONL store, aggregation buckets, quota windows/cache, queue writer. |
| `src/swap_captures.py` | Failed-request capture store, secret-header redaction, body truncation. |
| `src/gpu_vendor.py` | Vendor normalization, device-token prefixes, compute-cap, rocm/intel/macOS GPU parsers. |
| `src/routes/auth.py` | `/api/usage`, `/api/usage/quota`, `/api/usage/by-model`, `/api/usage/tracked`. |
| `src/routes/swap.py` | `/api/swap/activity`, `/api/swap/capture/{id}`, loaded/evict/pin. |
| `docs/api.md` | Endpoint reference (stats/usage/activity). |

Single sources of truth: **`stats_collector.machine_stats`** for one machine;
**`stats_collector.ram_gb`** for RAM rounding; **`gpu_vendor`** for device
tokens; **`usage_collector.quota_state`** for window math.

## Invariants & traps

- **Three OS branches, one normalized shape.** `collect_linux` (`/proc`,
  `nvidia-smi`/`rocm-smi`), `collect_windows` (PowerShell), `collect_macos`
  (`sysctl`/`vm_stat`/`top`, no `/proc`, no nvidia-smi) all return the same keys
  (`src/stats_collector.py:164,200,288`). Add a field to all three or it will be
  missing for some peers.
- **Use `ram_gb()` for RAM.** Sub-GB boards (Pi Zero ~0.4 GB) must not floor to
  0 (`src/stats_collector.py:17-25`). `detected.ram_total_gb` writers must use
  it too (see `fleet-machines`).
- **`detected` is merged by hardware writers, not by stats.** Stats returns a
  fresh dict; the 120 s watcher merges it into `detected` because live stats do
  not carry `arch`/`board`/`driver_version` (`src/routes/hardware.py:73-100`).
  Never replace `detected` from a stats payload.
- **Stats history is in-memory only.** `KEEP_SECONDS = 3600`, interval clamped
  to 5–60 s via `MIN_INTERVAL`/`MAX_INTERVAL` (`src/stats_history.py:24-28`);
  `FARM_STATS_HISTORY_SEC=0` disables it. Restart empties history — do not
  promise persistent charts.
- **Usage rows are encrypted one-per-line.** `_writer_loop` seals each row with
  `secrets_vault.encrypt_value` into `config/usage/key.<name>.enc`
  (`src/usage_collector.py:98-111`); reads decrypt line-by-line and bucket in
  memory (`aggregate`, `191`). No prompt/response text is ever stored — only
  ts/kind/model/status/dur/tokens/est.
- **Usage identity is the key NAME, lowercased for the filename.**
  `_keyfile` normalizes case/`-_.` so "Dad" and "dad" share one file
  (`src/usage_collector.py:65-70`). Never key by raw token.
- **Quota windows are local-calendar day/week/month.** `_window_bounds` starts
  the week Monday; `check_quota` returns the exhausted window with retry_after
  (`src/usage_collector.py:413-449`). Missing/0 = unlimited. Counting is
  generation requests only, enforced in the gateway — usage routes only report.
- **Usage reads are strictly per-identity.** `/api/usage` and `/by-model` use
  the caller's name; `?who=` is admin-only (`src/routes/auth.py:234-305`).
  Console rows belong to the console identity alone.
- **Captures are failed-request-only and redacted.** `poll_once` keeps status
  ≥ 400 captures, up to `KEEP = 100`, while swap runs (`src/swap_captures.py:85-100`);
  `SECRET_HEADERS` redacts auth/cookie before storing or returning
  (`swap_captures.py:23-33`), and bodies truncate to `BODY_LIMIT = 8000`
  (`:21,51`). Do not un-redact.
- **Activity is filtered per key and hides client address.** Scoped keys see
  only granted models and get `src=None` (`tests/test_swap_metrics.py:59-68`);
  unknown callers see nothing.
- **GPU tokens are vendor-prefixed.** `CUDA0`, `ROCm0`, `SYCL0`, plain `Metal`
  (`src/gpu_vendor.py:38-55`). Never hardcode `CUDA`.

## Recipes

### Add a stats field

1. Produce it in `collect_linux`, `collect_windows`, and `collect_macos` (and
   the agent `/metrics` payload in `peer_agent/llama_peer_agent/metrics.py` if
   peers must report it).
2. Surface it through `machine_stats` and, if charted, `_sample` in
   `stats_history.py` and `/api/stats/history`.
3. If it belongs in `detected`, merge it in the hardware watcher/detect paths.

### Add a usage metric

1. Extend the row in `usage_collector.record` and the aggregation in
   `aggregate`/`by_model_daily`.
2. Keep it numeric; never add prompt/response text.
3. Add an isolated store test (monkeypatch `USAGE_DIR`, encrypt with a temp
   `ENV_PATH`).

### Add an activity field

1. Update `_activity_row` / `_speed_stats` in `src/routes/swap.py` and the
   scoped-key filtering.
2. If it needs a capture, extend `swap_captures.summarize` (redaction first).
3. Update `tests/test_swap_metrics.py` / `tests/test_swap_captures.py`.

### Change history interval

- Runtime via `/api/stats/history/interval` → `stats_history.set_interval`
  (clamped). Env `FARM_STATS_HISTORY_SEC` only seeds the start value.

## Persistence / config / secrets

`config/usage/key.<name>.enc` is per-identity encrypted history (git-ignored).
`config/onboarding_metrics.json` is separate (see `onboarding-quickstart`).
Stats history and captures are memory-only. Usage files are encrypted with the
vault's key, so rotating `FARM_SECRET_KEY` makes old rows unreadable — treat
that as data loss, not migration. No secrets in any telemetry row or response.

## Verify

```bash
.venv/bin/python -m py_compile src/stats_collector.py src/stats_history.py src/usage_collector.py src/swap_captures.py src/gpu_vendor.py src/routes/auth.py src/routes/swap.py
.venv/bin/python -m pytest tests/test_stats_history.py tests/test_usage_quota.py tests/test_swap_captures.py tests/test_swap_metrics.py tests/test_stats_gguf.py
```

## Sync obligations

Update `docs/api.md` (and `docs/access.md` for quota/usage semantics), `farmctl`
if scriptable, and the sibling public site per `AGENTS.md`.
