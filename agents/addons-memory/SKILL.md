---
name: addons-memory
description: Farm Addons Memory — Docker-managed Qdrant, the proxy-only REST path with activity tracking, RAG ingest/chunk/dim-guard, the Obsidian poll watcher, the 3D visualizer, and per-person memory spaces. Load when changing Qdrant proxy/collections, ingest/embeddings, Obsidian graph/activity, memory grants, or the visualizer.
area: farm-addons
files:
  - src/farm_addons/qdrant.py
  - src/farm_addons/memory_brain.py
  - src/farm_addons/memory_backends.py
  - src/farm_addons/rerank.py
  - src/farm_addons/memory_extract.py
  - src/farm_addons/obsidian.py
  - src/farm_addons/obsidian_watch.py
  - src/farm_addons/rag.py
  - src/farm_addons/ingest.py
  - src/farm_addons/graph.py
  - src/farm_addons/viz.py
  - src/farm_addons/activity.py
  - src/routes/addons_qdrant.py
  - src/routes/addons_graph.py
  - docs/memory-addons.md
  - tests/test_qdrant_addon.py
  - tests/test_qdrant_proxy.py
  - tests/test_qdrant_proxy_client.py
  - tests/test_memory_spaces.py
---

# Addons Memory — Qdrant RAG, Obsidian graph, visualizer

## What it is

Mental model: Qdrant runs as a Docker container bound to loopback; clients
(and the app itself) reach it only through the farm proxy
`POST /api/addons/qdrant/proxy`, which enforces per-key collection grants and
records activity. `ingest.py` chunks documents, embeds through the farm's
OpenAI-compatible endpoint, and upserts with a dimension guard. Obsidian runs
as a headless desktop app and has NO farm proxy; activity comes from a poll
watcher. `activity.py` drives the visualizer and `data_rev` auto-refresh.

## Ownership map

| File | Owns |
|---|---|
| `src/farm_addons/qdrant.py` | Docker lifecycle, settings (`rag.qdrant`), REST client (`request`, `request_raw`), collections helpers |
| `src/farm_addons/rag.py` | vector-store provider registry (`providers`) |
| `src/farm_addons/graph.py` | graph provider registry (Obsidian) |
| `src/farm_addons/ingest.py` | embedding-model list, chunking, ingest, dim guard, reconstruct |
| `src/farm_addons/obsidian.py` | install/start/stop, Local REST API proxy, settings |
| `src/farm_addons/obsidian_watch.py` | poll watcher (reads from workspace.json, writes from mtime) |
| `src/farm_addons/viz.py` | PCA/random-projection to 3D |
| `src/farm_addons/activity.py` | in-memory activity tracker + `data_rev` |
| `src/routes/addons_qdrant.py` | `/api/addons/{rag,qdrant,memory,graph}/*` (status, config, proxy, ingest, visualizer) |
| `src/routes/addons_graph.py` | graph status/config/install + `obsidian/notes3d` |
| `docs/memory-addons.md` | user-facing guide |

Single sources of truth: `qdrant.request()` for internal Qdrant calls;
`access.request_qdrant_allow` / `request_memory_allow` for grants;
`activity.data_rev()` for refresh; `ingest.ingest()` for vector writes.

## Invariants & traps

- **Proxy-only, and internal calls re-enter the public proxy.** When the app
  is serving and the caller has auth, `qdrant.request()` POSTs to
  `/api/addons/qdrant/proxy` with the caller's headers (only for `/points`
  paths, honoring `track`) (`qdrant.py:267-304`). Do NOT add a second
  tracker; direct `:6333` calls are untracked.
- **Writes bump `data_rev` and record touched ids.** `_do_proxy` records
  response ids, and on write ops bumps `data_rev` and records write-body ids
  (`addons_qdrant.py:584-598`). Visualizers auto-refresh on the change.
- **Memory is per person; there are no pools.** `src/memory_spaces.py` owns
  the rules: each person has their own brain (owner id = hash of the key),
  Qdrant collections (`<person>-assistant-farm`, `<person>-agent-<slug>`, the
  code index they registered) and vault space `<vault>/People/<person>/`
  (notes, diary, research, `Memory/` mirror, `Agents/<slug>/`). `_allow` /
  `request_memory_allow` return the caller's own collections, or `None` only
  for the management view (console or admin with the Unrestricted chip).
  Chat lanes (`_qdrant_lane_ok`) and "wipe my memory" use own collections
  even for admins. Old `memory_pools`/`memory`/`qdrant` grants are ignored.
