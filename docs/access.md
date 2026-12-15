# Users, API keys, and clients

Every client identifies with a farm API key — there is nothing else to set
up. Create one key per person or device in the UI (Settings → Access keys).
Each key gets a **model allowlist**, so your kid's PC shows only the fast
4B, your coding box shows the coder models, and an admin key sees
everything. Keys are also how usage is attributed per user in the dashboard.

![Access keys: per-key model grants, admin/user level, strict/unrestricted views](img/access-keys-2026b.png)

## Connect a client

The app’s **Connect** tab generates copyable configs for these clients,
auto-fills the key for the logged-in identity, lets you switch the target
model from a dropdown, and can run an endpoint test. Snippets are
type-aware: vision models count as both chat and vision, audio uses the
chat endpoint with `input_audio`, embeddings use `/v1/embeddings`, and
TypeSafe decision models use `/v1/systemone`. Chat clients stay visible for
every model but are marked **not applicable** when they cannot target that
model type. The reference configs are below.

Point any OpenAI- or Anthropic-compatible client at the gateway (`:8090`)
or llama-swap directly (`:8080`):

```
baseURL: http://<master-ip>:8090/v1     # or http://<master-ip>:8080/v1
apiKey:  <an access key from the Access settings>
```

Clients send the key as a normal auth header — same style as OpenAI:

```bash
curl http://<master-ip>:8090/v1/chat/completions \
  -H "Authorization: Bearer sk-farm-XXXX" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "my-model-128k",
    "messages": [{"role": "user", "content": "hi"}],
    "stream": true
  }'
```

`X-Api-Key: sk-...` works identically; `Authorization: Bearer` is what
every OpenAI-compatible tool already sends, so most of the time you only
ever paste the key once. The master (or any trusted IP) can skip the key
entirely. List what a key can see:

### Anthropic Messages API

The same gateway speaks the Anthropic Messages API, with the same access
keys, model grants, and usage attribution:

```bash
curl http://<master-ip>:8090/v1/messages \
  -H "x-api-key: sk-farm-XXXX" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "my-model-128k",
    "max_tokens": 512,
    "messages": [{"role": "user", "content": "hi"}]
  }'
```

`/v1/messages/count_tokens` is model-gated too. For a Claude-style client:

```bash
export ANTHROPIC_BASE_URL=http://<master-ip>:8090
export ANTHROPIC_AUTH_TOKEN=sk-farm-XXXX
export ANTHROPIC_MODEL=my-model-128k
```

Both `x-api-key` and `Authorization: Bearer` are accepted. The gateway
forwards the Anthropic SSE stream verbatim and records exact
`input_tokens`/`output_tokens` usage.

#### Claude Code

Claude Code reads its settings at startup; put the farm in
`~/.claude/settings.json` (Windows: `%USERPROFILE%\.claude\settings.json`)
and restart it:

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://<master-ip>:8090",
    "ANTHROPIC_AUTH_TOKEN": "sk-farm-XXXX",
    "ANTHROPIC_MODEL": "my-model-128k",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "my-model-128k",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "my-model-128k",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "my-model-128k",
    "CLAUDE_CODE_SUBAGENT_MODEL": "my-model-128k"
  }
}
```

- **No `/v1` on the base URL.** Claude Code appends `/v1/messages` itself.
  OpenAI-style clients (opencode, the companion app) are the opposite: their
  base URL ends in `/v1`.
- **Map every model alias.** Claude Code sends its own model names for
  background work (`claude-haiku-…`) and for `/model` choices. A name the
  key is not granted gets `404 not_found_error`, which Claude Code shows as
  "the model may not exist or you may not have access to it".
- **Use the farm model name exactly**, case included.
- The first request after a model has been idle loads it; large models from
  a NAS can take a minute or two.

What the gateway smooths over for newer Claude Code builds, so stock
llama.cpp chat templates accept the request:

- **Effort level.** Claude Code sends `output_config.effort` (for example
  `high`) on every request; llama-server passes it to the chat template, and
  some templates accept only a subset (`supported levels: low, medium,
  xhigh`) and answer 400. The gateway resends once with the nearest
  supported level (ties go up, so `high` becomes `xhigh`) and remembers the
  choice per model. `reasoning_effort` and `reasoning.effort` are handled the
  same way.
- **Mid-conversation system messages.** Claude Code can put
  `{"role": "system"}` entries inside `messages`; Qwen-style templates raise
  "System message must be at the beginning". The gateway folds each one into
  the user turn before it, leaving the top-level `system` prompt (and the
  cached prompt prefix) untouched.
- **Model lookup.** `GET /v1/models/{id}` is answered from the caller's
  filtered model list (llama-swap only serves the list); models the key is
  not granted get 404.

Known gap: the Cascade engine (`llama-cascade-server`) does not implement
`/v1/messages` yet, so Anthropic-protocol clients get 404 on Cascade-backed
models. Use a stock llama.cpp model for Claude Code, or an OpenAI-protocol
client for Cascade models.

#### HTTPS over Tailscale

The gateway serves plain HTTP. On a tailnet, `tailscale serve` puts a real
HTTPS address (Let's Encrypt certificate) in front of it without touching
the farm. Enable HTTPS certificates for the tailnet in the Tailscale admin
console (DNS → HTTPS Certificates, with MagicDNS on), then on the master:

```bash
tailscale serve --bg --https=443 http://localhost:8090
tailscale serve status          # https://<host>.<tailnet>.ts.net -> :8090
tailscale serve --https=443 off # undo
```

Clients then use `https://<host>.<tailnet>.ts.net` (no port; add `/v1` for
OpenAI-style clients). Access keys are still enforced: requests arrive from
`127.0.0.1` but carry no implicit trust. The address is tailnet-only (this
is `serve`, not `funnel`). If your tailnet policy limits which ports a user
or shared device may reach, allow `tcp:443` on the master for them. A
client that sends `https://` to `:8090` gets a dropped connection
(.NET/PowerShell: "the underlying connection was closed"); the farm log
shows `Invalid HTTP request received`.

