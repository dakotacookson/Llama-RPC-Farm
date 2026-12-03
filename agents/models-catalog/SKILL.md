---
name: models-catalog
description: Model configs, GGUF/HF scanning, shard collapse, store:// path resolution, placement recommendations, and config advice. Load when editing config/models/*.yaml, model_parser.py, gguf_inspect.py, path_resolver.py, placement.py, config_advice.py, routes/models.py, or routes/scanning.py.
area: backend/models
files:
  - config/models/
  - src/config_loader.py
  - src/model_parser.py
  - src/gguf_inspect.py
  - src/path_resolver.py
  - src/placement.py
  - src/config_advice.py
  - src/routes/models.py
  - src/routes/scanning.py
  - docs/models-and-variants.md
  - docs/model-loading.md
---

# Models catalog — configs, scanning, paths, placement

One YAML file per model in `config/models/<model_id>.yaml`. `model_id` is the
identity (llama-swap key, API path, visualizer node); `name` is display only.
`base_path` is a portable `store://` alias, never an absolute path. The scanner
collapses GGUF/HF shards into one entry; variants live inside their base file
and share its GGUF filename. Placement/advice modules consume the config plus
machine hardware to recommend a launch shape.

## Ownership map

| File | Owns |
|---|---|
| `src/config_loader.py` | `list_models`/`get_model`/`save_model`/`delete_model`, visibility + variant filtering, hardware sync, model path helpers. |
| `src/model_parser.py` | Directory scan for GGUF and HF/safetensors; shard collapse; mmproj/MTP separation. |
| `src/gguf_inspect.py` | Minimal GGUF metadata (arch, tensor count, MTP layers, sizes). |
| `src/path_resolver.py` | `store://` ↔ per-platform root resolution (`config/stores.yaml`). |
| `src/placement.py` | Baseline placement/flag recommendation from model need vs machine inventory. |
| `src/config_advice.py` | Non-blocking warnings for model/serve-group/machine-group configs. |
| `src/routes/models.py` | `/api/models` CRUD, `/api/rpc-map`, icons hook, tune estimate/defaults, file delete. |
| `src/routes/scanning.py` | Stats, scans, `/api/safe-defaults`, machine detail. |
| `config/models/*.yaml` | Per-model source of truth. |

Single sources of truth: **`config_loader`** for model CRUD/visibility;
**`path_resolver`** for `store://`; **`model_parser`** for scan shape;
**`placement.recommend`** for baseline placement.

## Invariants & traps

- **Variants share the base model's GGUF filename.** Any filename→servers map
  must not let variant data overwrite the base key (`docs/models-and-variants.md:88-95`;
  the visualizer bug where aibox3 lit for an aibox1-only model).
- **Model configs use `store://`, never absolute paths.**
  `path_resolver.PREFIX` (`src/path_resolver.py:17`); resolve per target OS with
  `resolve_for` (`:49`) / `resolve_local` (`:56`). An absolute path breaks
  portability and the model-sync copy plan.
- **Shard collapse is one entry.** `SHARD_PATTERNS`
  (`src/model_parser.py:21-26`) covers `-000XX-of-000YY.gguf`,
  `.safetensors`, and `part N of N`; `base_path` points at the FIRST shard.
  `mmproj-*`/`mtp-*` are projectors, not models (`src/model_parser.py:154-159`).
- **HF/safetensors needs `config.json` + a `*.safetensors`.** One directory is
  one entry; stray adapters are not weight shards (`src/model_parser.py:69-109`).
  `format` is `gguf` or `hf`; HF entries are not launchable by llama.cpp.
- **Visibility is two layers.** `private: true` is trusted-request-only and a
  scoped key's exact grants narrow further
  (`config_loader._is_private_visible`, `src/config_loader.py:480-516`).
  `_filtered_variants` (`693-722`) prevents a base grant from exposing ungranted
  variants.
- **`list_models` skips tuner scratch files** (`*__tune_tmp*`, `*__ab_single*`)
  and orphan MTP-only GGUFs (`src/config_loader.py:640-691`). Keep both.
- **`save_model` validates `model_id`** against path traversal/blank
  (`src/config_loader.py:747-765`) and strips `_file`/empty `variants`. Do not
  bypass it with a raw file write while serving.
- **CPU/RAM-only placements are first-class.** `placement.recommend` degrades
  to a CPU/RAM box rather than returning empty (`src/placement.py:363-378`) and
  emits `<machine>-RAM` chips for peer RAM (`393-402`). `RAM_USABLE_FRAC` is
  0.8 (`src/placement.py:29`). Do not reintroduce a GPU-only early raise.
- **Hardware sync rewrites chips to current slots.** `sync_models_to_hardware`
  (`src/config_loader.py:775-897`) drops dead GPUs, appends new ones, and keeps
  RAM only when available. Detection runs it via `routes/hardware.py`.
- **`/api/rpc-map` is the only sched-token numbering view.** It mirrors
  `rpc_manager.compute_rpc_map` and returns `{}` for local-mode deployments
  (`src/routes/models.py:172-219`). Do not add a second numbering scheme.
- **`load_balance` is not sharding and not variants.** `swap:true` is forced off
  for a group containing replicas (`docs/models-and-variants.md:97-135`).

## Recipes

### Add a model field

1. Add it to the model config shape in `routes/models.ModelConfigIn` and the
   save/merge path (`src/routes/models.py:235-412`).
2. If it affects launch, teach the engine adapter / `rpc_manager` and the
   swap-plan generator; keep variant merge in `model_sync._deployments` and the
   route's variant handling in sync.
3. Update `docs/models-and-variants.md` / `docs/model-loading.md`.
4. Tests: `tests/test_placement.py`, `tests/test_config_advice.py`,
   `tests/test_build_command.py` as applicable.

### Add a scanner rule (new shard/format)

1. Extend `SHARD_PATTERNS` or `scan_directory` in `src/model_parser.py`.
2. Update `_split_base_and_shard` and the HF dir detection together.
3. Add cases to `tests/test_model_discovery.py` (GGUF, HF, recursive, stray).

### Change placement/advice

1. `placement.recommend` returns the shapes the model editor consumes; keep
   chips (`<machine>-CUDA0`, `<machine>-RAM`) and `expose` consistent.
2. `config_advice` is warnings-only; do not duplicate engine validation that
   `rpc_manager.validate_model` already reports (`src/config_advice.py:108-111`).
3. Update `tests/test_placement.py` / `tests/test_config_advice.py`.

### Delete a model

- Use `DELETE /api/models/{id}` (and optionally `/file`); never delete the YAML
  only, or swap routes keep referencing it until the next push.

## Persistence / config / secrets

`config/models/*.yaml` is per-install, git-ignored user data. `store://` roots
live in `config/stores.yaml`. Model configs may reference `private: true`,
`load_balance`, `variants`, `expose`, `flags` — flags are stored verbatim and
quoted at command-build time. Model files themselves live outside `config/` in
the store. No secrets belong in model configs (mmproj/draft paths only).

## Verify

```bash
.venv/bin/python -m py_compile src/config_loader.py src/model_parser.py src/gguf_inspect.py src/path_resolver.py src/placement.py src/config_advice.py src/routes/models.py src/routes/scanning.py
.venv/bin/python -m pytest tests/test_model_discovery.py tests/test_placement.py tests/test_config_advice.py tests/test_build_command.py tests/test_scan_cache.py
```

## Sync obligations

Update `docs/models-and-variants.md`, `docs/model-loading.md`, `docs/api.md`,
`farmctl models`, and the sibling public site per `AGENTS.md`.
