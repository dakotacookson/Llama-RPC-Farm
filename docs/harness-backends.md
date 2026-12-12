# Harness backends (external agent harnesses)

One Harness, many agent runtimes. A chat is still one row in the encrypted
store with one transcript and one UI; it gains a **backend** next to `model`.
The farm is the control plane. External agents (Claude Code first, then any ACP
agent) run on a farm-registered **host** — the master or a companion — and the
farm brokers the session. There is no second app, store, or UI.

## Ban-avoidance policy (non-negotiable)

We drive agents the agents themselves sanction; we do **not** create a
multi-tenant Claude relay.

- **Own credentials per instance.** An instance uses the credentials of the
  person/machine that signed in on that host. Never copy, share, or centralize
  Anthropic credentials; never put them in farm YAML, scripts, or responses.
- **No resale / relay / multiplexing of a subscription.** One subscription
  drives that instance's own sessions. A backend instance is never shared across
  users unless the host owner explicitly marks it shared **and** an admin grants
  it; even then each session uses the instance's own auth, and we never fan one
  login out to hide that it is one account.
- **Official surfaces only.** Use the official ACP adapter
  (`@agentclientprotocol/claude-agent-acp`) and the agent's own supported auth
  (browser/terminal login or its documented API-key env). No scraping, no
  reverse-engineered endpoints, no auth bypass, no automated login or credential
  harvesting, no headless abuse of a consumer plan beyond its terms.
- **Respect the agent's own limits and safety.** Surface `usage_limit` (with
  reset time) instead of hammering; honor rate limits; never auto-answer
  approvals a provider requires; never disable the agent's own sandbox or
  permission rules to "make it work". Pass native approval option IDs through
  unchanged.
- **Be honest about capabilities.** Advertise only what the adapter enforces. A
  capability we cannot guarantee is off (T3's rule: enabling one that fails at
  runtime is a bug).

## Two layers

**BackendDefinition** — farm-configured in `config/settings.yaml` under
`harness_backends` (never per-user secrets):

```yaml
harness_backends:
  default: farm
  definitions:
    claude-code:
      label: Claude Code
      driver: acp              # acp | native
      enabled: true
      experimental: true
      command: ["claude-agent-acp"]   # how a host starts the agent
      install_hint: "npm i -g @agentclientprotocol/claude-agent-acp"
      capabilities: {models: true, reasoning: true, compaction: true,
                     mcp: true, resume: true, steering: false}
      permission_modes: [supervised, full_access]
```

### Supported ACP adapters

All are driven the same way as Claude Code: install/sign in on a host, the host
advertises the definition, the farm shows it for granted keys, and its own ACP
`configOptions` supply the model list.

| Definition | Host command | Install / sign in |
|---|---|---|
| `claude-code` | `claude-agent-acp` | `npm i -g @agentclientprotocol/claude-agent-acp`; `claude` |
| `codex` | `codex-acp` | `npm i -g @agentclientprotocol/codex-acp`; `codex login` |
| `cursor` | `agent acp` | Cursor CLI install; `cursor-agent login` (or `agent login`) |
| `kiro` | `kiro-cli acp` | Kiro CLI install; `kiro-cli login` |
| `copilot` | `copilot --acp --stdio` | GitHub Copilot CLI install; `copilot` login |
| `antigravity` | `agy acp` | Antigravity CLI install; `agy` or `agy acp --login` |
| `opencode` | `opencode acp` | OpenCode install |

Kiro V3 selects models through ACP `session/set_config_option`; V2 uses
`session/set_model`. **Farm currently pins Kiro ACP to v2** (`--agent-engine v2`):
Kiro CLI 3.x defaults ACP to KAS/V3, whose agent projection, auth callback and
MCP readiness contract are not yet implemented by the farm bridge. A V3 session
can start, but it does not emit model output here. Codex/Copilot/Cursor/Antigravity
follow the same ACP contract as Claude Code for sessions, permissions, MCP, and
image prompts where advertised.

ACP `tool_call` / `tool_call_update` events are forwarded to the chat SSE and
persisted with the turn. Kiro reports shell/tool calls this way; farm MCP calls
are visible through the same event path. Continue mode wraps the ordered
fallback chain and deliberately disables sub-agent spawning during a handoff
turn.

**BackendInstance** — advertised by a connected host (no secrets):

```json
{"definition":"claude-code","version":"1.2.0","auth":"signed_in",
 "account":"me@example.com","capabilities":{...},"platform":"linux"}
```