```bash
curl http://<master-ip>:8090/v1/models -H "Authorization: Bearer sk-farm-XXXX"
```

Example opencode config:

```json
"provider": {
  "llamaswap": {
    "npm": "@ai-sdk/openai-compatible",
    "options": { "baseURL": "http://127.0.0.1:8090/v1", "apiKey": "<key>",
                 "timeout": 1800000, "headerTimeout": 300000,
                 "chunkTimeout": 600000 }
  }
}
```

Use generous read/chunk timeouts — local models on large contexts can sit
minutes between streamed chunks (prefill, RPC backends, memory pressure).

## What a key controls

| Field | Effect |
|---|---|
| `name` | Label only; used for usage attribution |
| `models` | **Exact grants**: `mid` (base model) or `mid--variant`. A bare mid grants only the base entry, not its variants |
| `admin` | Opens control surfaces (Access tab and admin APIs) |
| `admin_unrestricted` / `unrestricted` | When off, an admin keeps control surfaces but their **model visibility stays scoped** to the key's grants |
| `skills` | All skills (absent) or exact skill slugs |
| `plugins` | All desktop plugins (absent) or exact farm plugin IDs |
| `mcp_servers` / `mcp_tools` | MCP server/tool allowlists; `null` = all |
| `memory_pools` | `["*"]` or exact `provider:name` pools |
| `limits` | Optional `{day, week, month}` generation-request caps; missing or `0` = unlimited |
| `ui` | Per-key theme state |

Rules:

- No keys configured at all ⇒ the bootstrap window is open (pre-Access farm
  state) so the first admin / quickstart can run.
- Once any key exists the control plane is **default-deny**: every `/api` and
  `/ws` request needs an access key or a web-login session cookie, **including
  from loopback**. Unauthenticated requests get `401`.
- Unknown or invalid key once keys exist ⇒ `401` at the gate; a valid but
  scoped key sees only its grants, and out-of-grant models 404 like they do
  not exist.
- A key with no `models:` list sees everything (unless it is an
  `admin_unrestricted: false` strict admin? — strict only affects admins).
- **Creator auto-grant:** when a restricted key creates a new model or a new
  `mid--variant` config, the new token is added to that key's own `models:`
  allowlist automatically, so it is already **ON** in Access (no admin step).
  Variants created by that key also appear in its Harness model pickers.
- `private: true` on a model hides it from every key-scoped request
  regardless of grant membership; scoping can only narrow.

The gateway enforces this **before** forwarding to llama-swap: it rewrites
`/v1/models` per caller and rejects generate requests for models the key is
not granted. It also records usage (exact llama.cpp `timings` when present,
estimated for streams) without ever seeing the raw token in the collector.

## Request limits

Each key can have optional daily, weekly, and monthly **generation-request**
limits:

```yaml
limits:
  day: 500
  week: 3000
  month: 10000
```

- Missing or `0` means unlimited; new/existing keys default to unlimited.
- The week starts Monday; windows use the farm host's local calendar.
- Counted paths are generation requests (`/v1/chat/completions`,
  `/v1/messages`, completions, embeddings, systemone, responses, audio,
  images). Model lists, status, and health checks are not counted.
- Exhausted limits return `429` with `Retry-After` and `X-RateLimit-*`
  headers. Anthropic clients get the Anthropic error shape.
- The User page shows used/limit and reset time for the signed-in identity.

## Where keys live

