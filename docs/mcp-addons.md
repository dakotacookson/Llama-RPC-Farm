# MCP addons: one keyed endpoint for every server

Farm Addons hosts MCP servers on the farm box and aggregates every enabled
server behind one Streamable-HTTP endpoint:

```text
http://<farm>:8198/mcp
```

This is a **plain-HTTP addon surface** with no CA/TLS requirement, intended for
a trusted LAN or VPN. It exposes only `/mcp`, `/skills`, `/prompts`, and
`/agents`; the dashboard/control plane stays HTTPS on `8199`. Admins can turn
the plain listener off in **Settings → Defaults** (`addons_plain_http`).

The HTTPS endpoint `https://<farm>:8199/mcp` remains available for remote or
reverse-proxied clients that need encryption.

The endpoint authenticates with a farm access key. Upstream tools are exposed
as `<server>__<tool>`, so a client sees one MCP server instead of N per-server
commands. The control surface (install, start/stop, logs, tool list) lives in
the **Addons → MCP** tab.

## Why one endpoint

- One URL and one key per client, not one launch command per server.
- Per-key server grants: a key can be limited to specific namespaces.
- Registry search/install with runtime detection instead of hand-written
  `npx`/`uvx`/`docker` commands.
- Docker dependency provisioning (for servers that need a backing service),
  lifecycle control, logs, tool inspection, and update checks in one place.

## Requirements

- The farm UI/gateway is reachable from the client.
- A farm access key (`Authorization: Bearer <key>`).
- For **stdio** servers, the matching runtime must exist on the farm host:
  `npx` (npm/Node), `uvx` (uv), `pipx`, `docker`, `dnx` (.NET), or `mcpb`.
- For **remote** servers (Streamable HTTP/SSE), no local runtime is needed;
  the farm proxies to the upstream URL.
- Docker is only required when a server declares a Docker dependency.

The UI detects runtimes and marks a server unavailable when its runtime is
missing.

## Install a server

1. Open **Addons → MCP**.
2. Search the official MCP registry (or open a known server) and pick a
   package. The farm maps `npm`/`pypi`/`oci` packages to the appropriate
   runtime and records the pinned version.
3. Start it. Add any required environment variables in the server editor.
4. Optional: **validate** / **dry-run** before starting, then use **Tools** to
   confirm the upstream exposes what you expect.

Manual servers are also supported: choose a transport, then either a command +
args (stdio) or a URL (Streamable HTTP/SSE), plus environment variables.

Dependencies are declared per server and provisioned by the farm: Docker
image, container/host ports, env, volumes, health check, and env wiring. For
example, a SearXNG-backed MCP server gets its container started and its
`SEARXNG_URL` wired automatically.

State lives in `config/farm_addons/addons.yaml` (mode `0600`). Secret env
values are Fernet-encrypted and stored as `enc:` strings, never plaintext.

## Connect a client

Point local/LAN clients at `http://<farm>:8198/mcp` and send the farm key as a
Bearer header. No CA is needed. Remote/public clients should use HTTPS on
`8199` or a reverse proxy. OAuth is not used; clients use **Streamable HTTP**,
not the legacy SSE transport.

