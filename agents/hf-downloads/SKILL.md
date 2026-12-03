---
name: hf-downloads
description: Hugging Face GGUF search (cursor paging), download bundles (shard collapse, companions, metadata), per-model icon cache, and the image proxy. Load when editing hf_browse.py, hf_downloader.py, hf_icons.py, model_parser.py, routes/hf.py, routes/scanning.py, config/model_icons.json, or debugging HF search/paging/download/icon issues.
area: backend/hf
files:
  - src/hf_browse.py
  - src/hf_downloader.py
  - src/hf_icons.py
  - src/model_parser.py
  - src/routes/hf.py
  - src/routes/scanning.py
  - config/model_icons.json
  - docs/models-and-variants.md
---

# Hugging Face downloads — search, bundles, icons

`hf_browse` proxies HF GGUF search/collections and checks gated-file access;
`hf_downloader` runs background downloads into a per-model bundle under a store
alias; `hf_icons` keeps a permanent model→icon URL cache; `routes/hf.py` exposes
all of it plus the same-origin image proxy. Browsing is token-optional (public
repos work anonymously), but a saved token is sent as an `Authorization` header
— never in a URL.

## Ownership map

| File | Owns |
|---|---|
| `src/hf_browse.py` | Token/header helpers, GGUF search with cursor paging, author index crawl, collection fallback, `check_file_access`. |
| `src/hf_downloader.py` | `JOBS`/`BUNDLES`, plan/start/finalize/cancel, sibling-shard + companion selection, metadata files, `farm-bundle.json`. |
| `src/hf_icons.py` | `config/model_icons.json` cache, `_sanitize_icon_url`, atomic save. |
| `src/model_parser.py` | Shared shard patterns used when scanning landed files. |
| `src/routes/hf.py` | `/api/hf/*`, `/api/downloads*`, `/api/models/*/icon`, `/img-proxy`. |
| `src/routes/scanning.py` | Stats/scan views that surface downloaded models/icons. |
| `config/model_icons.json` | Model → icon URL cache (git-ignored runtime data). |

Single sources of truth: **`hf_downloader._plan_bundle`** for what a download
contains; **`hf_browse.search_gguf`** for paging; **`hf_icons._load_model_icons`
/ `_save_model_icons`** for the icon cache.

## Invariants & traps

- **The HF token never goes in a URL.** `_headers` puts it in
  `Authorization: Bearer` (`src/hf_browse.py:87-92`); `check_file_access` does
  the same (`:1077+`); `hf_hub_download` receives `token=` (`hf_downloader.py:124-133`).
  Do not add `?token=` links or log the token.
- **Public browsing retries anonymously on 401/403.** Fine-grained tokens are
  entity-scoped and HF can 403 another owner's public collection; `_get_public`
  retries without auth and returns the original token response if anonymous
  also fails (`src/hf_browse.py:93-112`). Keep this for private/own repos.
- **Search pages by HF's `Link: rel="next"` cursor, not `skip`.** `search_gguf`
  returns `next_cursor`/`has_more` (`src/hf_browse.py:731-1075`); the cursor
  chain is the supported path. Do not reintroduce offset paging.
- **Shard collapse is the whole split, not one file.** `start_shards` /
  `_plan_bundle` uses `sibling_shards` to fetch every shard of the selected
  split together (`src/hf_downloader.py:579-638,723-766`); the scanner later
  collapses them into one model (`model_parser.SHARD_PATTERNS`).
- **Companions are conservative: one mmproj + one matching MTP/draft.**
  `_select_companions` (`src/hf_downloader.py:299-370`) deliberately excludes
  other full-model quants and extra companion variants. Grabbing all of them
  silently multiplies the download.
- **A bundle is `<store>/<model-stem>/` with a manifest.** It contains the
  weights/shards, one mmproj, one MTP/draft, metadata (`config`/tokenizer/etc.),
  license/README, and `farm-bundle.json` (`src/hf_downloader.py:1-30`).
  `_finalize_bundle` waits for all files then writes the manifest
  (`:515-537`). Existing flat files are left alone.
- **Cancel is cooperative and job-scoped.** `cancel(job_id)` marks the job and
  terminates its process (`src/hf_downloader.py:838-849`); the poller/route
  reports per-job status. Do not assume cancel deletes partial files — cleanup
  is separate (`cleanup_stale_cache`, called at boot).
- **Icon cache sanitizes on load.** `_sanitize_icon_url`
  (`src/hf_icons.py:14-31`) strips HTML/JSON leakage and rejects non-http(s);
  one polluted entry is re-saved clean. Keep the cache key as the model family
  so quants/shards share one icon (`src/routes/hf.py:182-190`).
- **`/img-proxy` is scheme + image-type gated, NOT host-allowlisted.**
  `img_proxy` accepts any `http(s)` URL, fetches it, and rejects non-image
  content by `Content-Type` or magic bytes (`src/routes/hf.py:132-167`). It has
  no domain allowlist today — do not claim one; if you add one, preserve the
  magic-byte sniff and `Cache-Control` behaviour.
- **`config/model_icons.json` is runtime data.** It is generated/cached, not
  source; edits by hand are allowed but the loader sanitizes and may rewrite it.

## Recipes

### Add a download to a bundle

1. Change `_plan_bundle` / `_select_companions` in `src/hf_downloader.py`; keep
   main shards, companions, and metadata in one plan.
2. Ensure `_finalize_bundle` waits for every job id before writing the manifest.
3. Update `docs/model-loading.md` and `tests/test_hf_companions.py`.

### Change search/paging

1. Edit `search_gguf` and preserve the `next_cursor`/`has_more` contract.
2. Keep the anonymous-retry behavior for public content.
3. Update `tests/test_hf_cursor_paging.py`,
   `tests/test_hf_collections_filter.py`, `tests/test_hf_author_index.py`.

### Add an icon source

1. Extend `_resolve_icon_url` in `src/routes/hf.py`; persist through
   `_save_model_icons` only for a valid https URL.
2. Keep `_sanitize_icon_url` as the guard; add a test for polluted input.
3. Do not bypass `/img-proxy` for cross-origin avatars.

### Harden the image proxy

1. Add a host/scheme allowlist in `src/routes/hf.py:132` before the fetch.
2. Keep the image content-type/magic-byte check and the 86400 s cache header.
3. Consider SSRF (loopback/private ranges) explicitly; document the decision.

## Persistence / config / secrets

Downloads land under the target `store://` root (see `model-sync`); bundles are
generated output, not git. `config/model_icons.json` is a git-ignored cache.
HF job/bundle state is in-memory only. The HF token lives in the vault and is
only read via `_token()`; never persist it in a bundle, manifest, or response.
`farm-bundle.json` records repo/revision/files — not credentials.

## Verify

```bash
.venv/bin/python -m py_compile src/hf_browse.py src/hf_downloader.py src/hf_icons.py src/model_parser.py src/routes/hf.py
.venv/bin/python -m pytest tests/test_hf_cursor_paging.py tests/test_hf_companions.py tests/test_hf_collections_filter.py tests/test_hf_author_index.py tests/test_model_discovery.py
```

## Sync obligations

Update `docs/models-and-variants.md`, `docs/model-loading.md`, `docs/api.md`,
`farmctl` if a download action is scriptable, and the sibling public site per
`AGENTS.md`.
