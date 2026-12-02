# Models, flags, device order & variants

## Model config anatomy

One YAML file per model in `config/models/`. Key fields:

- `model_id` — the identity everywhere (llama-swap key, API paths,
  visualizer node ids). `name` is display only.
- `base_path` — `store://llm-models/<file>`; sharded models point at the
  FIRST shard (`-00001-of-00003`); the scanner collapses shards into one
  model (`model_parser.py`).
- `runtime: llama` (GGUF) or `mlx` (Apple Silicon; base_path is an HF
  repo id, served via `python -m mlx_lm server`, no RPC/--device).
- `servers` — machines this model deploys across; first is the master
  for this model (llama-server host), rest are RPC peers.
- `load_balance` — optional: instead of one RPC-split deployment, run one
  full model copy per machine selected in `device_order`.
- `lb_strategy` — `least_inflight` or `round_robin`.
- `lb_keep_warm` — keep replica TTL at 0 so all copies stay loaded.
- `lb_max_inflight` — soft per-replica concurrency cap; the editor keeps
  it equal to llama.cpp's `--parallel` so routing and real slots agree.

## Model formats (GGUF vs HF/safetensors)

The scanner (`model_parser.py`) recognizes both:

- **GGUF** — a file (or shard set `model-00001-of-00003.gguf` / `part 01
  of 03`) is ONE model entry; llama.cpp serves the file.
- **HF/safetensors** — a directory containing `config.json` plus at
  least one `*.safetensors` is ONE catalog entry. Its
  `-000XX-of-000YY.safetensors` shards collapse into that single entry
  (same shard pattern as GGUF splits); stray safetensors files
  (`adapter_model.safetensors`) are not weight shards and are left out.
  A safetensors file alone is not identifiable — the architecture comes
  from `config.json`.

Every scanned entry carries `format`: `"gguf"` | `"hf"`. llama.cpp
serves GGUF only; HF-format entries are not launchable and are hidden
from the Models table.

Explicit chip order: `<machine>-<token>` comma-joined, e.g.
`aibox1-CUDA0,aibox1-CUDA1,aibox1-CUDA2,aibox3-CUDA0,aibox3-CUDA1`.

- `as-selected` policy: used verbatim (peer order = --rpc order).
- `vram-first` policy: `_vram_first_key` reorders — all GPUs before any
  CPU; host leads; then machines by total VRAM desc (or RAM desc for
  CPU devices). Stable sort preserves chip order within ties.
- Empty device_order → auto from machine detection (`_auto_device_order`).

The editor's hardware chips write this string; `renderDeviceOrderPreview`
shows the resulting token sequence live.

## flags (three synced views)

The model editor shows flags in three places that must stay in sync live:

1. **Common inputs**: `#flag-ctx-size` (answers to the `--c` alias too),
   `#flag-cache-k` / `#flag-cache-v` dropdowns, flash-attn / jinja chips.
2. **Chip rows**: `#flags-container` key/value rows.
3. **Raw text**: `#flags-text`, one `--flag [value]` per line, `#`
   comments allowed.

Editing any one updates the other two immediately:

- ctx: `setCtxViews` (common ↔ rows ↔ text, `upsertFlagLine` writes the
  text view; `upsertFlagRow` handles duplicate `ctx-size`/`c` keys)
- KV cache: `setKvCacheViews` + generic `upsertFlagTextLine(key, value)`
- Save path: `syncCommonFlagsToRows` folds common inputs into rows so
  `readFlags()` sees everything regardless of active view.

Flag value coercion: `true`/`false` → bool, numeric → number, else
string. Bool `true` renders as a bare flag; flags stored as bool but
requiring a value upstream get a default (only `--cors-origins` today).

## Variants (additional configs)

Each variant is a sub-config with its own `label`, optional
`servers`/`device_order`/`expose`/`flags`/... overrides. Effective
config = base merged with variant (variant value wins; `null` inherits).

Examples from this fleet:

- `qwen3-8-27b-...-128k` (aibox1-only, ctx 128000) with variant
  `rpc-X3` (aibox1 + aibox3, ctx 300000, parallel 3).
- In llama-swap config both appear as `model_id` and
  `model_id--<label>` entries.

**Critical invariant:** variants share the base model's GGUF filename.
Any filename → servers mapping (e.g. `buildFlowModelMaps` in app.js)
must never let a variant's data overwrite the BASE filename keys, or
streaming the plain model lights the variant's machines (this bug
happened — the visualizer showed aibox3 while only aibox1 served).

Variant save diffs against the primary's flags so untouched prefilled
values stay inherited (`variantModalSave`).

**Load balancing is per variant.** The Additional config editor has its own
`load_balance`, `lb_strategy`, `lb_keep_warm`, and `lb_max_inflight` controls;
a variant never inherits the primary's LB flag. An opted-in variant expands to
one full replica per selected machine (`model--label__lb-<machine>`) and is
exposed at `:8090` as `model--label`, with its own gateway catalog entry.
Capacity/context math uses the variant's `lb_max_inflight` and its own
`ctx-size / parallel` (the same rule as the primary).

## Load-balanced replicas

Enable **load balance across selected machines** in the model editor. The
same `device_order` hardware selection is grouped by machine:

```text
aibox1-CUDA0,aibox3-CUDA0,aibox1-CUDA1,aibox3-CUDA1
```

becomes two full replicas:

```text
aibox1: aibox1-CUDA0,aibox1-CUDA1
aibox3: aibox3-CUDA0,aibox3-CUDA1
```

This is **not** RPC sharding. Each machine loads the complete model. The
public model id stays one name at `:8090`; the gateway selects a replica,
rewrites the request's `model` field internally, and exposes only the
public id on `/v1/models`.

- `least_inflight` uses capacity weight + active request count.
- `round_robin` cycles replicas.
- `lb_max_inflight` makes the gateway prefer another replica when one is full;
  the UI/API keeps it equal to `--parallel`.
- `lb_keep_warm` creates a persistent co-serve group so replicas do not
  evict each other and remain loaded.
- The UI **Load** action prewarms every replica sequentially and returns
  only after all are healthy. Direct `:8090` traffic also retries llama-swap's
  transient cold-start `group is shutting down` / `upstream exited` errors.
- `load/evict` on the public model applies to all replicas.
- `/api/swap/loaded` and activity views collapse replica ids back to the
  public model.
- A user serve group containing the public model is expanded to all of its
  replicas. `swap:true` is forced off for that group because replicas must
  co-serve.

The generated llama-swap config contains the internal replica entries and
one public virtual model. All client traffic still goes through `:8090`.

## Serve groups (llama-swap)

`config/swap_groups.yaml` groups MODELS (not machines):

- `swap: true` → llama-swap group: loading one member evicts the others
- `exclusive: true` → member loads evict ALL models
- `persistent: true` → llama-swap keeps the group's slot warm

Generation maps these into llama-swap's `groups:` section at push time
(`swap_manager.generate()`); the `_swap_key` namespaces model ids so
co-served models don't collide.

## Model editor wizard (3 steps)

1. **Source** — pick a scanned GGUF (scan root from Settings) or paste a
   path; safe defaults apply on Configure (not Scan).
2. **Hardware** — group affinity (optional) + GPU/RAM chips → servers +
   device_order.
3. **Details** — ids, runtime, advanced panel (tensor placement, order
   policy, flags views, pinned/TTL, variants card).

Advanced badge counts customized advanced fields live.