| Client | Config location |
|---|---|
| OpenCode (V2) | `opencode.jsonc` → `mcp.servers.farm-addons` |
| Cursor | MCP settings → `mcpServers.farm-addons` |
| Claude Code | `claude mcp add --transport http ... --header ...` |
| Codex | `~/.codex/config.toml` → `[mcp_servers.farm-addons]` |
| Hermes Agent | `~/.hermes/config.yaml` → `mcp_servers.farm-addons` |
| OpenClaw | `openclaw.json` |
| Gemini CLI | `~/.gemini/settings.json` |
| Cline / Roo Code | `mcpServers.farm-addons` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` |

The **Client Config** modal generates copy-paste snippets for all of these,
filled with the endpoint URL for the current request. The same snippets are
available from `GET /api/addons/clients`.

### HTTPS fallback / local CA

Only if you choose the HTTPS endpoint: import the farm CA
(`FARM_TLS_CA`, served at `/api/tls/ca.crt`) or point Node-based clients at it —
do not disable TLS verification:

```bash
export NODE_EXTRA_CA_CERTS="$HOME/.config/llama-farm/tls/ca.crt"
```

OpenCode reads `mcp.servers` in V2. If the server needs the classic handshake,
set `"protocol": "legacy"`; the farm also accepts the newer discovery probe.

Example (Cursor-style):

```json
{
  "mcpServers": {
    "farm-addons": {
      "url": "http://aibox1:8198/mcp",
      "headers": { "Authorization": "Bearer <farm-key>" }
    }
  }
}
```

## Per-key scoping

An access key may carry an `mcp_servers` list. The field controls which
hosted servers that key may see through `/mcp`:

| Value | Meaning |
|---|---|
| absent / `null` | legacy: all enabled servers |
| `[]` | no servers |
| `["searxng", "context7"]` | only those server ids/namespaces |

Admins (and first-run before any key exists) are unrestricted. Scoping is
enforced per request; the `addons_*` meta-tools and `tools/list` only reveal
servers the caller may use. Control-plane routes under
`/api/addons/mcp/*` are admin-only regardless of grants.

### Cloud harnesses (ACP)

ACP cloud harnesses receive the same farm `/mcp` endpoint. It exposes upstream
MCP tools/resources/prompts plus the native Harness tools mirrored as
`farm_<name>` (memory, board, chief, learning, brain, authoring, docs, FS/LSP/git,
terminal, plugins, todos) and `farm_ask_user` for structured questions.

Permissions: FS, terminal, plugin, and authoring tools call the same farm
permission gate and show their approval form in the Harness modal. Rejecting
returns a `[denied]` tool result.

Scoping caveat: ACP access is scoped by **key** grants (`mcp_servers` /
`mcp_tools`). The per-chat MCP selection is not yet applied to ACP sessions; a
cloud harness sees every upstream the key may use, not only the servers checked
for that chat.

### Tool-level grants

A key may also restrict **individual tools** with `mcp_tools` (deny wins):

```yaml
access_keys:
  sk-farm-abc:
    mcp_servers: ["searxng", "context7", "playwright"]
    mcp_tools:
      allow: ["searxng::*", "context7::resolve-library-id"]
      deny:  ["playwright::browser_evaluate"]
    mcp_destructive: false   # refuse tools marked destructiveHint
```

Patterns are `<server>::<tool>`, `<server>::*`, `*::<tool>`, `<tool>` or `*`.
A list form (`mcp_tools: [...]`) is treated as an allowlist. Tools the
upstream marks `destructiveHint` (or that match `mcp.destructive_tools`
patterns) are refused unless the key has `mcp_destructive: true` (default for
legacy keys). Denied calls return a structured MCP error (`isError: true`
with `{error: {code, message}}`), not fake success content.

## Security hardening

- **Sanitized environment.** Spawned stdio servers get a minimal base env
  (`PATH`, `HOME`, locale, temp, proxy vars) plus only their declared
  variables. The farm's own secrets (`FARM_SECRET_KEY`, `HF_TOKEN_ENC`,
  agent tokens, access keys) are **never** visible to server code. Add extra
  names via `mcp.env_allowlist` if a server needs them.
- **Opt-in sandbox.** Set `mcp.sandbox` to `auto`, `bwrap`, or `firejail`, or
  per-server `sandbox: bwrap`. The sandbox keeps the network (servers need
  it) but confines filesystem writes to `HOME` + `/tmp` over a read-only root.
- **Publisher allowlist + confirm.** `mcp.allowed_publishers` (prefix match on
  `registry_name`, e.g. `io.github.microsoft`) blocks other publishers;
  `mcp.require_confirm: true` makes registry installs require
  `confirmed: true` (HTTP 428 otherwise).

## Backup & restore (per key)

```http
GET  /api/addons/backup.zip            Authorization: Bearer <farm-key>
POST /api/addons/backup/restore?restore_memory=false&restore_config=false
```

The bundle is scoped to the calling key: `skills.zip` (only that key's
allowed skills), `memory/<collection>.jsonl` (only collections it may use),
and a `manifest.json`. Admins additionally get `addons.yaml` (secrets stay
Fernet-encrypted). Restore imports skills under the caller's ownership; memory
re-upsert and config restore are opt-in, and config restore is admin-only.

## Meta-tools

Every `/mcp` connection exposes three discovery tools before upstream tools:

| Tool | Purpose |
|---|---|
| `addons_list_servers` | servers you may use, with status and tool counts |
| `addons_list_tools` | every allowed upstream tool |
| `addons_search_tools` | substring search across allowed tool names/descriptions |

Upstream tools are namespaced `<namespace>__<tool>` so names cannot collide.

## Resources and prompts

The endpoint also forwards upstream **resources** and **prompts**, not just
tools, subject to the same per-key `mcp_servers` grants:

- **Resources** are listed with a synthetic URI
  `farm-resource://<namespace>/<base64url(original)>`; `resources/read` decodes
  it and forwards to the owning server's original URI. Text and blob contents
  are both supported.
- **Prompts** are listed as `<namespace>__<prompt>`; `prompts/get` strips the
  prefix and forwards the arguments to the upstream server.

Resource/prompt lists refresh with the 30 s health loop (and on reconnect).
Servers that don't implement them simply contribute nothing.

## Lifecycle and updates

The manager owns one long-lived session per upstream on a dedicated asyncio
loop; HTTP requests never open upstream sessions directly. Enabled servers
reconnect on startup, and a health loop checks them every 30 seconds.

The UI can start, stop, restart, show logs, list tools, and run updates.
Registry-installed servers get **notify-only** version checks (cached for an
hour); applying an update is explicit. Pinned versions are respected.

## Endpoint security

- Keep `/mcp` on a trusted LAN or VPN. Use a TLS reverse proxy for remote
  access; see [reverse-proxy.md](reverse-proxy.md).
- `allowed_hosts` and `allowed_origins` on the endpoint reject unexpected
  `Host`/`Origin` values (DNS-rebinding protection). Configure them in
  **Addons → MCP → Endpoint**.
- Never put access keys in URLs. The aggregated MCP endpoint uses the
  `Authorization` header.
- Server environment secrets are encrypted at rest; the YAML is mode `0600`.

## API quick reference

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/addons/status` | endpoint, runtimes, servers, connected/tool counts, pending updates |
| GET/PATCH | `/api/addons/endpoint` | read/update `allowed_hosts`, `allowed_origins` |
| GET | `/api/addons/clients` | generated client configs |
| GET/POST | `/api/addons/mcp/servers` | list / create servers |
| GET/PATCH/DELETE | `/api/addons/mcp/servers/{id}` | read / update / delete |
| POST | `/api/addons/mcp/servers/{id}/setup` | provision declared dependencies |
| POST | `/api/addons/mcp/servers/{id}/start` | start (`stop`, `restart` likewise) |
| GET | `/api/addons/mcp/servers/{id}/tools` | upstream tool list |
| GET | `/api/addons/mcp/servers/{id}/logs` | recent logs |
| POST | `/api/addons/mcp/validate` | validate a server definition |
| POST | `/api/addons/mcp/dryrun` | resolve runtime/args without saving |
| GET | `/api/addons/mcp/registry/stream` | stream the registry catalog with progress |
| GET | `/api/addons/mcp/registry/search` | registry search |
| GET | `/api/addons/mcp/runtimes` | detected runtimes |
| GET/POST | `/api/addons/mcp/updates` | cached updates / check |
| POST | `/api/addons/mcp/updates/apply` | apply an update |
| GET | `/api/addons/skill-md` | generated `SKILL.md` describing this endpoint |

## Troubleshooting

- **401 invalid access key**: use a current key; the endpoint does not accept
  the web session cookie.
- **Server missing from `tools/list`**: the key's `mcp_servers` grant excludes
  it, or the server is disabled/not connected.
- **Runtime not installed**: install `npx`/`uvx`/`pipx`/`docker`/`dnx`/`mcpb`
  on the farm host, or use the remote transport.
- **Dependency fails**: inspect the server's dependency status/logs; fix the
  image, port, or health check in the server editor.
- **Connected but zero tools**: the upstream started without exposing tools;
  check its logs and `Tools` response.
