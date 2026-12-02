---
name: ui-model-editor
description: Model configuration editor — 3-step wizard, flags in three synced views, variants/additional configs, hardware chips, device-order preview, engine-manifest gating. Load when editing `modelFormLoad`, `mowiz*`, `addFlagRow`, `setCtxViews`/`setKvCacheViews`/`upsertFlagTextLine`, variant functions, `renderModelServers`, `buildDeviceOrderTokens`, the Models tab, or `/api/models` config payloads.
area: frontend
files:
  - ui/static/app.js (flags 4064-4150, model wizard/modelFormLoad 4150-4248, mowiz* 4249-4295, variants 4296-4788, flag sync 4789-4938, device order 5538-5624, renderModelServers 5625-5731, engine manifest 5732-5881)
  - ui/templates/index.html (#tab-models 530-722, variant modal 2450-2545)
  - ui/static/style.css (model advanced 2263-2314, collapsible 2264-2314, variants 2314-2374, device-order preview 2392-2449)
  - src/routes/models.py
  - src/engine_manifest.py
  - src/engine_registry.py
---

# Model editor — configs, flags, variants, placement

## What it is

The Models tab is the most stateful form in the app: one wizard edits a base
model plus variants, hardware selection is chip-based, and flags are mirrored
across three views. The engine manifest (not engine-name checks) decides which
editor sections exist.

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Wizard | `modelFormLoad` 4161-4248, `mowizEditing`/`mowizShow` 4249-4273, `mowizHardwareCount` 4274-4276, `mowizNext` 4277-4295 | `#mowiz-step-1/2/3` 530-722 | model advanced 2263-2314 | — |
| Flags (3 views) | `flagsToText` 4064-4070, `textToFlags` 4071-4087, `setFlagsMode` 4088-4111, `addFlagRow` 4112-4120, `readFlags` 4136-4149, `syncCommonFlagsToRows` 4810-4833, `upsertFlagRow` 4838-4848, `upsertFlagLine` 4849-4851, `setCtxViews` 4852-4867, `setKvCacheViews` 4868-4879, `upsertFlagTextLine` 4880-4895 | `#flags-container` 682, `#flags-text` 683, `#flag-ctx-size/cache-k/cache-v` 665-671 | 2263-2314 | `routes/models.py` |
| Variants | `renderVariants` 4303-4312, `addVariantCard` 4313-4336, `refreshVariantSummary` 4337-4353, `openVariantModal` 4354-4444, `variantModal*` 4450-4584, `collectVariants` 4759-4788 | `#variants-card` 709-712, `#variant-modal` 2393-2545 | variants 2314-2374 | `VariantsIn` in `models.py` |
| Hardware / servers | `renderModelServers` 5625-5693, `parseChip` 5694-5699, `updateServersFromHardware` 5700-5717 | `#mo-servers-chip-list` 567 | chips 1556-1671 | `GET /api/machines` |
| Device order | `buildDeviceOrderTokens` 5538-5600, `renderDeviceOrderPreview` 5601-5624 | `#chips-order-policy` 645-650 | device-order preview 2392-2449 | `/api/rpc-map` numbering |
| Engine gating | `engineManifest` 5732-5737, `manifestHasSection` 5738-5742, `manifestHiddenPanels` 5743-5745, `applyEngineHints` 5746-5853, `renderFlagPresets` 5855-5880 | `data-editor-section`, `data-engine`, `data-panel` nodes | — | `src/engine_manifest.py` |
| Save/tune | `saveModelForm` 5028-5210, `pollSwapReload` 5225-5272, `tuneStart` 5494-5531, `applyPreset` 5000-5027 | `#model-reset`/`#model-save`/`#model-tune` 699-705 | — | `models.py` `/api/models*`, `/api/tune/*` |

## Invariants & traps

- **Flags have THREE synced views.** Common inputs (`#flag-ctx-size`,
  `#flag-cache-k`, `#flag-cache-v`), chip rows (`#flags-container`), and raw
  text (`#flags-text`). Editing any one must update the other two live, guarded
  by the `syncingCtx` reentrancy flag (`app.js:4852-4879`). `setCtxViews` and
  `setKvCacheViews` are the only correct writers; never poke one view directly.
- **ctx-size answers to the `--c` alias.** `upsertFlagRow` treats row key `c`
  as `ctx-size` (`app.js:4840-4842`) and the text parser reads `f["ctx-size"]
  ?? f["c"]` (`app.js:4926`). A `--c` flag must not create a duplicate row or be
  dropped.
- **Flags serialize through `textToFlags`.** Bare flags become `true`,
  `true`/`false` become booleans, numeric strings become numbers
  (`app.js:4071-4087`). Keep that coercion when adding flag types or saved
  configs will change shape.
- **Variants share the base model's file.** The variant wizard has no separate
  source step (`index.html:2455-2460`, `v-base_path` inherited). Only
  hardware/flags/placement differ. The filename→servers overlap trap lives in
  the visualizer (`buildFlowModelMaps`) — see `ui-visualizer-logs`.
- **Editor sections are manifest-driven.** `applyEngineHints` hides
  `[data-editor-section]` not listed in `ui_manifest.model_editor.sections`,
  hides `[data-panel]` in `hidden_panels`, and `[data-engine]` for foreign
  engines (`app.js:5780-5810`). The complete inventory is
  `src/engine_manifest.py` (`UiHintsMixin.ui_manifest`). Do not hardcode
  `engine === "llama_cpp"` for a new section — add it to the manifest.
- **Device order is one grammar.** `parseChip` splits on the last hyphen;
  `buildDeviceOrderTokens` mirrors backend `_vram_first_key` and
  `compute_rpc_map` (`app.js:5538-5600`). Never add a second numbering scheme or
  reorder host vs peers differently.
- **Hardware chip ids are `<machine>-<RESOURCE>`** (e.g. `aibox1-CUDA0`,
  `box2-RAM`); host RAM is implicit and dropped from `--device`
  (`app.js:5571-5578`). GPU prefixes come from vendor (`gpuPrefix` 3138).
- **`modelFormLoad` edit vs new is explicit.** `isEdit ?? Boolean(m.model_id)`
  (4161-4163); a scanned path with a suggested id is still a NEW model. This is
  the same wizard-state bug class as the machine wizard.
- **Save can trigger a cluster reset** (`#model-reset`, `index.html:701`) — destructive;
  it stops llama-swap + all RPC/llama processes cluster-wide before pushing.

## Recipes

### Add a flag to the common (synced) controls

1. Add the input to the Advanced/Common-flags block (`index.html:665-671`).
2. Map it into `syncCommonFlagsToRows` (`app.js:4810-4833`) so it reaches the
   chip rows and raw text on save.
3. If it belongs to ctx/KV, wire it through `setCtxViews`/`setKvCacheViews`;
   otherwise add an `upsertFlagRow` + `upsertFlagTextLine` pair.
4. Add the reverse listener (rows + text → common) mirroring the existing
   `wireKvCacheSync`/`wireCtxSync` IIFEs (`app.js:4897-4936`).
5. Verify `node --check ui/static/app.js` and that a save round-trips.

### Add an editor section (engine-gated)

1. Add the section id to `ui_manifest().model_editor.sections` in
   `src/engine_manifest.py` (and only for engines that own it).
2. Tag the template block `data-editor-section="<id>"` (see `flags` 681).
3. `applyEngineHints` hides it automatically when absent; no JS branch needed.
4. Run `tests/test_dec10_editor_ui.py`.

### Add a variant field

1. Add the input to `#variant-modal` step 3 (`index.html` ~2490-2545), using
   `v-*` classes.
2. Read it in `collectVariants` (`app.js:4759-4788`) and prefill it in
   `openVariantModal`/`variantModalSave` (4354-4584).
3. Extend `VariantIn` in `src/routes/models.py:23-40` and the merge/precedence
   logic (variant value else base).
4. Ensure `buildFlowModelMaps` still guards base filenames — see visualizer skill.

### Add a hardware chip behavior / device-order change

1. Update `parseChip` only if the id grammar changes (keep last-hyphen split).
2. Update `renderModelServers` (5625) to emit the chip.
3. Update `buildDeviceOrderTokens` (5538) to order/resolve it; keep parity with
   backend `compute_rpc_map`/`_vram_first_key`.
4. Add a preview assertion; see `tests/test_device_mapping.py`.

## Persistence / config / secrets

- Model configs are `config/models/*.yaml` (runtime CRUD via `/api/models`).
  Paths are `store://` aliases — never absolute paths.
- Tune results are written back into the model YAML by the backend
  (`/api/tune/*`), not by the UI.
- No secrets in model YAML or flags; token/keys stay in the vault. Flags are
  `shlex.quote`d server-side — do not bypass that by emitting shell from JS.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/models.py src/engine_manifest.py
.venv/bin/python -m pytest tests/test_dec10_editor_ui.py tests/test_dec11_downloads_models_ui.py \
  tests/test_model_discovery.py tests/test_device_mapping.py
```

Manual: edit a model, type ctx in the common input and confirm the chip row +
raw text update live (and vice-versa, including `--c`); add a variant; switch
engine and confirm hidden sections/panels; preview device order tokens.

## Sync obligations

Model-editor changes are user-facing: update `docs/models-and-variants.md`,
`docs/api.md`, `docs/tuner.md` if relevant, `farmctl` when scriptable, and the
sibling `../llama-rpc-farm-site`. Restart `./restart.sh --ui` after Python edits.