- **Collection-scoped proxies only for scoped keys.** A non-admin key may
  only call paths whose first two segments are `collections/<name>`
  (`addons_qdrant.py:569-581`); lifecycle/config/create/delete are admin.
- **Dimension guard prevents silent corruption.** `ingest()` probes one
  vector for `dim`, then rejects a collection whose persisted
  `rag.collection_meta` dim or actual vector size differs
  (`ingest.py:311-332`). Keep both checks.
- **Ingest is capped and batched.** Default max 2000 chunks
  (`FARM_RAG_MAX_CHUNKS`) (`ingest.py:299-306`); upserts run in ≤256-point
  batches (`ingest.py:348-396`) with deterministic UUIDv5 point ids and
  pre-delete of the doc's old chunks (`ingest.py:336-343`).
- **Embedding timeouts are long by design.** Read timeout defaults 7200s
  (`FARM_RAG_EMBED_TIMEOUT`) with retries for cold-start 5xx
  (`ingest.py:104-115`, `:64-101`).
- **Obsidian is poll-based, never inotify.** The watcher runs only while
  Obsidian is running; `lastOpenFiles` = reads, `.md` mtime = writes; it
  bumps `data_rev` on change (`obsidian_watch.py:81-119`). inotify does not
  work on CIFS/SMB. Disable with `FARM_OBSIDIAN_WATCH_DISABLE=1`.
- **Visualizer reads are untracked.** `points3d`/`sample` pass `track=False`
  so the app's own projection scans don't light the brain
  (`addons_qdrant.py:449-498`). Cap is 20000 points; `viz.project` degrades
  gracefully without numpy (`viz.py:51-81`).
- **Obsidian has no farm proxy.** `notes3d` reads the vault directly and is
  gated by `request_memory_allow` for obsidian (`addons_graph.py:80-155`);
  graph config/install are admin.

## Recipes

### Add/modify a Qdrant proxy behavior
1. Edit `_do_proxy` in `routes/addons_qdrant.py`; keep grant checks before
   forwarding and tracking after.
2. Keep `track=False` for internal projection reads.
3. Test in `tests/test_qdrant_proxy.py`.

### Change ingest/chunking or the dim guard
1. Edit `ingest.py` (chunk_document, ingest, _existing_dim).
2. Never drop the meta-dim and actual-size checks; update
   `config.set_rag_collection_meta` only after a successful upsert.
3. Test end-to-end with a stubbed `qdrant.request`/`embed_texts`.

### Add a graph provider
1. Append an entry to `graph._PROVIDERS` (`graph.py:22-29`) with a `status`
   hook + `module`.
2. Add routes only if it needs management; most use `_mod(entry)`.
3. Update `docs/memory-addons.md`.

## Persistence / config / secrets

- Config: `config/farm_addons/addons.yaml` → `rag.qdrant` and `graph.obsidian` (git-ignored, 0600); collection meta in `rag.collection_meta`.
- Qdrant data: bind-mounted `storage_dir` (default `<data>/generated/qdrant/storage`); uninstall keeps it.
- Qdrant service API key: `rag.qdrant.api_key` (loopback only); clients use
  the farm proxy, not this key.
- Obsidian API key: `graph.obsidian.api_key` or read from the vault plugin
  data; REST is loopback-only.

## Verify

```bash
.venv/bin/python -m py_compile src/farm_addons/qdrant.py \
  src/farm_addons/ingest.py src/farm_addons/obsidian.py \
  src/farm_addons/obsidian_watch.py src/farm_addons/activity.py \
  src/routes/addons_qdrant.py src/routes/addons_graph.py
.venv/bin/python -m pytest tests/test_qdrant_addon.py \
  tests/test_qdrant_proxy.py tests/test_qdrant_proxy_client.py \
  tests/test_memory_spaces.py
```

## Sync obligations

Update `docs/memory-addons.md` and `docs/api.md`; update `farmctl` if
scriptable; update the sibling `../llama-rpc-farm-site`. See `AGENTS.md`.
