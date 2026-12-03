---
name: engine-registry
description: The engine adapter seam — the one place app.py dispatches on engine, settings validation (bad engine = startup error), the EngineAdapter Protocol + UI manifest, and the machine engine-mode/backend pins. Load before adding an engine, touching VALID_ENGINES, engine_registry/engine_manifest, or GET/POST /api/settings engine handling.
area: core/engine
files:
  - src/engine_registry.py
  - src/engine_manifest.py
  - src/config_loader.py
  - src/routes/settings.py
  - src/routes/machines.py
  - docs/configuration.md
  - tests/test_engine_registry.py
  - tests/test_engine_mode.py
  - tests/test_engine_endpoints.py
---

# Engine registry — the adapter seam

`engine_registry` is the **only** seam `app.py` branches on. Each engine is an
adapter implementing the `EngineAdapter` Protocol; `LlamaCppAdapter` is pure
delegation to `rpc_manager`/`swap_manager`, so adding an engine does not fork
those modules.

## Ownership map

| File | Owns |
|---|---|
| `src/engine_registry.py` | `load_settings` (engine schema applied), `EngineAdapter` Protocol, `LlamaCppAdapter`, `_REGISTRY`, `get_engine(settings)`, `get_engine_section_adapter`. |
| `src/engine_manifest.py` | `EngineUxProtocol`, `UiHintsMixin`, `ui_manifest`/`ui_hints`, `hidden_panels`/`hidden_tabs`/`model_editor_sections`. |
| `src/config_loader.py` | Engine vocabulary: `ENGINE_LLAMA_CPP`, `VALID_ENGINES`, `DEFAULT_ENGINE`, `validate_engine`, `inject_engine_defaults`, `machine_swap_config_override`, `migrate_group_engines`. |
| `src/routes/settings.py` | `GET/POST /api/settings` (engine echo, `ui_manifest`/`ui_hints`, enum-checked writes), engine-flip restart. |
| `src/routes/machines.py` | `engine_mode` (auto|prebuilt|source) and `engine_backend` (auto|cpu|cuda|rocm|sycl|vulkan|metal) pins + validators. |

**Single sources of truth:** engine vocabulary = `config_loader` constants;
adapter resolution = `get_engine`; UI vocabulary = the adapter's `ui_manifest`.

## Invariants & traps

- **Only seam app.py branches on.** Comments state this explicitly
  (`src/engine_registry.py:1-7`); do not scatter `if engine == ...` past the
  registry.
- **Bad engine = startup error, never silent fallback.** `load_settings` →
  `inject_engine_defaults` → `validate_engine` raises `ValueError` listing valid
  values (`src/config_loader.py:81-88`; `src/engine_registry.py:463-482`).
  `get_engine` raises for a recognized-but-unregistered engine (`:476-481`).
- **Missing `engine` defaults to `llama_cpp`** for backward compatibility
  (`src/config_loader.py:105`; `docs/configuration.md:96-103`).
- **`VALID_ENGINES` currently is `("llama_cpp",)`.** Adding an engine means:
  extend the tuple, register an adapter in `_REGISTRY`, and implement the
  Protocol — not just the constant.
- **Adapter members are the contract.** `settings_section`, `build_command`,
  `probe`, `swap_entries`, `validate_model_config`, `validate_hosts`,
  `asr_language_system_message`, `filter_*_models`, `ui_manifest`. Keep
  delegating adapters byte-identical (`src/engine_registry.py:53-195`).
- **UI manifest is complete inventory.** `ui_manifest()` emits
  labels/hidden_panels/hidden_tabs/model_editor/flag_presets/launch/downloads;
  `ui_hints()` is a deprecated projection that must stay derived so the two
  cannot drift (`src/engine_manifest.py:53-106`).
- **Settings POST is engine-gated.** `POST /api/settings` refuses engine writes
  from scoped identities, enum-checks the value, and restarts the daemon when it
  changes (`src/routes/settings.py:272-323`).
- **`inject_engine_defaults` dispatches to the adapter** via a deferred import
  to avoid a cycle; dropping that dispatch silently disabled block validation
  (`src/config_loader.py:91-113`).
- **Machine pins are independent fields.** `engine_mode` validates
  `auto|prebuilt|source` (`src/routes/machines.py:167-176`); `engine_backend`
  validates the vendor list (`:177-190`). They drive installer/source decisions
  (see engines-installer skill), not the engine enum.

## Recipes

### Add an engine

1. Add the id to `VALID_ENGINES` in `src/config_loader.py:77`.
2. Implement an adapter class satisfying the Protocol in
   `src/engine_registry.py` (or a new module), register it in `_REGISTRY`.
3. Implement `settings_section` (validate/inject its YAML block) and
   `ui_manifest`.
4. Add tests mirroring `tests/test_engine_registry.py`; update
   `tests/test_engine_endpoints.py` shapes if routes change.
5. Update `docs/configuration.md`, `docs/architecture.md`.

### Change settings validation

1. Edit `validate_engine`/`inject_engine_defaults` and/or the adapter's
   `settings_section`.
2. Keep the error text listing valid values; add a test.

### Change the UI manifest

1. Edit `engine_manifest.py` (Protocol + mixin) and `LlamaCppAdapter.ui_manifest`.
2. Keep `ui_hints()` derived; update `tests/test_engine_registry.py`
   (`test_adapter_ui_manifest_shape`, `test_adapter_ui_hints_shape`).

## Persistence / config / secrets

- `config/settings.yaml` is the engine source of truth; writes go through the
  comment-preserving persister. Group entries carry their own `engine` (DEC-17).
- No secrets here; engine selection is not a secret.

## Verify

```bash
.venv/bin/python -m py_compile src/engine_registry.py src/engine_manifest.py src/config_loader.py src/routes/settings.py src/routes/machines.py
.venv/bin/python -m pytest tests/test_engine_registry.py tests/test_engine_mode.py tests/test_engine_endpoints.py
.venv/bin/python -m pytest tests/test_backend_selection.py tests/test_settings_roundtrip.py
```

## Sync obligations

User-facing: update `docs/configuration.md`, `docs/api.md` (settings payload),
`farmctl` if a new engine is scriptable, and the sibling
`../llama-rpc-farm-site` per AGENTS.md.
