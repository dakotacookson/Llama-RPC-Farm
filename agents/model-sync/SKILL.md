---
name: model-sync
description: Opt-in model-file replication between machines via typed peer-agent file streams, storage_mode shared vs sync, and target-machine path resolution. Load when editing src/model_sync.py, routes/model_sync.py, routes/files.py, peer_agent/llama_peer_agent/files.py, or debugging model-copy/path mismatch.
area: backend/model-sync
files:
  - src/model_sync.py
  - src/routes/model_sync.py
  - src/routes/files.py
  - peer_agent/llama_peer_agent/files.py
  - src/path_resolver.py
  - config/stores.yaml
  - docs/model-loading.md
  - tests/test_model_sync.py
---

# Model sync — copying model files to the serving machine

Default mode is `storage_mode: shared`: every box reads the shared `store://`
mount. The opt-in `sync` mode lets a machine use its own `model_dir` (or
`model_sync.default_dir`) and copies a missing model from any machine that has
it to **the box that will run `llama-server`**. Copies always go through the
typed peer agent (`/files/read`, `/files/write_bin`), never a shell. The model
config keeps the portable `store://` alias in both modes.

## Ownership map

| File | Owns |
|---|---|
| `src/model_sync.py` | Storage-mode settings, per-target path resolution, file presence/copy orchestration, background jobs. |
| `src/routes/model_sync.py` | `/api/model-sync/status`, `/ensure`, `/jobs/{id}`. |
| `src/routes/files.py` | `/api/fs/browse` local/agent file explorer. |
| `peer_agent/llama_peer_agent/files.py` | Agent-side bounded read/write/stat/list; root confinement. |
| `src/path_resolver.py` | `store://` alias resolution (`resolve`, `resolve_for`, `resolve_local`). |
| `config/stores.yaml` | Alias → per-platform roots. |
| `docs/model-loading.md` | How models load (shared vs sync, deployment shapes). |

Single sources of truth: **`model_sync.resolve_model_path`** for the path a
target actually reads; **`model_sync.sync_config`** for the storage switch;
**`peer_agent files._path`** for agent root confinement.

## Invariants & traps

- **`storage_mode` is the switch, `model_sync.enabled` is legacy mirror.**
  `sync_config` reads `storage_mode` first, falling back to `enabled`
  (`src/model_sync.py:56-70`). In `shared`, per-machine `model_dir` is ignored
  on purpose (`effective_model_dir`, `src/model_sync.py:172-183`) so flipping
  back always returns to the store.
- **Launch paths must use `model_sync.resolve_model_path`.** It applies the
  target machine's `model_dir` / expanded default dir only in `sync`, then falls
  back to `path_resolver.resolve_for` (`src/model_sync.py:194-206`). A raw
  `path_resolver.resolve_for` at a launch site disagrees with the copy job.
- **The copy target is the machine running llama-server**, decided by
  `swap_manager.deployment_launch_mode` (`target_machine`,
  `src/model_sync.py:290-313`) — not every server in the `servers` list.
- **Only the main model GGUF is replicated.** Companion files (mmproj
  projectors, MTP/draft heads) are not copied; keep them on the shared store or
  copy manually (`docs/configuration.md:85-87`). Do not silently start copying
  companions without updating every deployment path.
- **`~` / `%USERPROFILE%` expand on the TARGET.** `_expand_dir`
  (`src/model_sync.py:140-169`) uses the peer agent's reported home; never
  expand with the master's home.
- **Copies stream both ways and relay peer→peer.** `copy_between`
  (`src/model_sync.py:449-462`) picks local/remote source and destination; the
  agent write is `file_write_stream`, read is `file_read_stream`
  (`src/agent_client.py:379-440`).
- **Agent file access is root-confined.** `files._path` resolves and rejects any
  path not under home + `model_roots` + `file_roots` (`peer_agent/llama_peer_agent/files.py:19-48`).
  No shell, no glob, no symlink escape. Keep this invariant when adding an
  endpoint.
- **Ensure-all jobs coalesce.** `start_job(model_id=None)` returns the existing
  running all-job instead of starting a second (`src/model_sync.py:598-619`);
  per-model jobs can run alongside. Jobs are in-memory and logged (last 400
  lines, status keeps 200).
- **A source can be the same machine's alternate layout.** `_source_for` tries
  the target's other candidate path first, then master/peers
  (`src/model_sync.py:466-486`), so a box that is mid-migration can copy from its
  own shared mount.
- **Source roots outside home must be allowlisted on the peer.** Add them to
  the agent's `PEER_AGENT_MODEL_ROOTS` / `PEER_AGENT_FILE_ROOTS`
  (`docs/configuration.md:89-94`); the master can always read its own mounts.

## Recipes

### Add a new storage placement behavior

1. Change `sync_config` / `effective_model_dir` / `resolve_model_path` together
   in `src/model_sync.py`; keep the `shared` path returning the store root.
2. Audit every launch site that resolves a model path and route it through
   `resolve_model_path`.
3. Update `docs/configuration.md` and `docs/model-loading.md`.
4. Tests: `tests/test_model_sync.py` (path resolution + copy plans).

### Add an agent file endpoint

1. Add the handler in `peer_agent/llama_peer_agent/files.py` using `_path(...)`
   for confinement and streaming for large bodies.
2. Add a typed client wrapper in `src/agent_client.py`; never build a shell
   command.
3. Add a route in `src/routes/files.py` or `model_sync.py` if user-facing.
4. Test round-trip + a path-escape rejection in `tests/test_model_sync.py`.

### Trigger a sync

- API: `POST /api/model-sync/ensure` with optional `{model_id}`; poll
  `GET /api/model-sync/jobs/{job_id}`. Turning `storage_mode: sync` on via
  Settings starts an ensure-all job automatically (`src/routes/settings.py:307-313`).

### Delete a model file

- Use `/api/models/{id}/file` (store-confined); do not unlink arbitrary paths —
  the route resolves via `path_resolver.resolve_local` and validates the store
  root (`src/routes/models.py:730-760`).

## Persistence / config / secrets

State: `config/settings.yaml` (`storage_mode`, `model_sync.{enabled,default_dir}`),
per-machine `model_dir`, `config/stores.yaml`. Copy jobs are in-memory only.
Agent tokens for file endpoints come from the vault via `agent_client`; the
sidecar `swap-secrets.env` is host-side generated output. No secrets are part of
model files or paths.

## Verify

```bash
.venv/bin/python -m py_compile src/model_sync.py src/routes/model_sync.py src/routes/files.py peer_agent/llama_peer_agent/files.py src/path_resolver.py
.venv/bin/python -m pytest tests/test_model_sync.py tests/test_peer_agent.py
```

## Sync obligations

Update `docs/configuration.md` (storage model), `docs/model-loading.md`,
`docs/api.md`, `farmctl` if scriptable, and the sibling public site per
`AGENTS.md`.
