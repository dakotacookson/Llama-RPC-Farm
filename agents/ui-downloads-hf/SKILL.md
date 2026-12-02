---
name: ui-downloads-hf
description: Downloads tab + Hugging Face GGUF browser + the shared file-explorer modal — download-job polling, cursor paging, gated-repo access, file picking across machines. Load when editing `loadDownloads`, `initHfBrowse`, `doHfSearch`, `selectHfModel`, `fsLoad`, `openFsBrowse`, `/api/downloads`, `/api/hf/*`, or `/api/fs/browse`.
area: frontend
files:
  - "ui/static/app.js (downloader 8855-9135: fsLoad 8855-8899, openFsBrowse 8900-8912, closeFsBrowse 8913-8984, downloadsPageActive 8985-8990, loadDownloads 8991-9123; HF browser 9124-9717: initHfBrowse 9257-9301, doHfSearch 9302-9379, renderHfResults 9380-9417, selectHfModel 9418-9546, checkHfAccess 9547-9585, hfSet* 9586-9717)"
  - ui/templates/index.html (#tab-downloads 723-813, #fs-modal 2369-2392)
  - ui/static/style.css (downloads & logs 1764-1842, file explorer 2234-2263, HF browser 2374-2392, downloads sub-tabs 2481-2537)
  - src/routes/hf.py
  - src/routes/files.py
  - src/routes/scanning.py
---

# Downloads & Hugging Face — jobs, browse, file picker

## What it is

This area downloads GGUF/safetensors from HF (single + shard fan-out), lists
in-flight jobs, browses HF search/collections, and shares one filesystem
explorer modal with Settings and the machine form. It is data-fetch heavy; the
traps are pagination, gated access, and DOM churn.

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Job list / polling | `downloadsPageActive` 8985-8990, `loadDownloads` 8991-9123 | `#dl-pane-jobs` 807-812 (`#dl-jobs`) | downloads & logs 1764-1842 | `hf.py` `/api/downloads`, `/api/downloads/{id}/cancel` |
| Custom link | `#dl-start` handler 9098-9135 | `#dl-pane-custom` 795-806 (`#dl-link`, `#dl-store`) | sub-tabs 2481-2537 | `hf.py` `POST /api/downloads` |
| HF browse | `initHfBrowse` 9257-9301, `doHfSearch` 9302-9379, `renderHfResults` 9380-9417, `selectHfModel` 9418-9546, `checkHfAccess` 9547-9585, `hfSetQuant/Task/Format` 9586-9717, `dlSubTab` 9245-9256 | `#dl-pane-browse` 730-794 (`#hf-query`, `#hf-results`, `#hf-detail`) | HF browser 2374-2392 | `hf.py` `/api/hf/search`, `/api/hf/models/{a}/{n}/gguf`, `/api/hf/access/*`, `/api/hf/collections*` |
| Companies / icons | `getHfAvatar` 9136-9148, `loadHfCompanies` 9149-9189, `loadHfCollections` 9220-9244 | `#hf-company`, `#hf-collection` 776-781 | — | `hf.py` `/api/hf/companies`, `/api/hf/collections`, `/img-proxy`, `/api/models/icons/resolve` |
| File explorer | `fsLoad` 8855-8899, `openFsBrowse` 8900-8912, `closeFsBrowse` 8913-8984 | `#fs-modal` 2369-2392 | file explorer 2234-2263 | `files.py` `GET /api/fs/browse` |
| Size fit hint | `initHfBrowse` VRAM/RAM probe 9277-9283 | `#hf-results-hint` | — | `scanning.py` `/api/stats` |

## Invariants & traps

- **Download polling is 1s while page-visible.** `loadDownloads` clears and
  re-arms `downloadsTimer` only when any job is `downloading`, and the tick is
  guarded by `downloadsPageActive()` (`app.js:8985-8990`, 9110-9118). Leaving
  the Downloads/`dljobs` tab clears the timer in the tab handler
  (`app.js:445-450`). Keep both guards when adding a poller.
- **Job progress bars must patch in place.** For an existing job whose status is
  unchanged, `loadDownloads` only rewrites the `.metric-fill` width/background
  and the bytes line; it full-renders only new jobs or status changes
  (`app.js:9025-9085`). A blanket innerHTML rebuild makes every bar jump-cut
  (same rule as the dashboard).
- **HF paging is cursor-based, not offset.** State: `hfPage`, `hfCursor`,
  `hfNextCursor`, `hfCursorMode`, `hfCursorStack` (`app.js:9125-9127`). `doHfSearch`
  sends `cursor` when present and reads `data.next_cursor` / `data.paged_by`
  (`app.js:9350-9368`). Sparse quant filters can return empty cursor pages — the
  backend refills; do not "fix" it with an offset/skip. See
  `tests/test_hf_cursor_paging.py`.
- **Gated repos need the vault HF token.** Search failures are classified by
  regex into the gated/401/403 path (`app.js:9372-9376`); `selectHfModel` calls
  `/api/hf/access/{author}/{name}` via `checkHfAccess` (`app.js:9547`; invoked at 9534) before
  offering a download. The token is never sent to the browser — it lives in the
  vault and is used server-side.
- **FS browse is per-machine.** `fsTargetMachine` is threaded into
  `fsLoad`'s query (`app.js:8863-8868`) so the same modal browses the app host or
  a saved peer through its agent (`openFsBrowse` 8900). Unsaved machines cannot
  be browsed remotely (there is no remote shell) — the handler intentionally
  falls back to local with a toast (`app.js:8952-8961`). `set-model-dir` prefers
  a `store://` alias on select (`app.js:8966-8972`).
- **Large innerHTML renders.** `renderHfResults` builds a full card list and
  then lazily swaps avatars per author (`app.js:9380-9417`); `selectHfModel`
  renders the whole file/quant detail pane. Escape every dynamic string with
  `escHtml` — HF repo names/tags are untrusted.
- **Format is engine-driven.** `hfFormat` (`"gguf"`/`"safetensors"`) is pinned by
  `applyEngineHints` from `ui_manifest.downloads.formats`; the format chips can
  be hidden for single-format engines (`app.js:5830-5852`). Don't hardcode GGUF.

## Recipes

### Add a download filter / column

1. Add the control to `#dl-pane-browse` (`index.html:730-794`).
2. Include it in the `doHfSearch` query string and read state on reset
   (`app.js:9302-9345`).
3. Accept/pass it through `src/routes/hf.py` `/api/hf/search`.
4. Keep the gated/empty/error branches intact.
5. Verify `tests/test_hf_*.py`.

### Add a job action / field

1. Backend: add the endpoint in `src/routes/hf.py` (`/api/downloads*`).
2. UI: render the action in the `loadDownloads` job card (`app.js:9040-9085`)
   and bind it after render (cancel is the template).
3. If it changes stored files, call `noteScanDirty()` when the job completes so
   the Models scan list refreshes (`app.js:9086-9090`).
4. Do not rebuild all cards on each poll — patch the target card.

### Add a filesystem-browse entry point

1. Call `openFsBrowse(inputId, machineName|null)` from the new button
   (`app.js:8900`).
2. Ensure the target input exists and dispatches a `change` event on select (the
   handler does this at `app.js:8974-8977`).
3. Keep all paths behind `/api/fs/browse` (`files.py`), which is root-confined;
   never construct a direct host path from the browser.

### Change HF search source / collections

1. Collections bypass normal search: `doHfSearch` loads
   `/api/hf/collection?slug=` and maps items (`app.js:9320-9345`).
2. Preserve the "source/safetensors-only collection" empty state.
3. Backend contract in `hf.py` `/api/hf/collection` + `hf_browse.py`.

## Persistence / config / secrets

- Download destinations use `store://` aliases (`config/stores.yaml`); stores are
  listed by `/api/downloads/stores`.
- Jobs are in-process (memory) on the backend; the UI only reflects
  `/api/downloads`.
- The HF token lives only in the Fernet vault (`.env` `HF_TOKEN_ENC`), set via
  Settings → Defaults. Never echo it or put it in a URL; use
  `Authorization: Bearer` server-side only. `/img-proxy` (`hf.py:131`) proxies
  avatars/icons.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/hf.py src/routes/files.py
.venv/bin/python -m pytest tests/test_hf_cursor_paging.py tests/test_hf_companions.py \
  tests/test_hf_collection_fallback.py tests/test_hf_collections_filter.py \
  tests/test_hf_author_index.py tests/test_dec11_downloads_models_ui.py
```

Manual: start an hf:// download, leave and return to the tab (polling pauses),
watch two concurrent jobs' bars glide; search, page forward/back via cursor,
open a gated model and confirm the token guidance; browse a peer machine's
folder and pick it into Settings.

## Sync obligations

User-facing downloads/HF changes need `docs/*` (setup, api, models), `farmctl`
if scriptable, and the sibling `../llama-rpc-farm-site`. Restart
`./restart.sh --ui` after Python edits. See `AGENTS.md` "CLI, docs, and
public-site sync".
