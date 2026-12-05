# Skills addons: one catalog, scoped per key

Agent Skills are folders containing a `SKILL.md` plus optional `references/`,
`scripts/`, and `assets/`, per the Agent Skills spec:

```text
<slug>/
  SKILL.md
  references/...
  scripts/...
```

Farm Addons keeps one central skills store on the farm box and serves it to
clients as a catalog, or as a single zip to sync locally. Access is scoped per
farm access key. Manage the store in **Addons → Skills**.

A built-in, read-only guide (`farm-skills-api`) teaches connected agents how to
upload, import, create, edit, and delete their own skills and prompts. It is
always present and cannot be deleted.

## Where skills live

Resolution order:

1. `FARM_ADDONS_SKILLS_DIR` environment variable
2. Settings → `skills_dir`
3. default `.skills` in the farm data directory

The store is git-ignored by default. A dedicated skills repo elsewhere (for
example on a NAS) is used for snapshots; the farm never auto-commits into the
application repo.

## Install and manage

The Skills tab can:

- search the SkillMD catalog (and `skills.sh` as a fallback),
- install from a URL — a zip, a GitHub repo, or a raw `SKILL.md`,
- upload a zip,
- import an existing desktop folder/file through the agent (`skill_import`),
- import a local directory,
- create a skill by hand (name, description, body, license),
- edit or delete an installed skill,
- export everything (or just the key's allowed subset) as one zip.

A full index is built from the registry sitemaps into a local SQLite database
(`config/farm_addons/skills_index.db`) so the UI can paginate and search the
whole catalog without shipping it all to the browser.

## Catalog format

```http
GET /skills
Authorization: Bearer <farm-key>
```

```json
{
  "skills": [
    {"name": "my-skill", "version": "1.2.0",
     "files": ["SKILL.md", "references/notes.md"]}
  ]
}
```

Each skill's files are listed relative to its skill directory. Clients fetch
`<base>/<name>/SKILL.md`, which must exist for the skill to be listed.

## Per-key scoping

An access key may carry a `skills` list:

| Value | Meaning |
|---|---|
| absent / `null` | all shared/global skills + the key's own uploads |
| `[]` | the key's own uploads only |
| `["thermo-nuclear-code-quality-review"]` | those slugs + the key's own uploads |

Admin-installed skills have no owner and are shared. Skills uploaded through a
user's key are **private to that key** until an admin grants them explicitly.
Admins (and first-run with no keys) see everything. The built-in
`farm-skills-api` guide is always visible. A missing or invalid key returns
`401` unless the farm is in first-run mode. The manifest, individual files, and
`export.zip` all apply the same scope.

## URL authentication for headerless clients

OpenCode does not send an `Authorization` header for a remote skills catalog.
The farm therefore also serves the catalog under a derived token in the path:

```text
http://<farm>:8198/skills/k/<derived-token>
http://<farm>:8198/skills/k/<derived-token>/index.json
http://<farm>:8198/skills/k/<derived-token>/<slug>/SKILL.md
http://<farm>:8198/skills/k/<derived-token>/export.zip
```

This is the plain-HTTP addon surface (no CA/TLS); the dashboard/management API
stays on HTTPS `8199`. Admins can disable it in Settings → Defaults.

The derived token is:

```text
HMAC-SHA256(settings.skills_token_secret, "skills:" + <access-key>)[:32]
```

It is stable for a key, cannot be reversed into the key, and is safe to place
in a URL. **Raw API keys in the URL are rejected.** Obtain the scoped base from
`GET /api/addons/skills` (`skills_plain_scoped_url`), or build it with the farm UI.
Do not log or share the derived token: anyone holding it can fetch that key's
allowed skills.

`skills_token_secret` is generated in `config/settings.yaml`; treat it as a
secret and do not publish it.

## User uploads (private skills)

Any valid access key can create or upload skills. Uploads are owned by that
key; other users do not see them unless an admin adds the slug to their
`skills` grant. Admins can see and manage everything.

```bash
# upload a folder zipped as my-skill.zip (max 25 MiB)
curl -fsS -X POST \
  -H "Authorization: Bearer $FARM_KEY" \
  --data-binary @my-skill.zip \
  https://aibox1:8199/api/addons/skills/upload

# or create one from JSON
curl -fsS -X POST \
  -H "Authorization: Bearer $FARM_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"my-skill","description":"What it does","body":"## When to use\n..."}' \
  https://aibox1:8199/api/addons/skills
```

Import/upload is cross-platform: Windows-created zips using backslash entry
names are normalized, CRLF/BOM input is accepted, and hand-written frontmatter
that is not strict YAML falls back to simple `name`/`description` parsing.
Descriptions have no length cap beyond the 25 MiB upload limit. Prompt files use
the same import path and the `prompt_import` tool.

Owners can replace or delete their own skills with `PUT` / `DELETE
/api/addons/skills/{slug}`. You cannot overwrite a shared skill or another
user's private skill. Installing from a server-side URL or local path
(`/api/addons/skills/install`) remains admin-only; user uploads use the zip
endpoint.

Ownership is stored in `config/farm_addons/skills_owners.yaml` (git-ignored,
mode `0600`) as a slug -> key-fingerprint mapping. Raw keys are never stored.

## Built-in guide: `farm-skills-api`

The farm ships a read-only skill that documents this API. It is rendered per
request with:

- the management URL on HTTPS `8199` and the plain addon URL on `8198`
  (override host with `FARM_PUBLIC_URL`),
- the caller's own access key.

Different keys therefore see the same guide with their own URL and key filled
in. It cannot be edited or deleted (`403`), and it is included in manifests and
exports. Treat a downloaded copy as sensitive: it contains the key.

## Connect a client

### OpenCode (recommended: local sync)

Header auth is not available for OpenCode's remote skills, so sync the catalog
into the local skills directory:

```bash
curl -fsSL \
  -H "Authorization: Bearer $FARM_KEY" \
  http://aibox1:8198/skills/export.zip \
  -o /tmp/farm-skills.zip
unzip -o /tmp/farm-skills.zip -d ~/.config/opencode/skills
```

This avoids storing any token in client config, and re-running it picks up new
skills.

### Remote catalog

If the client supports a remote catalog URL, point it at the scoped base:

```text
http://aibox1:8198/skills/k/<derived-token>
```

Header-capable clients can instead use `http://aibox1:8198/skills` with
`Authorization: Bearer <farm-key>`.

## Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/skills` | header/cookie | manifest |
| GET | `/skills/index.json` | header/cookie | manifest alias |
| GET | `/skills/<path>` | header/cookie | raw skill file |
| GET | `/skills/export.zip` | header/cookie | scoped zip |
| GET | `/skills/k/<token>` | derived token | manifest |
| GET | `/skills/k/<token>/export.zip` | derived token | scoped zip |
| GET | `/skills/k/<token>/<path>` | derived token | raw skill file |
| GET | `/.well-known/skills` | header/cookie | well-known manifest alias |
| GET | `/api/addons/skills` | farm key | installed skills + `skills_plain_scoped_url` |
| GET | `/api/addons/skills/export.zip` | farm key | scoped zip |
| POST | `/api/addons/skills` | farm key | create private skill |
| POST | `/api/addons/skills/install` | admin | install from URL or path |
| POST | `/api/addons/skills/upload` | farm key | upload zip |
| PUT/DELETE | `/api/addons/skills/{slug}` | owner/admin | edit / delete |
| GET | `/api/addons/skills/catalog` | farm key | registry catalog |
| GET | `/api/addons/skills/index` | farm key | full local index (paged) |
| POST | `/api/addons/skills/index/build` | admin | build/refresh the index |

## Security

- Prefer header auth; use derived-token URLs only where headers are impossible.
- Skill folders can contain executable scripts. Review third-party skills
  before running them, and keep the store on trusted storage.
- Export zips are filtered by the caller's `skills` allowlist.
- Put the farm behind TLS (reverse proxy) if skills leave the LAN/VPN.

## Troubleshooting

- **401**: missing/invalid key, or a URL token that is not the derived token.
- **403 on edit/delete**: the skill is built-in, shared, or owned by another
  key. Admins can manage shared skills; owners can manage their own.
- **Skill missing**: not installed, missing `SKILL.md`, or excluded by the
  key's `skills` list and not owned by that key.
- **Upload rejected**: zip exceeds 25 MiB or tries to overwrite a shared or
  another user's skill.
- **Empty catalog**: no directories with a valid `SKILL.md` in the store; check
  `skills_dir` in Settings.
- **Client sees stale skills**: re-run the export/sync, or restart the client.
- **Index incomplete**: build/refresh it from the Skills tab; the sitemap index
  is large and is streamed into SQLite.

## Learned skill candidates

Successful board episodes are scanned automatically (hourly, throttled) and
staged as candidates in **Farm Addons → Skills → Learned skill candidates**.
**Promote** installs through the structural gate (plus the optional model-scored
rubric review when a model target resolves); **Dismiss** closes a candidate
without installing it. Scans never install anything on their own. See
`docs/memory-brain.md`.