Access keys, views, and per-key UI state live in the per-install,
git-ignored `config/settings.yaml` (never in git). Access keys are
**plaintext in that file**, so the app keeps it owner-only (`0600`) and
tightens an existing loose file at startup. Agent tokens and the HF token
live only in the encrypted vault (see [secrets.md](secrets.md)).
Passwords for web logins are salted PBKDF2-SHA256 hashes (600k iterations;
older SHA-256 rows upgrade on the next successful login); the vault never sends
secrets to the browser, only `agent_token_set` / `hf_token_set` flags.

Web sessions (`farm_session` cookie, 30 days) are stored in the vault under a
SHA-256 of the session id, never the id itself. Each login also removes expired
sessions and entries written by older builds (which used the raw id, so those
browsers must sign in again).

Failed logins are throttled per client IP (`FARM_LOGIN_MAX_PER_IP`, default 20)
and per username (`FARM_LOGIN_MAX_PER_USER`, default 8) over a sliding window
(`FARM_LOGIN_WINDOW_SECONDS`, default 900). Over the limit, login returns
**429** with `Retry-After`, before the password is checked.

## First login

A fresh install has no default credentials. The UI opens **Create admin
account** (or `POST /api/auth/bootstrap`) and creates the first web login
plus its admin access key. Once any login or key exists, bootstrap is
restricted to an authenticated admin (unauthenticated callers get `401`).
Later logins and keys are managed from the app.

## Single sign-on

Admins can add **Sign in with Google / Microsoft / GitHub / Okta /
Authentik / Keycloak / any OIDC provider** under **Access → Single sign-on**.
It is optional and additive: password logins and keys keep working. Each SSO
user gets their own key in the access group you map them to. Setup, mapping
rules and provider notes: [sso.md](sso.md).

## LAN, VPN, or public API

- **LAN / Tailscale:** point clients at `http://<master-ip>:8090/v1` or
  `http://<tailscale-name>:8090/v1`. Keep the UI/API on a trusted network.
- **Public clients:** expose only HTTPS 443 through nginx to
  `127.0.0.1:8090`; see [public-api.md](public-api.md). Never forward raw
  `8090`, `8199`, `8198`, or RPC ports.
- The UI/API is login-gated even on loopback, but still keep it on a trusted
  network and bind/expose only what you need — never forward raw `8090`,
  `8199`, `8198`, or RPC ports.

API reference: [api.md](api.md). Setup walkthrough: [setup.md](setup.md).

## Memory pools (RAG + Graph)

Memory access is granted per key as a flat list of **pools**:

```yaml
memory_pools: ["*"]                                  # every pool
memory_pools: ["qdrant:hermes_md_docs", "obsidian:Obsidian"]  # specific
# absent/empty = no memory access (Memory tab hidden unless admin)
```

`GET /api/addons/memory/access` drives UI visibility. Legacy `memory` /
`qdrant` key fields are still read for compatibility. Admins/console see all;
provider install/config is admin-only.

## Skills URLs and tokens

A key also sees skills it uploaded itself (private by default); admins see
everything. See [skills-addons.md](skills-addons.md).

Skills are served at `/skills` (header auth: `Authorization: Bearer <key>`) and
under a scoped base `/skills/k/<derived-token>`. The derived token is
`HMAC-SHA256(settings.skills_token_secret, "skills:"+<key>)[:32]` — **not the
API key**. Raw API keys in the URL are **rejected**. Prefer the **header + local-sync** method: fetch `/skills/export.zip` with
`Authorization: Bearer <key>` and unzip into the client's skills folder — no
secret is saved. If a client needs a remote catalog URL, get the scoped URL
from `GET /api/addons/skills` (`skills_scoped_url`) — it carries a derived
token (not the API key); revoking the key invalidates it.

MCP and Memory client configs never put keys in URLs; they use `Authorization`
headers.


## Access groups

Groups are reusable **permission defaults** stored in `access_groups:` in
`settings.yaml`. A key lists groups with `groups: [family, developers]`.
Group grants fill fields the key has not set; once a key has an explicit value
(including an empty list), the key wins. The Access editor can copy the first
listed group's defaults onto a key so they can be edited individually. A new
key can also create an optional web login mapped to it, so the same action
creates the human account and the API/companion key.

Group fields include models, skills, prompts, plugins, MCP servers/tools,
memory pools, limits, terminal, assistant, addons, and catalogs. The Access tab
has a group-first list: keys are shown inside their groups, with Edit/Revoke,
and a dedicated paginated editor (Basics / Apps / Models / Tools / Memory).

```yaml
access_groups:
  family:
    name: Family
    models: ["qwen3-5-4b-q4-0"]
    skills: ["deep-research"]
    prompts: ["code-review"]
    memory_pools: ["qdrant:family-docs"]
    addons: ["skills", "prompts", "memory"]
    catalogs: ["skills"]
    assistant: true
```

## App and catalog gates

