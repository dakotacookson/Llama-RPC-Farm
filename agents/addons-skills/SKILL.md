---
name: addons-skills
description: Farm Addons Skills — the per-key skills store, zip/URL/dir install with path safety, built-in read-only guide, catalog + SQLite index, HMAC URL tokens, and the scoped /skills host. Load when changing skill install/export, ownership, catalog paging/indexing, built-in skills, or skills URL auth.
area: farm-addons
files:
  - src/farm_addons/skills.py
  - src/farm_addons/skills_index.py
  - src/farm_addons/builtin_skills.py
  - src/routes/addons_skills.py
  - src/routes/skills_host.py
  - config/farm_addons/skills_owners.yaml
  - docs/skills-addons.md
  - tests/test_skills_host.py
  - tests/test_skills_tokens.py
  - tests/test_addons_skills.py
---

# Addons Skills — scoped skills store and catalog

## What it is

Mental model: a skill is a folder `<slug>/SKILL.md` (+ optional
`references/`, `scripts/`, `assets/`) under a single store
(`config.skills_store_dir()`). Ownership is tracked per key fingerprint in
`skills_owners.yaml`; unowned skills are shared. `routes/skills_host.py`
serves an OpenCode-compatible catalog (`/skills`, `/.well-known/skills`) with
header/cookie auth or an HMAC-derived URL token. `routes/addons_skills.py`
is the management API. `skills_index.py` builds a SQLite index from registry
sitemaps; `builtin_skills.py` renders an immutable guide per request.

## Ownership map

| File | Owns |
|---|---|
| `src/farm_addons/skills.py` | store dir, ownership (`owner_id`, `scope_for_record`), validate, create/save/delete, zip/URL/path install, export, registry search, partial catalog |
| `src/farm_addons/skills_index.py` | SQLite index build from sitemaps + paged query/categories/status |
| `src/farm_addons/builtin_skills.py` | read-only `farm-skills-api` template + per-request render |
| `src/routes/addons_skills.py` | `/api/addons/skills/*` (list, create, upload, install, catalog, index, CRUD) |
| `src/routes/skills_host.py` | `/skills*`, `/.well-known/skills*`, derived-token routes |
| `config/farm_addons/skills_owners.yaml` | slug → owner fingerprint (git-ignored, 0600) |
| `config/farm_addons/skills_index.db` | SQLite catalog index (git-ignored) |
| `docs/skills-addons.md` | user-facing guide |

Single sources of truth: `skills.scope_for_record()` for an identity's
effective allowlist; `skills.store_dir()` for the store; `builtin_skills`
for built-ins; `skills_index.query()` for the full catalog.

## Invariants & traps

- **Skill URLs use HMAC-derived tokens, never raw keys.** `derive()` is
  `HMAC-SHA256(secret, "skills:"+key)[:32]`; `_resolve_token()` accepts only
  a derived token and rejects a raw key (`skills_host.py:51-85`). The secret
  is `settings.skills_token_secret` (generated on demand) with a Fernet-key
  fallback (`skills_host.py:51-64`). Never put an access key in a URL.
- **Path traversal is blocked twice.** `skills._safe_extract` realpath-checks
  every zip member (`skills.py:312-318`); `install_url` catalog files reject
  absolute paths and `..` (`skills.py:405-413`); `skills_host._resolve`
  realpaths under the store and blocks `.git/.hg/.svn`
  (`skills_host.py:153-162`).
- **Built-ins are read-only.** `save_skill`, `install_single`,
  `install_zip_bytes`, and `create_skill` all refuse a builtin slug
  (`skills.py:260`, `skills.py:302`, `skills.py:351`); routes return 403
  (`addons_skills.py:248`, `:268`). Built-ins are served from code, not the
  store (`builtin_skills.py:1-7`), and always appear in manifests
  (`skills_host.py:146-149`).