A session binds `{definition, harness_id (host), workspace, acp_session_id}`.

## Routing and refusal (no silent fallback)

A pinned definition that cannot start **refuses** the turn. Codes:

| code | meaning |
|---|---|
| `backend_not_granted` | user/key not allowed this definition |
| `backend_unavailable` | definition disabled/unknown or no host advertises it |
| `harness_offline` | the pinned host is not connected |
| `backend_auth_required` | host advertises it but is signed out |
| `capability_missing` | backend lacks a capability the request needs |

At the start of a turn the resolver picks a connected host that looks signed in.
If the previous host is offline, another host advertising the same definition is
used (the ACP session starts fresh because sessions are host-specific). If no
usable host exists the turn refuses with the code above; it never falls back to
the farm loop for a harness-selected chat.

## Access gating

Access keys/groups gain `harness_backends` (`null` = all granted definitions,
list = allow) and `harness_backend_default`. Enforced in the chat route and
`/api/assistant/harness-backends`. Admin may cap permission modes.

## API (farm)

- `GET /api/assistant/harness-backends` — definitions + per-host instances +
  availability/refusal reasons for the caller.
- `POST /api/assistant/harness-backends/select` — choose default definition.
- `GET /api/assistant/usage/summary` — farm quota + provider balances + ACP
  usage already received by the Harness.
- Chat request carries `backend` (definition id); the chat stores it + host.

## ACP bridge

Farm is the ACP client; a host is an authenticated outbound tunnel (existing
companion WS). New companion job kinds: `backend_probe`, `backend_session_new`,
`backend_prompt`, `backend_cancel`, `backend_permission_response`,
`backend_session_close`; the host streams ACP frames back multiplexed by job id.
`session/update` maps to the Harness SSE events; `session/request_permission`
uses the existing approval UI. Pin ACP v1. Credential/sandbox masking is per
instance on the host.

## Selection, approvals, resume

- **Routing is the model picker.** The Harness **Settings → Models → Chat**
  picker lists farm/cloud models plus one provider group per connected,
  granted harness (e.g. `Claude Code · Farm host`, `Kiro · Farm host`). The
  groups and their models are built dynamically from each host's ACP session;
  selecting a harness model routes the chat there, and selecting a farm/cloud
  model routes to the farm loop. The choice is saved as `harness_backend` and
  sent per turn (`backend`), and the chat record keeps its backend. The farm
  backend is the always-on default and has no Cloud Harnesses card.
- **Approvals.** ACP `session/request_permission` becomes the normal Harness
  approval modal; the selected option is sent back as the ACP outcome, and a
  skip/cancel sends `cancelled`. The only auto-approval is **Full bypass**, which
  the user must enable explicitly. We never silently approve for the user.
- **Resume.** The chat stores `acp_session_id`. While the companion still holds
  the session, the farm attaches (`backend_session_attach`) instead of starting a
  new one; if the host restarted, it starts a fresh session. Farm restart alone
  does not lose a live companion session.
- **Refusals** still never fall back: `harness_offline`, `backend_not_granted`,
  `backend_auth_required`, `backend_unavailable`, `capability_missing`.

## Anti-ban status

Supported adapters are the vendors' own ACP surfaces: `claude-agent-acp`,
`codex-acp`, `agent acp` (Cursor), `kiro-cli acp`, `copilot --acp --stdio`,
`agy acp` (Antigravity), and `opencode acp`.

Detection is passive (`--version` only); no login, MCP probe, hooks, or
credential reads. Instances use the host's own sign-in. We do not share,
centralize, relay, or resell subscriptions; we do not multiplex one account
across users, auto-approve provider-mandated prompts, or emulate provider
permission modes. Gating ensures a key only sees harnesses an admin granted.

## Farm tools and context the agent receives

`backend_session_new` asks the host to include the **Farm Addons MCP endpoint**
(the plain addon surface, `http://<farm>:8198/mcp`, Bearer = the host's own
access key) in ACP `session/new` as an HTTP MCP server named `farm`. The farm
endpoint already aggregates the farm's MCP upstreams (context7, SearXNG,
Playwright, and any others), so the agent must not launch those upstreams
itself as separate stdio servers. That gives the external agent the same
aggregated MCP tools the Harness sees, scoped to the key's grants. The key stays
on the host and is never written to farm config.