Two layers control whole surfaces:

```yaml
access_keys:
  sk-user:
    assistant: true                 # Harness tab + /api/assistant/*
    addons: [mcp, skills, prompts, plugins, memory, terminal]
    catalogs: [mcp, skills, prompts, plugins]
    surfaces: [tests, serve, logs, code_terminals, machines, groups]
```

- `assistant: false` hides the tab and blocks `/api/assistant/*`.
- `addons` controls the Farm Addons tabs/endpoints.
- `catalogs` is a **narrower** gate for registry/search/install endpoints.
  It only applies when the matching addon is allowed. A key can use installed
  Skills/Prompts/MCP/Plugins while being denied their catalogs.
- `surfaces` gates the operational tabs: `tests` (chat/vision/audio/
  embeddings/decision test tabs), `serve` (Launch/Serve Groups/Activity/
  Performance), `logs`, `code_terminals` (admin PTY, also admin-only),
  `machines`, and `groups`. Missing legacy fields mean all surfaces are enabled.
- Missing legacy fields mean all surfaces are enabled. New keys should set them
  explicitly.

## Admin-only changes (default-deny for writes)

A surface grant lets a non-admin key **use** that part of the farm; it never
makes the key an operator. After the surface check, `IpGateMiddleware` applies
`access.admin_denial_for_path`: a non-admin key may send `POST`/`PUT`/`PATCH`/
`DELETE` only to

- its own user routes: `/api/assistant/*`, `/api/addons/*` (each addon keeps
  its own admin checks), `/api/auth/*`, `/api/companion/pair*`,
  `/api/views/whoami`, UI state (`/api/accordion`, `/api/flow/layout`,
  `/api/themes/custom*`, `/api/onboarding/mark`) and the cached
  `/api/models/icons/resolve` lookup;
- the listed operations of a granted surface: `tests` (chat/vision/audio/
  embeddings/decision, model test), `serve` (launch/stop, swap load/evict/
  push/stop, serve groups, pin/swap-disable, stats interval),
  `code_terminals` (close a session), `groups` (create/edit/delete), and
  `machines` probes only (`/api/discover`, `/api/machines/probe`,
  `/detect-all`, `/agent-check`, `/{name}/detect`).

Every other write returns **403 "this action needs an admin access key"**,
including new routes by default. That covers restart, app/agent/engine
updates and installs, downloads, settings, `start-all`/`rpc/stop-all`,
`/api/swap/settings`, adding/editing/deleting machines, and agent-token
rotation (credential and trust operations stay admin-only even with the
`machines` surface). The file browser (`/api/fs/*`) is admin-only for reads
too, because it lists arbitrary directories on the master and peers.

## Prompt grants

`prompts: null | [slugs]` works like Skills. Non-admin keys always see shared
prompts plus their own private prompts; explicit grants add specific shared
prompts. Catalog install/search is separately gated by `catalogs: [prompts]`.
The hosted catalog is `/prompts` with a scoped path `/prompts/k/<token>`.

## Desktop plugin grants

The key editor now includes **Plugins this key may use** with **All plugins**
or **Selected only**. Grants are enforced in:

- `GET /api/addons/plugins/bundle` (companion sync)
- the Harness desktop plugin catalog
- plugin tools, commands, agents, and providers
- the installed-plugin fallback shown in Tools

Plugins are farm-managed and global; grants control which ones each key sees.

## Ollama Cloud keys are per identity

Ollama Cloud keys are stored per access-key identity, not farm-wide. Each key
gets its own model list and context lengths from Ollama. Cloud models are not
included in the general model grant grid; another key cannot use them even if
granted model access. The legacy farm-wide key is auto-migrated to the admin
identity on first use. The Cloud concurrency setting still reserves one slot
for the main chat; every concurrent request gets the model's full context.

## User page and pairing

The **User** page shows your identity, role, credentials, model access,
request limits, usage, and the companion pairing card.

- Credentials use a segmented switcher: **API key**, **URL**, or **URL + key**.
  Copy adapts to the selected form, so you can paste a bare key, a gateway base
  URL, or a ready-to-use pair into a client.
- The API key is shown only for a real per-user identity; console/non-admin
  sessions may not have a copy path.
- **Show pairing QR** creates a one-time code that expires in 5 minutes. The
  QR/deep link contains the farm HTTPS URL, pairing code, and TLS fingerprint;
  the companion exchanges it for the user key and pins the certificate.
- Pairing is login-only for the user. Self-signed farms use trust-on-first-use,
  then strict pinning. Other users cannot reuse the one-time code.

## Key editor modal

The key editor is a paginated modal: **Basics → Models → Tools → Memory**.
Selections are retained across steps and one **Save key** applies the whole
set. Destructive actions use the farm's in-app confirmation dialog; native
browser `confirm()` is not used.