- **Ownership guard.** `_guard` rejects overwriting shared skills or another
  user's private skill; `_claim` stamps the caller as owner
  (`addons_skills.py:38-63`). `scope_for_record` gives non-admins
  global + owned + builtin + explicit grants (`skills.py:124-138`).
- **Uploads are capped at 25 MiB** (`addons_skills.py:14`, enforced by both
  Content-Length and actual bytes at `:145-154`). Note: `create` and
  `upload` allow any valid key; `install` (server-side URL/path) is
  admin-only (`addons_skills.py:126-128`).
- **Manifest file paths are skill-relative.** OpenCode fetches
  `<base>/<name>/<file>` and needs the literal `SKILL.md` entry
  (`skills_host.py:132-141`). Keep paths relative to the skill dir.
- **Catalog paging is partial/resumable.** SkillMD caps ~1100 for search;
  `browse_all`/`iter_catalog` page with a 20k guard and persist partial
  progress to `skills_catalog.json.gz` (`skills.py:680-764`). The SQLite
  index build streams sitemaps and is resumable via `meta`
  (`skills_index.py:94-185`).
- **Export is scoped.** `export_zip(allowed=…)` filters slugs
  (`skills.py:503-522`); `skills_host._zip_bytes` applies the same scope and
  adds rendered built-ins (`skills_host.py:165-184`).
- **Snapshots never commit into the app repo.** `repo_root()` refuses the app
  data dir; only a dedicated skills repo elsewhere gets commits
  (`skills.py:140-168`).

## Recipes

### Add a built-in skill
1. Add a template + entry to `_BUILTINS` in `builtin_skills.py:117-125`.
2. Include `{{FARM_URL}}`/`{{FARM_KEY}}` placeholders; `render()` substitutes
   them (`builtin_skills.py:172-180`).
3. It is automatically listed in the manifest and export.

### Change install/validation rules
1. Edit `validate()`, `_NAME_RE`/`_SLUG_RE`, or the install functions in
   `skills.py`.
2. Keep every write path checking `is_builtin` and `_guard`.
3. Add/extend `tests/test_addons_skills.py`.

### Change scoped catalog endpoints
1. Edit `routes/skills_host.py`; keep `_respond` applying `allowed` for both
   header and derived-token routes.
2. Keep `_resolve` confinement and the `Cache-Control: no-store` +
   `Vary: Authorization` headers on rendered built-ins.
3. Add/extend `tests/test_skills_host.py` and `tests/test_skills_tokens.py`.

### Add a management endpoint
1. Add to `routes/addons_skills.py`; resolve the actor with `_actor(r)` and
   enforce ownership with `_guard`/`_claim`.
2. Never return raw store paths beyond `dir`/`repo` already exposed.

## Persistence / config / secrets

- Store resolution: `FARM_ADDONS_SKILLS_DIR` → Settings `skills_dir` →
  `<data>/.skills` (`config.py:146-154`).
- Ownership: `config/farm_addons/skills_owners.yaml` (0600, git-ignored),
  writes are atomic with mode 0600 (`skills.py:67-74`).
- Catalogs/index: `skills_catalog.json.gz`, `skills_index.db` under
  `config/farm_addons/`.
- `skills_token_secret` lives in `config/settings.yaml`; treat it as a
  secret. Downloaded built-in copies contain the caller's key.

## Verify

```bash
.venv/bin/python -m py_compile src/farm_addons/skills.py \
  src/farm_addons/skills_index.py src/farm_addons/builtin_skills.py \
  src/routes/addons_skills.py src/routes/skills_host.py
.venv/bin/python -m pytest tests/test_skills_host.py \
  tests/test_skills_tokens.py tests/test_addons_skills.py
```

## Sync obligations

Update `docs/skills-addons.md` and `docs/api.md` for endpoint changes; update
`farmctl` if scriptable; update the sibling `../llama-rpc-farm-site`. See
`AGENTS.md`.