The endpoint also mirrors the native Harness tool catalog as `farm_<name>`:
memory, run-board/Kanban, chief, learning, brain, decision, authoring, agent
bus, documentation (`docs_list/search/read`), filesystem/LSP/git, terminal,
plugins, and todos. Cloud harnesses call
those tools through MCP exactly as the native Harness calls them. The explicit
`farm_ask_user` tool is the only supported way for a cloud harness to ask the
user a question; it opens the normal Harness modal. FS, terminal, plugin, and
authoring tools are permission-gated the same way and relay their approval form
through that modal.

Native tools whose names begin with `mcp_` are not duplicated: upstream MCP
tools, resources, and prompts are already served by the farm MCP endpoint.

MCP access is scoped by the **key** (and its tool grants). The per-chat
`mcp_servers` selection is not yet applied to ACP sessions; cloud harnesses see
every upstream allowed by the key.

On a new session the prompt also carries:

- machine/companion context and the Farm delegation policy;
- the selected Skills' instructions (Skills/Prompts/Agents remain Harness
  context/resources, not MCP tools);
- a recent-transcript summary so a fresh host does not start blind;
- the current user turn.

Approvals use the normal modal. `mcp_farm:false` disables the farm MCP entry.
Claude Code needs adapter ≥ 2.1.328 to accept session MCP servers.

ACP usage arrives through `session/update` `usage_update` events. Standard
fields give context occupancy (`used`/`size`); adapters may also attach token
quota, cost, or rate-limit metadata (`_meta.quota`, `_meta.rateLimit`, and
Kiro/Claude extension fields). The Harness stores the latest value per backend
and shows it on the selected harness's usage line after the first turn.

## Model discovery, context, and redundancy

- Each definition is a **provider** in the picker. Its model list comes from a
  short ACP session: `configOptions` (ACP v1) or `models.availableModels`
  (Kiro v2). Nothing is hardcoded; if a host is not installed/signed in its
  card shows the install/login command with a Copy button.
- Context windows are read from model metadata where the adapter advertises
  them (`contextWindow`, `contextSize`, `maxInputTokens`, metadata). Adapters
  that do not advertise a window fall back to the provider's documented input
  limit for budgeting.
- **Redundancy:** multiple hosts can advertise the same definition. The
  resolver prefers a host that reports `signed_in`, skips offline/signed-out
  hosts, and honors a pinned `harness_id` when it is usable. A host dying
  mid-turn fails that turn; the next turn resolves to another usable host.
- **Gating:** `harness_backends` on the key/group controls which definitions a
  user sees. `null` means all enabled definitions; a list is an allowlist. The
  farm backend is always available and is not listed in Access grants.

## Farm-hosted backends

The master can host an ACP agent itself, so Claude Code works with no desktop
companion. `src/harness_local.py` passively detects installed agents on the farm
host (`claude-agent-acp`, `codex-acp`, `opencode`) and advertises a synthetic
host (`farm-host`) in the same instance list; the Cloud Harnesses panel shows it
as **Farm host**. When no companion advertises the definition, the master runs
the agent over stdio via `assistant_acp` with a **strict env allowlist** (no
farm secrets), and passes the Farm MCP endpoint at `127.0.0.1:8198/mcp` with the
caller's key. Detection is cached briefly and is passive (`--version` only).

Security note: a farm-hosted agent runs as the farm OS user, so it can reach the
farm host's files; only enable it on a trusted box.

## Harness models

For a backend installed on the farm host, the Chat model picker lists the
harness's own ACP model options (e.g. Claude Code: **Auto (default)**, Opus 5.5,
Sonnet 5.5, Haiku 5.5, …). The list comes from a short, cached ACP session probe
(`configOptions`, 5 min TTL) and is shown both in the picker and on the Cloud
Harnesses card. Selecting one sends `harness_model`; the farm calls
`session/set_config_option(cfg="model", value=…)` before the prompt. The ACP
`default` entry is offered as **Auto**.

## Permissions and bypass

The Harness **Full bypass** setting (`bypass_permissions`) is applied to the ACP
session itself: when on, the farm calls `session/set_mode` with
`bypassPermissions` and also auto-allows any permission request. When off, it
sets the agent to **Manual** (`default`) so change requests come back as
`session/request_permission`; the farm surfaces each as the normal Harness
approval modal (Yes / Yes-always / No) and sends the chosen ACP option back.
Companion hosts get the same `permission_mode` in the prompt job and set it on
their ACP bridge.
