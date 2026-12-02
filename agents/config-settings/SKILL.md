---
name: config-settings
description: The YAML config layer — comment-preserving settings.yaml persistence, machine/group/model YAML stores, secret-field stripping, and stores.yaml aliases. Load when editing src/settings_store.py, settings_persister.py, config_loader.py, secret_fields.py, routes/settings.py, or any config/*.yaml and docs/configuration.md.
area: backend/config
files:
  - src/settings_store.py
  - src/settings_persister.py
  - src/config_loader.py
  - src/secret_fields.py
  - src/routes/settings.py
  - config/settings.yaml
  - config/stores.yaml
  - docs/configuration.md
---

# Config & settings — the YAML state layer

All runtime state is YAML under `data_dir()/config` (`config_loader.BASE_DIR`,
`src/config_loader.py:67-70`): `settings.yaml` (app settings, views, access
keys, limits), `machines.yaml`, `groups.yaml`, `models/*.yaml`,
`swap_groups.yaml`, `stores.yaml`. Two persistence rules coexist:
`settings.yaml` is **comment-preserving** (ruamel round-trip), while the other
collections are plain `yaml.safe_dump` CRUD. The running app holds parsed state
in memory, so external edits are invisible until restart.

## Ownership map

| File | Owns |
|---|---|
| `src/settings_persister.py` | The ONLY comment-preserving YAML load/dump pair; atomic tmp+replace, `0600` chmod, `ensure_private`. |
| `src/settings_store.py` | `SETTINGS_FILE` location, mtime/size cached comment-preserving load/save, view-name reverse lookup. |
| `src/config_loader.py` | `_YamlCollection` CRUD for machines/groups/models/swap_groups, model helpers, visibility gate, hardware sync. |
| `src/secret_fields.py` | Naming policy (`is_secret_key` / `strip_secret_keys`) shared by store, API, `farmctl`. |
| `src/routes/settings.py` | `GET/POST /api/settings` — merges over current file, routes HF token to the vault, engine-flip restart. |
| `config/settings.yaml` | Source of truth for settings/views/access keys (git-ignored, `0600`). |
| `config/stores.yaml` | `store://` alias → per-platform root map. |
| `docs/configuration.md` | Human reference for every config file. |

Single sources of truth: **`settings_persister`** for `settings.yaml` writes;
**`config_loader._YamlCollection._save`** (`src/config_loader.py:142`) for the
other collections; **`secret_fields`** for secret naming; **`config/stores.yaml`**
for `store://` roots (never hardcode a model path).

## Invariants & traps

- **Never write `settings.yaml` with plain `yaml.safe_dump`.** It wipes
  comments and commented-out keys. Use
  `_load_settings_yaml_preserving` + `_dump_settings_yaml_preserving`
  (`src/settings_store.py:38-56`, which delegate to
  `src/settings_persister.py:39-78`). Plain PyYAML is only the bare-install
  fallback.
- **POST /api/settings merges over the current file.** `current = _load_settings_yaml_preserving(...)`
  then `current.update(update)` (`src/routes/settings.py:210-247`), so unknown
  keys survive. Do not build the write dict from the request body alone.
- **HF token never lands in YAML.** It is popped and sent to
  `secrets_vault.set_hf_token` (`src/routes/settings.py:288-295`); responses
  only carry `hf_token_set` / `farm_agent_token_set`.
- **The settings cache keys on (path, mtime_ns, size).** `_SETTINGS_CACHE`
  (`src/settings_store.py:27-56`) means an external write with the same size
  and mtime granularity could be missed; use the API or restart, not a raw
  edit, while serving.
- **Two config copies exist.** `config/` is source of truth; the host's
  `~/.config/llama-swap/` (`%USERPROFILE%\.config\llama-swap\` on Windows) is
  generated output overwritten on every push (`docs/configuration.md:174-179`).
  Never hand-edit the pushed copy.
- **The non-settings collections use plain safe_dump** (`_YamlCollection._save`,
  `src/config_loader.py:142-147`), so machine/model/group comments are not
  preserved. Do not "fix" one collection by switching only its writer; keep
  `settings.yaml` on the persister and accept plain dumps elsewhere.
- **Secret fields are stripped at every boundary.** The machine store wraps
  reads/writes (`_read_safe_machine`, `_strip_machine_secret`,
  `src/config_loader.py:287-402`); route responses also strip. Keep new secret
  field names in `secret_fields._SECRET_NAMES` or ending in `_token`.
- **Engine is an enum.** A bad value is a 400/startup error, never a silent
  fallback (`cfg.validate_engine`, `src/config_loader.py:81`); the GET injects
  defaults (`src/routes/settings.py:53-56`).
- **`settings.yaml` is owner-only because access keys are plaintext.** Startup
  calls `settings_persister.ensure_private` (`src/app.py:347-349`); dumps chmod
  `0600` (`src/settings_persister.py:57-78`). Do not loosen.

## Recipes

### Add a new settings key

1. Add the field to `AppSettingsIn` and the merge/POST handling in
   `src/routes/settings.py`.
2. Add a default to `GET /api/settings` and, if needed, a schema line in
   `config_loader.inject_engine_defaults` / the active engine adapter.
3. Document it in `docs/configuration.md`.
4. Tests: extend `tests/test_settings_roundtrip.py` or
   `tests/test_settings_persister.py`.

### Add a new YAML collection

1. Define defaults and instantiate `_YamlCollection(path, key, defaults)` in
   `src/config_loader.py` next to `machines`/`groups`.
2. If it stores secrets, wrap reads/writes like the machine store and add the
   field names to `secret_fields`.
3. Put CRUD routes in the owning `src/routes/*.py`; never expose the file path
   directly to the browser.
4. Update `docs/configuration.md` and any `farmctl` wire test.

### Change a store alias

1. Edit `config/stores.yaml` (or use `path_resolver.save_store` from the setup
   flow). Keep one root per platform.
2. Never write absolute model paths into `config/models/*.yaml`; keep
   `store://<alias>/<file>`.

## Persistence / config / secrets

`config/settings.yaml`, `config/machines.yaml`, `config/groups.yaml`,
`config/models/*.yaml`, `config/swap_groups.yaml`, and `config/stores.yaml` are
per-install, git-ignored user data (examples/templates excepted). `settings.yaml`
holds plaintext access keys but **never** HF/agent tokens or passwords — those
live in `.env` via `secrets_vault`. `config/custom_themes.json`,
`flow_layout.json`, etc. are app-owned JSON, not YAML. `config/stores.yaml`
maps aliases; `path_resolver` is the only resolver.

## Verify

```bash
.venv/bin/python -m py_compile src/settings_store.py src/settings_persister.py src/config_loader.py src/secret_fields.py src/routes/settings.py
.venv/bin/python -m pytest tests/test_settings_persister.py tests/test_settings_roundtrip.py tests/test_machine_secrets.py
```

## Sync obligations

Update `docs/configuration.md`, `docs/api.md` for endpoint/field changes,
`farmctl` when scriptable, and the sibling public site per `AGENTS.md`.
