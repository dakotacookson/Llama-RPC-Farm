---
name: addons-core
description: Farm Addons config/scoping/compatibility/backup core — the YAML store, per-key MCP grants, OS/arch capability matrix, and per-key backup/restore. Load when changing Addons config loading/saving, secret encryption, grant parsing, the compatibility matrix, or backup.zip/restore.
area: farm-addons
files:
  - src/farm_addons/config.py
  - src/farm_addons/scoping.py
  - src/farm_addons/compat.py
  - src/farm_addons/backup.py
  - src/farm_addons/__init__.py
  - src/routes/addons_status.py
  - config/farm_addons/addons.yaml
  - docs/addons-compatibility.md
  - tests/test_addon_compat.py
  - tests/test_addons_hardening.py
  - tests/test_addons_clients.py
---

# Addons core — config, scoping, compatibility, backup

## What it is

Mental model: `config.py` is the single read/write layer over one YAML
document (`addons.yaml`). Everything else (MCP manager, skills, memory,
terminal) reads/writes through it. `scoping.py` answers "may this request
reach this MCP server/tool?" by reading auth contextvars. `compat.py` is a
pure function of host OS/arch/Docker. `backup.py` builds/restores a key-scoped
zip. Routes in `addons_status.py` expose status, compatibility, client
snippets, the generated SKILL.md, and backup.

## Ownership map

| File | Owns |
|---|---|
| `src/farm_addons/config.py` | `config_dir/config_path`, defaults, `load()`/`save()`, secret `encrypt_secret`/`decrypt_secret`, server CRUD (`servers`, `get_server`, `save_server`, `delete_server`), `public_server`/`server_env`, MCP policy getters, RAG collection meta |
| `src/farm_addons/scoping.py` | `allowed_server_ids`, `tool_allowed`, `destructive_allowed` |
| `src/farm_addons/compat.py` | `matrix()` (per-addon platform/arch/Docker gating) |
| `src/farm_addons/backup.py` | `build(request)` / `restore(request, …)` per-key zip |
| `src/farm_addons/__init__.py` | `startup()`/`shutdown()` ordering (manager → asgi → obsidian watcher) |
| `src/routes/addons_status.py` | `/api/addons/{status,compatibility,endpoint,skill-md,clients,backup.zip,backup/restore}` |
| `config/farm_addons/addons.yaml` | runtime state (git-ignored, 0600) |
| `docs/addons-compatibility.md` | user-facing compatibility table |

Single sources of truth: `config.py` `defaults()` for the config schema;
`public_server()` for API-safe server views (never echo `env_enc`).
`config.servers()` is the only server list; all callers must use it.

## Invariants & traps

- **State file is private.** `config_dir()` honors `FARM_ADDONS_CONFIG_DIR`
  else `<data_dir>/config/farm_addons` (`config.py:26`). `ensure_layout()`
  and `save()` call `settings_persister.ensure_private` (0600)
  (`config.py:242`, `config.py:307`). Writes are comment-preserving via
  `dump_yaml_preserving`. Do not bypass `load()/save()`.
- **Secrets are Fernet `enc:` strings, never plaintext.** `encrypt_secret`
  prefixes `enc:`; `decrypt_secret` tolerates both (`config.py:318-331`).
  `public_server()` strips `env_enc` and returns only `env_keys`/`env_set`
  (`config.py:371`); `server_env()` decrypts for spawn only (`config.py:384`).
  Never log or return decrypted values.
- **Scoping reads the request contextvar, not a parameter.**
  `allowed_server_ids()` calls `access.mcp_allow()`; `None` means all
  (console/legacy) (`scoping.py:4-15`). `tool_allowed` denies win over
  allows; an absent allow-list permits every tool under an allowed server
  (`scoping.py:30-46`). `destructive_allowed()` defaults to True when there
  is no identity (`scoping.py:49`).
- **Compatibility is conservative and Docker-probed.** `matrix()` calls
  `runtimes.host_os`, `_arch`, `_docker`; terminals reject ARM even with
  Docker; Obsidian is `manual`; agent-terminal is POSIX-only
  (`compat.py:36-98`). `_docker()` runs `docker info` with a 10s timeout.
- **Backup is key-scoped, restore is conservative.** `build()` limits skills
  via `skills.scope_for_record`, memory via `access.request_qdrant_allow`,
  and includes `addons.yaml` only for admins (`backup.py:69-116`). Restore
  imports skills under caller ownership and re-upserts memory only when
  `restore_memory=True`; config restore requires admin
  (`backup.py:138-201`).
- **Route admin gate is the key's flag, not visibility.** `_require_admin()`
  uses `access.is_admin(None) or access.first_run()`, deliberately NOT
  `gate_open()` (`addons_status.py:14-20`).
- `__init__.py` starts manager before asgi and catches obsidian-watcher
  failures so a bad vault never blocks startup (`__init__.py:8-16`).

## Recipes

### Add or change a config default / section
1. Edit `defaults()` (`config.py:164-230`); nested defaults are filled by
   `_fill_defaults()` (`config.py:260-292`) — add list/dict guards there if
   the value must survive malformed YAML.
2. If it is secret, store via `encrypt_secret()` and expose only an
   `*_set`/`env_keys` flag in routes.
3. Add a test under `tests/` that loads/saves through a temp
   `FARM_ADDONS_CONFIG_DIR`.

### Change per-key scoping
1. Add/adjust the grant accessor in `scoping.py` (delegate to `access`).
2. Update `manager.connections_allowed()` / `aggregator` call sites only if
   the grant shape changes; keep `None` = unrestricted.
3. Cover in `tests/test_addons_hardening.py`.

### Add an addon to the compatibility matrix
1. Append an entry in `compat.py:matrix()` with `id, name, mode, supported,
   platforms, reason`.
2. Update `docs/addons-compatibility.md`.
3. Add assertions in `tests/test_addon_compat.py`.

### Remove an addon / server field
1. Drop it from `defaults()` and any getters in `config.py`.
2. Grep the whole `src/` for the key; fix readers before deleting the field.
3. Keep `public_server()` safe — never re-introduce a raw secret field.

## Persistence / config / secrets

- Runtime state: `config/farm_addons/addons.yaml` (git-ignored, 0600),
  overridable by `FARM_ADDONS_CONFIG_DIR`.
- Settings path for `skills_dir`: `FARM_SETTINGS_FILE` else
  `<data>/config/settings.yaml` (`config.py:54`).
- Secrets: server env in `addons.yaml` as `enc:` (Fernet via
  `secrets_vault`); never write plaintext to YAML, scripts, logs, or API
  responses. The maintainer-local `addons.yaml` may hold real values — do
  not copy them into tracked files or docs.

## Verify

```bash
.venv/bin/python -m py_compile src/farm_addons/config.py \
  src/farm_addons/scoping.py src/farm_addons/compat.py \
  src/farm_addons/backup.py src/routes/addons_status.py
.venv/bin/python -m pytest tests/test_addon_compat.py \
  tests/test_addons_hardening.py tests/test_addons_clients.py
```

## Sync obligations

If behavior/endpoints/compatibility change: update
`docs/addons-compatibility.md` (and `docs/mcp-addons.md` where relevant),
`farmctl addons --compatibility` if scriptable, and the sibling
`../llama-rpc-farm-site`. See `AGENTS.md` ("CLI, docs, and public-site sync").
