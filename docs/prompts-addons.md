# Prompts addon

Prompts are reusable, argument-aware prompt templates stored under the farm
config directory. They are separate from Skills: prompts expand into a chat
message; Skills are tool/context packages.

## Store and ownership

- Store: `config/farm_addons/prompts/` by default.
- Ownership: `config/farm_addons/prompt_owners.yaml` (mode `0600`).
- A prompt is a folder with `PROMPT.md` or a supported `.md`/`.txt` file.
- User-created prompts are private to that access key. Shared prompts have no
  owner. Admins see and manage everything.
- Existing private prompts are hidden from other non-admin keys unless an admin
  grants the slug.

## Create and import

From the Harness agent:

- `prompt_create` — create a private prompt (name, description, body, tags/model/agent)
- `prompt_update` / `prompt_delete` — owner-only lifecycle
- `prompt_import` — import an existing prompt file/folder from the desktop
  workspace byte-for-byte; do not reconstruct content

Imports accept Windows zip path separators, CRLF/BOM files, and hand-written
frontmatter that is not strict YAML. If import reports errors, relay them; do
not fall back to recreating the prompt.

## HTTP endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/addons/prompts` | farm key | scoped prompt list |
| POST | `/api/addons/prompts` | farm key | create private prompt |
| GET | `/api/addons/prompts/{slug}` | scoped | read prompt |
| PUT | `/api/addons/prompts/{slug}` | owner/admin | update |
| DELETE | `/api/addons/prompts/{slug}` | owner/admin | delete |
| POST | `/api/addons/prompts/upload` | farm key | upload zip of prompts |
| POST | `/api/addons/prompts/install` | farm key | install from URL/catalog id |
| GET | `/api/addons/prompts/export.zip` | farm key | scoped export |
| GET | `/api/addons/prompts/client-config` | farm key | client snippet + scoped catalog URL |
| GET | `/api/addons/prompts/catalog` | farm key | remote prompt catalog |

Clients fetch prompts over the plain addon surface at
`http://<farm>:8198/prompts` or the derived-token
`http://<farm>:8198/prompts/k/<token>` catalog. No CA/TLS is required; the
dashboard/management API stays on HTTPS `8199`. The same ownership scope
applies to lists, files, and exports. Admins can disable the plain listener in
Settings → Defaults.
