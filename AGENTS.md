# AGENTS.md — Llama RPC Farm

Guidance for AI coding agents working in this repo. Only non-obvious, verified facts.

## Area skills & agent team — USE THESE

This file is the general map. Every codebase area has a deep **editing skill**
at `agents/<area>/SKILL.md` with its ownership map, invariants, recipes, and
verification. **Do not start an edit in an area
without first reading its skill** — it supersedes the general notes here.
Multi-step work should be delegated to the matching role in `agents/team/`.

- Index + build status: `agents/README.md`
- New skill: copy `agents/_template/TEMPLATE.md` → `agents/<area>/SKILL.md`
- Team activation + workflows: `agents/team/README.md`

### Load the skill for the area you touch

**Backend core**
- `app-runtime` → `src/app.py`, startup, gateway takeover, flags
- `config-settings` → `settings_store`/`settings_persister`/`config_loader`, YAML write boundary
- `secrets-vault` → `secrets_vault`, `machine_tokens`, vault/sidecar, injection
- `access-auth` → `access.py`, auth/views, API keys, grants, default-deny gate
- `fleet-machines` → machine identity/MAC, discovery, hardware, groups
- `models-catalog` → model YAMLs, variants, GGUF, `store://`, placement, `/api/rpc-map`
- `model-sync` → `storage_mode` shared vs sync, agent file transfer
- `stats-telemetry` → `stats_collector`/`stats_history`/`usage_collector`, captures
- `onboarding-quickstart` → recipes, setup wizard, pairing, `quickstart.py`
- `hf-downloads` → `hf_browse`/`hf_downloader`/`hf_icons`
- `realtime-streams` → `routes/flow.py`, swap log tailing → WS

**HTTP routes / API**
- `http-api-contract` → `web_shared.py`, route conventions, API/CLI contracts
- `inference-test-api` → `routes/chat.py`, `routes/inference.py`
- `client-config-endpoints` → `routes/endpoints.py` (data-driven cards)

**Serving & engines**
- `rpc-cluster` → `rpc_manager`, `rpc_tls`, `reaper`, ports/numbering/scripts
- `swap-daemon` → `swap_manager`, `swap_apply`, config gen/push/lifecycle
- `swap-gateway` → `swap_gateway.py` (`:8090`), views/keys, quotas, rewrite
- `engine-registry` → `engine_registry`/`engine_manifest` (the engine seam)
- `tuner` → `tuner.py`, `placement.py`
- `load-balance` → `load_balance.py`, replica branches
- `engines-installer` → `llamacpp_installer`, `swap_installer`, `installer/`

**Farm Addons**
- `addons-core` → `farm_addons/config`/`scoping`/`compat`/`backup`
- `addons-mcp` → MCP host/manager/upstream/registry/aggregator
- `addons-skills` → skills store/index/host, derived-token URLs
- `addons-agents` → private custom roles, ownership, `agent_*` tools, `/agents` host, per-key agent allowlist
- `addons-memory` → Qdrant RAG, Obsidian, graph/viz/activity
- `addons-terminal` → Open Terminal sandbox + admin PTY
- `assistant` → `routes/assistant.py`, tool loop, per-identity store

**Frontend / UI**
- `themes` → theme tokens, built-in + custom themes
- `ui-shell` → nav, `app.js` core/api/auth, settings/access/client-config
- `ui-dashboard-fleet` → dashboard cards, machines, groups, stats
- `ui-model-editor` → model wizard, flag triple-view, variants, device chips
- `ui-downloads-hf` → downloads, HF browser, file picker
- `ui-launch-servegroups` → launch, serve groups, metrics, perf
- `ui-visualizer-logs` → flow visualizer, sched WS, live logs, backdrops
- `ui-addons` → MCP/Skills/Memory/Terminal tabs
- `ui-assistant` → assistant + test tabs
- `tui-shell` → `tui/` Go/Bubble Tea Harness (modals/pickers, commands, board overlay, install)

**Infra / cross-cutting**
- `installer-bootstrap` → `install.sh`/`.bat`, `bootstrap.py`, `installer/`, roles
- `peer-agent` → `peer_agent/` typed transport, TLS, files, process lifecycle
- `packaging-release` → PyInstaller, installers, CI, Docker/GHCR
- `deploy-ops` → run/restart, nginx/443, remote install, docker
- `farmctl-cli` → `src/farmctl.py`, `docs/cli.md`
- `docs-site-sync` → docs index + mandatory docs/farmctl/site sync
- `public-site` → sibling `../llama-rpc-farm-site` (static marketing/docs)
- `companion-apps` → sibling `../llama-farm-chat-companion` (desktop Electron + Android WebView, native terminal harness)
- `testing-verification` → `tests/`, exact-string asserts, syntax gates

### Delegate to the agent team (`agents/team/`)

| Role | File | Use when |
|---|---|---|
| Project Manager | `agents/team/project-manager.md` | Plan/board contract, acceptance criteria, stage gates, final acceptance |
| Developer | `agents/team/developer.md` | Scoped implementation across `src/`, `ui/`, `tui/`, tests |
| Quality Engineer | `agents/team/qe.md` | Test strategy, regression coverage, release gates |
| SecOps | `agents/team/secops.md` | Security operations pass (read-only): auth, secrets, TLS, supply chain |
| DevOps | `agents/team/devops.md` | CI/CD, packaging, deploy/rollback, restart semantics |
| Docs & Site Writer | `agents/team/docs-site-writer.md` | `docs/`, README, `farmctl`, public site |
| Web Designer | `agents/team/web-designer.md` | Farm UI, companion framing, responsive/accessible design |
| Code Reviewer | `agents/team/code-reviewer.md` | Maintainability/contract review (read-only) |

Workflow: identify the files → load the matching area skill(s) → read the code →
make the change → run the skill's Verify gates → sync docs/`farmctl`/site. Do
not call a change done while only one layer moved.

## Pre-publication checklist (BEFORE making this repo public)

Run ALL of these against every commit reachable from `main`
(`git rev-list --all`), not just HEAD — a HEAD-only scan misses history:

1. Secrets: machine credentials (compare against the maintainer's
   LOCAL machines.yaml / vault — never paste the real values into
   tracked files; describe them as patterns only, e.g. "password shown
   in ~/.hermes skill or machines vault"), the real access keys
   (admin/user keys in the local settings — check by pattern, not value),
   OpenAI-style `sk-` + Hugging Face `hf_` tokens longer than test
   stubs, and `.env`/`swap-secrets.env`/`machines.yaml` content.
2. Identifiers: LAN/Tailscale IPs that match the maintainer's REAL
   addresses (pull them from local `config/machines.yaml` + Tailscale
   status at scan time and compare; examples in tests must be generic
   `10.0.0.x`/`100.100.x.x` fakes), MAC addresses present in the local
   `config/machines.yaml` (compare each match — fake fixtures like
   `de:ad:be:ef:12:34` / `bc:24:11:de:ad:be` are fine, real NIC MACs are
   not), mount names specific to the maintainer's setup, home-path
   usernames.
3. QA/agent state: `.qe/`, `qe-result.json`, `.worktrees/`, `.playwright-mcp/`,
   generated tune/usage artifacts — all git-ignored in HEAD; verify
   `git ls-files` shows none.
4. History shape: if any of the above EVER got committed, prefer
   squashing to a fresh single commit + force push (cheap while the repo
   is young) over filter-repo surgery.
5. Then run `git gc --prune=now` after reflog expiry so local dangling
   blobs don't linger.

Known-safe residuals (do not chase): `10.0.0.x` inside test fixtures where
machine names are invented (`aibox1` with fake MACs), generic
`100.100.x.x` placeholders, doc examples (`sk-farm-XXXX`), and
test-stub keys (`sk-dad-test-…`).

## What this is

FastAPI web UI (`src/app.py`, port **8199**) that manages a llama.cpp RPC
cluster. Peers are reached **only** through the peer agent; agents ship as
their own `.deb`/`.pkg`/`setup.exe` packages (no remote shell, no
sshpass). A Linux master
runs llama-swap + llama-server, peers run `ggml-rpc-server` or native
`llama-server` via the agent. Vanilla-JS frontend (`ui/`), YAML configs
(`config/`). The app keeps its state under this folder (or the platform
data dir for packaged builds); engine/agent installs use standard user
locations.

## Three apps

- **Farm (this repo):** FastAPI backend + vanilla web Harness/dashboard + Go TUI,
  durable SQLite state, models/serving, addons, board, automations.
- **Companion (`../llama-farm-chat-companion`):** Electron desktop + Android
  WebView clients; thin Harness shell, session pinning, framing, native terminal
  harness, LSP. It consumes farm endpoints/cookies and ships through its own CI.
- **Site (`../llama-rpc-farm-site`):** static marketing/docs site; reads Farm
  Markdown from `main`, resolves latest Farm/companion releases, deploys Pages
  from `main`, stages via artifact only.

Cross-app changes (Harness/auth/terminal/board/framing/docs/download/release)
must update every affected app and its `AGENTS.md` in the same task, with
separate commits per repo unless asked otherwise.

## Companion apps (sibling repo)

`../llama-farm-chat-companion` (sibling checkout) is the private repo for the
**Llama Farm Chat Companion** clients:

- `desktop/` — Electron (Windows/Linux/macOS, incl. Linux ARM64 / Raspberry Pi).
  Single-window shell: local connection screen then the farm Harness; Chat /
  Theme toolbar; farm theme settings via the menu; native terminal harness.
- `android/` — Kotlin WebView (universal APK; no native shell harness). URL +
  API key or web login; same Harness framing/menu.
- `.github/workflows/` — Android APK + desktop installers (incl. linux-arm64).
  Tags publish GitHub Release assets.

**Update the companion when a change affects the Harness UI/auth, terminal
behavior, themes, endpoints, or framing.** Keep its README and AGENTS.md in
sync; commit/push that repo separately (it is private and builds in CI).

**Local-mode parity (required):** the companion ships an offline-first copy of
this Harness at `../llama-farm-chat-companion/local/` (`local/src`, `local/ui`,
`local/tui`). Mirror every Harness UI/API/TUI change into it in the same
change — see `agents/ui-assistant`, `agents/ui-shell`, and `agents/tui-shell`.
A change that only lands in the farm is a bug in local mode.

**Companion SSO hand-off:** companions open the farm with
`?companion=1&sso=browser`; the login page then points SSO buttons at
`/api/auth/sso/<id>/start?next=/companion/sso-done`, which the apps open in the
web browser. `/companion/sso-done` (`routes/assistant.py`) turns the browser
session into a one-time pairing link. Older companions (no `sso=browser`) keep
the "sign in in your browser, then pair" hint. Local mode has no sign-in: do
not mirror this into the companion's `local/`.

**Native terminal harness contract:** the desktop companion sets
`farm_companion=1` for the farm origin and uses the persistent WebSocket
`/api/assistant/companion/harness/ws` (HTTP `{poll,result}` remains fallback).
The farm routes `run_terminal`
for companion sessions (main chat + sub-agents) to that harness instead of Open
Terminal. Broker: `src/companion_harness.py`; detection/routing in
`routes/assistant.py` (`_is_companion`, `_assistant_tool_specs`,
`_execute_tool_text`). Do not route companion sessions to Open Terminal while
the harness is active; keep job/result and cookie contracts compatible.

**ACP cloud-harness contract:** definitions live in
`src/harness_backends.py` (labels, commands, install/login hints, capabilities,
gating) and are advertised by `src/harness_local.py` (farm host) /
`farm_addons/manager`-adjacent companion detection. Only advertise a definition
when both the ACP adapter and its backing CLI resolve. Model lists and context
windows are read from a real ACP `session/new`; never hardcode them. A new
session injects machine/delegation context, selected Skills, recent transcript,
the farm MCP server, and selected MCP upstreams. Harness grants are per key
(`harness_backends` in Access) and the farm backend is always-on with no card.
Keep `docs/harness-backends.md`, `docs/assistant.md`, the companion README, and
the site `harness.html` in sync for any new adapter or behavior.

## CLI, docs, and public-site sync (required)

Every user-facing change must leave the CLI, docs, and public site in sync:

1. **`farmctl`:** check `src/farmctl.py` for an existing command. Add the
   command and wire-contract test when the feature is scriptable. If it is
   unclear whether it belongs in `farmctl`, ask the user instead of silently
   skipping it.
2. **Documentation:** update the relevant `docs/*.md`, `docs/README.md`,
   `docs/api.md`/`docs/cli.md`, and the root `README.md` when behavior,
   commands, endpoints, or compatibility changes.
3. **Public site:** always update the sibling `../llama-rpc-farm-site` repo for
   user-facing changes:
   `index.html`, `docs.html` navigation, and `README.md` as applicable. Commit
   and push that repo separately; it deploys via GitHub Pages.
4. **Companion apps:** for Harness/terminal/theme/framing changes, update
   `../llama-farm-chat-companion` (`desktop/`, `android/`, README, AGENTS.md).
   Commit and push that private repo separately; CI builds the APK and desktop
   installers.
5. **Verify:** run the relevant tests plus `python -m py_compile` and
   `node --check ui/static/app.js` before publishing.

Do not consider a feature complete while only the dashboard/backend changed.

## AI agent quick playbook: install & manage

For a human walkthrough see `docs/setup.md`; the agent-relevant facts:

```bash
./install.sh          # Linux/macOS — idempotent: venv + requirements.txt
install.bat           # Windows equivalent (cmd.exe)
./run.sh              # start UI detached on :8199 (Linux/macOS); run.bat on Windows
./restart.sh --ui     # restart ONLY the web UI (models/VRAM untouched)
./restart.sh          # FULL restart: stop llama-swap + all farm llama/RPC on every machine, restart daemon + UI
```

- First run needs NOTHING pre-existing except Python 3.11+ (install.sh
  fetches a local build via uv if missing, no sudo). `install.sh` is safe
  to re-run; `run.sh` is safe to re-run (idempotent, won't kill model
  processes — only the stale :8199 owner).
- Config state is ALL in `config/*.yaml` at runtime (machines, groups,
  models/, stores, swap). Everything except `*.example.yaml`, `swap_groups`
  templates, and icons is git-ignored per-install user data; the app
  creates defaults for missing files (`src/settings_persister.py` and
  `config_loader.py` tolerate empty/missing YAML).
- Peer agent: per-machine `agent_port` (default 8198) and a vault-only
  agent token. Agents are installed from their own platform packages; the
  Machines page only adds their IP/port/token. Updates are **release-driven**:
  the app live-checks GitHub for the highest published release, installs the
  release wheel for pip agents (`/agent/update`) or the raw platform binary
  for standalone agents (`/agent/update-binary`), then verifies `/version`.
  Local source/bundled versions must never decide whether a peer updates.
  Linux installs should enable linger; Windows uses a boot Scheduled Task
  (`LlamaPeerAgent`); macOS uses the `.pkg` launchd agent.
  Packaged binaries self-register at next login; an agent with no token
  opens a short pairing window and the app enrolls it with a unique
  per-machine token once the user enters the one-time pairing code the
  agent shows (log + `~/llama-peer-agent-pairing-code.txt`). A legacy farm token is adopted only for old agents and
  rotated by `POST /api/machines/rotate-agent-tokens`. Windows agent adds
  TCP 8198/UDP 8199 firewall rules.
- Secrets NEVER go in YAML or generated scripts: HF token + agent tokens
  live in the Fernet vault (`.env`, keys `FARM_SECRET_KEY`, `FARM_SALT`,
  `HF_TOKEN_ENC`, `AGENT_TOKEN_ENC`, `MACHINE_<ID>_AGENT_TOKEN_ENC`). The
  per-machine tokens are set via the Machines UI/API (`agent_token_set`
  flags only; no plaintext in responses) or `scripts/set-agent-token.py
  <machine>`. The farm token is legacy/migration-only; new peers never
  enroll with it, and agents store only a token digest.
- Managing models/machines as an agent: use the HTTP API at `:8199`
  (complete route reference: `docs/api.md`) rather than hand-editing YAML
  — the running app holds in-memory state and YAML CRUD from outside is
  invisible until restart.
- Access keys may carry optional `limits: {day,week,month}` generation-
  request caps in `config/settings.yaml`. Missing/0 = unlimited. Quota
  state is derived from `usage_collector` rows and enforced in the gateway
  before upstream forwarding (429 + Retry-After). Do not count model lists
  or status checks.
- Load-balanced models: `load_balance: true` groups top-level
  `device_order` chips by machine, emits one full replica per machine
  (`model__lb-<machine>`) into llama-swap, auto-creates a persistent
  co-serve group, and lets the `:8090` gateway rewrite one public model id
  to a replica. Do not treat these as variants or shards; `swap:true` is
  forced off for a group containing replicas. UI Load prewarms replicas
  sequentially; the gateway retries transient 5xx cold-start races.
- Gateway (`:8090`) is the LAN-facing client endpoint. llama-swap (`:8080`)
  must bind **127.0.0.1** on a local swap host (local Windows/systemd/fallback
  start paths do); only a remote swap host exposes it to the app, so firewall
  it. `swap_push` writes config but does not rebind — launch/restart the
  daemon to apply. View gateway (`:8090`,
  `src/swap_gateway.py`) are the client-facing endpoints; model list per
  client is filtered by views (`config/settings.yaml`) / access keys.
  The gateway is embedded — app startup runs it in-process and takes over
  `:8090` by stopping a stale standalone `swap_gateway.py` listener (so
  gateway code can never outlive the app); unrelated port owners are left
  alone. `FARM_GATEWAY_DISABLE=1` opts out for a deliberately external
  gateway.
- Never kill a peer's `ggml-rpc-server` / host `llama-server` blindly:
  stop them via the swap/UI lifecycle paths — llama-server processes hold
  model state a user may be serving from right now.
- The app does NOT hot-reload (see below): after any `src/*.py` edit an
  agent MUST restart. Use `./restart.sh` (full: stops llama-swap + every
  farm llama/RPC process on all machines, restarts daemon + UI) or
  `./restart.sh --ui` (web app only; leaves models/VRAM running).
  `run.sh` only starts the UI when it is not already running. systemd unit
  owners can also: `systemctl --user restart llama-swap`.

## Secure RPC transport

- Optional `rpc_security: mtls` in `settings.yaml`; default `off`.
- `src/rpc_tls.py` generates the CA/master/peer certs and runs master-side
  mTLS client proxies on `127.0.0.1:<existing rpc port>`.
- `peer_agent/llama_peer_agent/tls.py` runs the peer-side mTLS listener on
  `tls_port_for(rpc_port)` (53000–53499) and forwards to the existing RPC
  port. `processes.ensure_rpc(..., secure=True)` starts/reuses it.
- Do NOT change `_model_rpc_port` / `_model_rpc_ports` / RPC numbering for
  security. Only `--rpc` host changes from peer IP to `127.0.0.1`.
- The app must stay running for master-side proxies; agent restarts drop
  peer TLS listeners until the next model load (`/rpc/ensure`).
- Live transport is ONE mTLS tunnel per peer on TCP 5399; the master proxy
  on 127.0.0.1:<rpc port> sends the target RPC port inside TLS.
- Agent HTTPS/mTLS listener: `:8197`; after certs are installed the farm uses
  HTTPS when machine `agent_tls` is set, and the legacy agent HTTP `:8198`
  binds loopback on restart. An IP heal reissues/installs the peer cert
  (`ensure_peer_cert`) before retrying HTTPS; a MAC-only change updates the
  stored MAC without touching the cert. Duplicate IPs are not a cert problem.
- Tests: `tests/test_rpc_tls.py`, `tests/test_peer_agent_tls.py`,
  `tests/test_rpc_security_routes.py`, `tests/test_agent_client_tls.py`.
- Control plane is default-deny: `IpGateMiddleware` returns 401 (close 1008
  for WS) on every /api + /ws route (and root routes like /img-proxy) without
  a valid key or session cookie — loopback included; only the public allowlist
  (/, /static/*, /api/auth/{me,login,logout,bootstrap}, /api/version,
  /api/app-version) and the pre-key bootstrap window are open. `/docs` and
  `/openapi.json` are disabled. `farmctl`/local scripts must pass a key.
- Reverse proxies: forwarded headers are trusted ONLY from loopback or
  `FARM_TRUSTED_PROXIES`; `FARM_GATEWAY_REQUIRE_KEYS=1` gates :8090 and
  `FARM_REQUIRE_AUTH` is legacy. Never trust X-Forwarded-For from the actual
  client peer. See docs/access.md, docs/reverse-proxy.md.
- `config/runtime.env` is loaded by BOTH source scripts and `app.py`
  (`runtime_paths.load_runtime_env`) before access/gateway constants are
  imported, so compiled installs get the same env without editing their
  systemd/launchd/scheduled-task definition. Public 443 setup:
  `scripts/setup-public-nginx.sh` (supports `--env-file`).

## Onboarding / quickstart

- `src/onboarding.py` owns starter recipes, client snippets, safety checks,
  the pairing command, and the local-only onboarding metrics. Routes live in
  `src/routes/onboarding.py`.
- `scripts/quickstart.sh` / `.ps1` install the app, start it, then run
  `src/quickstart.py`, which calls the onboarding APIs in order:
  engines → recipe → key → test completion.
- Recipe application = download → save model config → `swap_manager.launch()`
  → warmup through the :8090 gateway. It is intentionally heavy; do not run
  it concurrently with another recipe.
- The demo Docker container seeds `machines.yaml` with `gpu_vendor: cpu`
  before boot. Do not remove that seed or the engine resolver may download a
  CUDA build on a CPU-only host.
- Onboarding metrics are local only (`config/onboarding_metrics.json`,
  git-ignored). No external telemetry.
- The pairing command embeds a unique one-machine token, not the fleet
  token. Treat it as a secret and run it on one host.

## Harness and Farm Addons tools

- Harness is per-identity: history + settings live in
  `config/assistant/<owner>.json` (0600), where owner is
  `sha256("assistant:" + access_key)[:16]`; a web-login cookie resolves to
  its mapped key. The file is **AES-GCM encrypted** with an HKDF key derived
  from the caller's access key + owner, so another key/admin cannot read it;
  key rotation makes the old store unreadable. Legacy plaintext files are
  encrypted in place on first authenticated read. Keyless console uses an
  install-local 0600 fallback secret. The same store holds
  `conversations[]` + `active_chat` (chat title/messages/pinned docs/timestamps)
  and settings (models, `skills`, `mcp_servers`, `terminal`). Chat CRUD is
  `/api/assistant/chats`; the left Harness sidebar lists/opens/clears/deletes
  only the caller's chats.
- **Never flush Harness settings before the initial GET is applied.**
  `settingsReady` guards `pagehide`/visibility saves; without it an empty
  composer overwrote the user's model/tool preferences.
- Feature flag: `features.assistant` in settings.yaml plus
  `FARM_ASSISTANT_ENABLED`. Off hides the nav/tab and returns 404 from
  `/api/assistant/*`; the code default is on.
- **One native tool loop** feeds the model only the selected Skills context,
  selected MCP tools, and the optional Terminal tool. MCP calls dispatch via
  `mcp_manager`; terminal calls via `farm_addons.terminal`. Tool calls/results
  stream as SSE `tool_call`/`tool_result` events. Emit `: connected` and
  keepalives before slow model/tool work — buffering the loop caused browser
  `NetworkError`.
- Terminal addon (`Farm Addons → Terminals`) is Docker-managed Open Terminal:
  `farm-open-terminal`, loopback `:8100`, `OPEN_TERMINAL_MULTI_USER=true`.
  Per-user `X-User-Id` + `X-Session-Id`, per-user Linux account and 0700 home.
  That is **workspace separation, not hard isolation** (shared kernel/network/
  process list); use one container per user if users must be isolated.
  Auto-installs on first Harness terminal use. Set
  `terminals.open_terminal.allowed_domains` for an egress allowlist (recreate
  the container to apply); empty = unrestricted.
- Keep page-scoped streams page-scoped: pause dashboard stats, Logs WS,
  Flow visualizer WS/pollers, memory activity polling, downloads polling, and
  perf/usage timers when their tab is not active or the browser is hidden.
- Uploaded/pinned doc context is injected once into chat history as a
  hidden system message; do not reconstruct and re-inject the full doc set
  on every turn. Use `search_memory` for large documents.
- Harness memory retrieval is tool-driven (`search_memory`); do not
  auto-embed/recall on every chat or pre-warm the embedding model for chat.
- Persist assistant `reasoning` in chat history (display-only on reload);
  flush the final SSE buffer after `reader.read()` ends so a last
  no-trailing-newline delta can never be dropped.
- Harness tool loop must remain streaming: forward content deltas live,
  accumulate tool-call deltas separately, then execute tools and continue.
- Harness sends preflight-warm required models (`/api/assistant/warm`)
  before audio/ingest/recall/chat; keep cold starts behind the gateway lock.
- Document extraction prefers MarkItDown (`markitdown[all]`) for PDF/DOCX/
  XLSX/CSV/TSV/HTML/XML/JSON; keep the existing pypdf/python-docx/openpyxl and
  stdlib CSV-table fallbacks so ingest works without the optional package.
- Harness **Artifacts** are files under the sandbox user's `artifacts/`
  directory, exposed through `/api/addons/terminal/artifacts` (list),
  `/artifacts/download?path=` and `DELETE /artifacts?path=`. Paths are
  confined to that directory; the terminal tool/system prompt instruct the
  model to save user-facing files there. The dynamic system prompt is rebuilt
  on every chat request from the selected skill/MCP arrays and terminal flag;
  do not cache it across selection changes. Feature gates come from live
  config: Artifacts tab + terminal tool only when Open Terminal is installed;
  Tools tab only when Skills/MCP are available; Memory settings only when
  Qdrant is available.
- Harness activity log: `config/assistant/assistant.log` (0600, rotating
  2 MB × 3, no prompt/reply content) records chat start/end, memory recall,
  tool calls/results, ingest request/progress/result, and errors. Cold-load
  timeouts: embedding read **7200s** (`FARM_RAG_EMBED_TIMEOUT`), tool loop
  **7200s**; llama-swap health check remains 7200s. Ingest caps at 2000 chunks
  (`FARM_RAG_MAX_CHUNKS`) and upserts in 64-chunk batches.
- **Kanban board.** Owner-scoped SQLite store
  `config/farm_addons/assistant_board.sqlite` with multiple boards, cards,
  dependencies, claims/leases, epics, activity and contract. Users manage
  boards in the UI; cards/contracts are authored only by the Harness
  (`board_create`, `board_contract`, `board_update`, `board_dispatch`,
  `board_list`, `board_land`, plus `board_list_boards`/`board_new`). Board
  card agents use roles loaded from `agents/team/*.md` by
  `src/assistant_team.py`; `software_team` stages
  `project-manager → developer → qe → secops → project-manager` as
  dependency-ordered cards. Auto-dispatch is capacity-aware (model spare
  sub-agent slots, never the main chat slot) and dependency-gated. On restart
  the scheduler requeues `in_progress` cards and rebuilds owner dispatchers from
  the access-key store, so Auto On boards resume without anyone opening the UI.
- **Plain addon surface.** A second same-loop uvicorn listener on
  `http://0.0.0.0:8198` exposes only `/mcp`, `/skills`, `/prompts`, `/agents`
  with the same key/addon gates and no TLS/CA requirement; the dashboard stays
  HTTPS on `8199`. `FARM_ADDONS_HTTP_BIND`/`PORT` tune it, and admins can turn it
  off in Settings → Defaults (`addons_plain_http`). Client snippets and the
  built-in `farm-skills-api` point at `8198`; management APIs stay on `8199`.
- **Custom agents.** `src/farm_addons/agents.py` stores private custom roles;
  `agent_create/update/delete/import` are Harness tools, gated by the `agents`
  addon and per-key `agents` allowlist in Access → Edit key → Tools. Custom
  roles are key-owned (admins see all); built-in `agents/team/*.md` are
  read-only. External tools can fetch roles from `/agents`,
  `/agents/k/<derived-token>`, or `/agents/export.zip`. Cards also support
  per-card comments, attachments, and explicit `scratch`/`dir`/`worktree`
  workspaces; `farmctl board` mirrors the board API for CLI/script use.
- **Client config is data-driven.** `GET /api/endpoints` builds the per-user
  system list (models, Qdrant, MCP, Skills, Obsidian, Terminal, Harness),
  per-system `config_text`, and the all-in-one AI setup config from live
  state/grants. The User → Client config UI renders cards from that response;
  never reintroduce a hardcoded system/endpoint card list.
- The Harness Decision mode is removed. The standalone Decision test tab and
  the legacy `/api/assistant/decide` route remain.
- Audio in the composer is dictation: record → transcribe → insert into the
  input (never auto-send). `+` queues images (vision) or documents (memory) as
  chips; Send performs document ingest and sends the queued image to vision.
  The old separate Image/Document/Speech buttons are gone.

## Harness terminal

The Harness TUI lives in `tui/` (Go/Bubble Tea). It talks to the same
`/api/assistant/*` endpoints and shares chat IDs/settings with the web GUI.
Build with `cd tui && go build`. Release assets and install scripts are in
`docs/harness-terminal.md` and `scripts/install-harness.*`.

**Standing rule: after ANY change under `tui/`, always rebuild and reinstall
the local `harness`/`lrf` binary — do this every time, without being asked:**

```bash
cd tui && go test ./... && \
  CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /tmp/harness-new . && \
  install -m 0755 /tmp/harness-new "$HOME/.local/bin/harness" && \
  ln -sf harness "$HOME/.local/bin/lrf" && rm -f /tmp/harness-new
```

A running `lrf`/`harness` is an interactive process and cannot hot-reload, so
tell the user to quit and relaunch it to pick up the new binary.

## Commands

```bash
.venv/bin/python src/app.py                 # run the app (http://localhost:8199)
.venv/bin/python -m pytest tests            # all tests (fast, fully stubbed, ~3s)
.venv/bin/python -m pytest tests/test_swap_manager.py::test_stop_targets_correct_machine  # single test
./restart.sh                               # FULL: kills llama-swap + all farm llama/RPC on every machine, restarts daemon + UI
./restart.sh --ui                          # UI-only restart (models/VRAM untouched)
./restart-llama-swap.sh                    # backwards-compatible alias for ./restart.sh --full
./run.sh                                    # (or run.bat) start UI without killing llama processes
./farmctl status                            # CLI over the :8199 API (docs/cli.md)
./farmctl models | start | stop             # configs / daemon start (no model load) / daemon stop
./farmctl launch --model ID | unload ID     # warm ONE model / free ONE model
./farmctl tune ID --start --wait            # estimate, benchmark, save winner
./farmctl assistant --config | ask TEXT --model ID
./farmctl terminal | addons --compatibility
./farmctl machine ACTION | groups ACTION
./farmctl doctor | snapshot
```

`farmctl` is API-only (never reads config or agents directly). A bare
`launch` is invalid on purpose — llama-swap loads on demand, so `start`
starts the daemon and `launch --model` warms one model.

- `docs/` has a curated index (docs/README.md): setup, architecture, api,
  secrets, cross-platform, rpc-model, models-and-variants, peer-agent,
  release, visualizer, tuner, development. Read the relevant one before
  large changes; AGENTS.md holds only traps.
- No lint/typecheck configured — `python3 -m py_compile`, `node --check
  ui/static/app.js`, and `bash -n` on touched shell scripts are the
  de-facto syntax gates.
- The app does NOT hot-reload. After editing `src/*.py` you must restart
  the daemon or your change won't be exercised by a live test against
  :8199. Frontend `app.js` IS cache-busted automatically
  (`asset_v` = mtime+boot); a hard reload after restart is still wise.
- Chat testing is a native tab (same UI, `GET /api/chat/models` + streaming `POST /api/chat` proxied to llama-swap) — chainlit was removed, no :8191 service exists.
- Tests are all unit-stubbed (peer-agent calls faked) — no real hosts
  contacted, safe to run anywhere.

## Verification order that matters

1. `python3 -m py_compile` every edited `src/*.py`
2. `node --check ui/static/app.js` if JS touched
3. `pytest tests` — several tests assert EXACT rendered script/CLI strings;
   a behavior change usually means updating the test's expected string too
   (e.g. `tests/test_render_rpc.py`, `tests/test_port_roll.py` assert
   literal PowerShell/bash snippets).

## Architecture facts agents get wrong

- **Master = the machine running the app.** `local_node.is_local()` decides;
  everything else is a peer. llama-swap runs on the host machine
  (`swap_manager.get_host()`), not necessarily the master role.
- **Machine identity = persistent `agent_id`, then NIC MAC; never IP.**
  The agent reports `agent_id` plus its real best-link NIC MAC in `/info` and
  the UDP discovery payload. `rpc_manager._sync_machine_ip()` (ARP) and
  `discovery.reconcile_machine_ips()` (agent UDP, matched by `agent_id` first)
  heal IP, MAC, and agent_id, reissue the peer cert on an IP move, and repush
  swap scripts. Duplicate IPs (two different MACs answering one address) are
  infrastructure conflicts, not healable. Code that targets peers must tolerate
  a stale config IP.
- **RPC numbering has ONE source of truth:** `rpc_manager.compute_rpc_map()`
  (and its mirror `_rpc_legend`). Peer order = `--rpc` order; per peer,
  GPUs by index then CPU iff RAM selected. The visualizer resolves
  `RPC<N>` backend tokens via `/api/rpc-map` — never add a second
  numbering scheme.
- **Model variants share the base model's GGUF filename.** Any code mapping
  filename → servers (`buildFlowModelMaps` in app.js) must not let variant
  data overwrite base-model keys — this caused wrong machines to light up
  in the visualizer once.
- **Device tokens are vendor-prefixed:** `CUDA0/1..`, `ROCm0..`, `SYCL0..`,
  plain `Metal` (no index) for Apple. `src/gpu_vendor.py` owns this; don't
  hardcode `CUDA`.
- **Flags live in three synced views** in the model editor: common inputs
  (`#flag-ctx-size`, `#flag-cache-k/v`), chip rows (`#flags-container`),
  raw text (`#flags-text`). Editing any one must sync the others live
  (see `setCtxViews` / `setKvCacheViews` / `upsertFlagTextLine` in app.js).
  ctx-size also answers to the `--c` alias.
- **Sched events are anonymous.** GGML sched log lines carry no model id;
  attribution in `handleSchedEvent` uses freshest-streaming-model policy.
  RPC backend tokens are matched against `/api/rpc-map` — unknown ids
  light nothing (no modulo guessing).

## OS coverage (linux / windows / macos)

The app runs on any of the three; peers can be any mix. When touching
anything that runs shell commands:

- **There is no SSH or remote-shell transport.** Every peer operation is a
  typed peer-agent HTTP call (`/rpc/*`, `/llama/*`, `/files/*`,
  `/service/*`, `/install/*`, `/metrics`, `/system/*`). Do not add SSH,
  sshpass, paramiko, or a remote shell command path.
- Windows agents use PowerShell/CIM internally; `%USERPROFILE%` is
  expanded by the agent/installer, never by a remote cmd.exe shell.
- macOS has **no pgrep, no pkill, no setsid** — use port probes /
  `killall` / `ps -axc -o pid,comm` / nohup. Grep for `os_type == "macos"`
  before assuming a POSIX branch is fine.
- Local process exec: Windows needs `shell=True` string commands or
  `Popen` with `creationflags` (DETACHED_PROCESS); POSIX uses
  `["bash","-c",cmd]` + `start_new_session=True`. Never pass a LIST with
  `shell=True` on Windows (cmd.exe list2cmdline mangles quotes).
- Port-targeted process kills must anchor the port with a trailing space
  (`-p $port `, and PowerShell `' ' + $CommandLine + ' ' -like '* -p N *'`)
  so 5109 never matches 51096.
- llama.cpp prebuilts: Linux CUDA builds need glibc ≥ 2.38 (Ubuntu 24.04+);
  Vulkan builds only 2.34. `llamacpp_installer.py` probes `ldd --version`
  and falls back Vulkan-first. POSIX tarballs need `--strip-components=1`
  (they nest in `llama-<tag>/`); Windows zips are flat.
- **Linux arm64 prebuilts (Raspberry Pi) need glibc ≥ 2.38** — CPU,
  Vulkan and CUDA arm64 assets are all built on Ubuntu 24.04. Bookworm
  (2.36) must source-build; `prebuilt_blocker()` handles this. A Pi is a
  CPU-only RPC peer (`ggml-rpc-server` exposes one `CPU` device). Arch is
  resolved by `resolve_arch()` before asset/glibc decisions because a
  fresh machine has no `detected.arch`; hardware detect persists `arch`
  and `board` (from `/proc/device-tree/model`) and must merge, not
  replace, the existing `detected` dict. Release assets:
  `...-linux-arm64`, `..._arm64.deb`, `llama-peer-agent-linux-arm64`.

## Config / state model

- `config/machines.yaml`, `config/groups.yaml`, `config/models/*.yaml` are
  YAML CRUD'd at runtime — hand edits are fine but the running app holds
  its own in-memory state; don't edit while it's serving without restarting.
- Model paths use `store://` aliases (`config/stores.yaml` maps alias →
  real path per OS) — never store absolute model paths.
- **Secrets**: HF token + peer-agent tokens live ONLY in the Fernet vault
  (`.env`, git-ignored). Generated scripts read `AGENT_TOKEN_<NAME>` from
  the `swap-secrets.env` sidecar. Never bake a token into YAML, generated
  scripts, or API responses (`agent_token_set` flags only). There are
  injection tests (`test_shell_injection.py`, `test_script_injection.py`)
  — flag values are `shlex.quote`d; keep it that way.
- Generated scripts are chmod 0700, vault `.env` 0600 — don't loosen
  permissions or write secrets at world-readable paths.
- User-visible strings/comments in this codebase are often load-bearing
  documentation (long "why" comments citing llama.cpp internals). Preserve
  them when editing; add one when you learn a non-obvious upstream fact.

## Gotchas

- **Stored chat history keeps the NEWEST `_MAX_HISTORY` messages.** `_clean_messages`
  must slice `messages[-_max_history():]`, never `[:N]` — the old head slice kept
  the oldest turns and silently dropped recent ones once a chat passed the cap,
  so reopening a long chat lost what was just said. The cap is
  `FARM_ASSISTANT_MAX_MESSAGES` (default 400).
- **Host deps live on the app machine, not peers.** `src/host_deps.py` +
  `routes/host_deps.py` (`/api/host-deps`, `/api/host-deps/{id}/install`)
  resolve Docker/Node/uv/pipx/git for the host OS/distro/arch. Peer engines
  stay on the agent path (`/api/tools/install`). `compat._docker` delegates to
  `host_deps.docker_available()` — keep that single truth. Install recipes are
  static per-OS strings (no user input interpolated).
- **Companion harness list exposes `connected` (canonical) and `online` (alias).**
  `companion_harness.harnesses()` returns both because the Go TUI struct read
  `online` while the API only returned `connected`, so the TUI always showed
  companions "offline" even when jobs worked. Keep the alias if you touch the
  field.
- **Memory is per person (`src/memory_spaces.py`), never shared.** No
  `memory_pools`: each person has their own brain, collections and vault
  space `People/<person>/`; agents and code indexes too. Only an admin with
  the Unrestricted chip browses everyone's memory (management pages); chats
  always recall the caller's own memory.
- **Skills URLs use DERIVED tokens**, not API keys: `/skills/k/<hmac>` where
  HMAC uses `settings.skills_token_secret`; raw keys in the path are rejected.
  Prefer header auth (`Authorization: Bearer`). Never put an access key in a
  URL (logs/referrers/history).
- **Qdrant is proxy-only** (`/api/addons/qdrant/proxy`): exact point-ID activity
  comes from proxy responses/write bodies; direct `:6333` calls are untracked.
  Internal `farm_addons.qdrant.request()` re-enters that public endpoint with
  the caller's auth (point paths only; `track=false` for the visualizer's own
  projection reads), so app use and external clients share one tracker. Do not
  add a second internal tracker. Writes bump `data_rev` so open visualizers refresh.
- **Obsidian activity is a poll watcher** (`obsidian_watch.py`): `workspace.json`
  `lastOpenFiles` = reads, `.md` mtime = writes. It runs only while Obsidian is
  running; `inotify` is not used (does not work on CIFS/SMB).
- Two config copies exist: `config/` (source of truth) and whatever the
  app pushed to the swap host (`~/.config/llama-swap/`) — don't hand-edit
  the pushed one, it gets overwritten on next launch.
- `config/machines.yaml` machine `id` and `name` can DIVERGE (historical
  rename: id `aibox2`, name `aibox3`). Nearly all code keys on `name`.
  Don't assume they're equal, don't "fix" one without the other.
- `rpc_manager._render_rpc` output is a bash f-string: literal `{`/`}`
  for the generated script must be written `{{`/`}}`. Easy to confuse
  with PowerShell `{ }` inside the same string.
- llama-swap's log endpoints replay buffered history on connect — any new
  consumer of `/logs/stream/*` must prime silently (~1.5s) before
  forwarding, or old activity flares up the UI on every page load.
- **Legacy Jetson/Tegra = CPU-only.** The peer agent reports
  `gpu_unsupported`/`cpu_only` when the board is Jetson/Tegra and the
  installed CUDA is < 11 (JetPack 4.6 = CUDA 10.2, no `cuda_bf16.h`, C++17
  nvcc). The farm must force `gpu_vendor: cpu`, empty GPU chips and a
  source build — never add Tegra CUDA detection. Orin/Xavier on JetPack 5
  (CUDA ≥ 11) is not blocked. Source builds on gcc 7 need `g++-8` +
  `-lstdc++fs`; `peer_agent/build.py` picks g++-8+ and can download a
  portable CMake when the distro one is < 3.14. The agent installers
  bootstrap Python 3.11 with the **musl** uv build (gnu uv needs glibc
  2.28; Jetson is 2.27) and create a **seeded** venv so `/agent/update`
  (`python -m pip`) works.
- **Testing the first-run walkthrough on an existing install:** set
  `FORCE_SETUP_WIZARD = True` in `src/setup_state.py`, or launch with
  `FARM_SETUP_WIZARD_FORCE=1`, then restart the UI. The walkthrough opens
  for an admin despite `setup_wizard_done: true`; the override never
  changes users, the marker, or storage. Leave the constant False in
  committed code.
- **First-run walkthrough state:** `auth_bootstrap` writes
  `setup_wizard_done: false` only for a genuinely fresh install (no logins
  and no keys). `/api/setup/complete` sets it true; `/api/setup/status`,
  `/api/setup/storage` drive the storage step. Never reset the marker on
  existing installs (that would re-prompt them); System → Setup guide
  reopens it client-side. That tab is admin-only; it can jump to any of the
  8 walkthrough steps (Storage, Engines, Model, Access, Addons, Harness,
  Ready) and includes inline recommended group, starter Skills/MCP/prompts,
  Qdrant/terminal, and Harness-default actions. The account step is the existing
  `/api/auth/bootstrap` form, not a second wizard.
- **Model paths for a launch must go through `model_sync.resolve_model_path()`**
  (it applies the target machine's `model_dir` / the opt-in
  `model_sync.default_dir` only when `storage_mode: sync`; in the default
  `storage_mode: shared` it must resolve to the shared store). A raw `path_resolver.resolve_for()` at a
  launch site will disagree with the model-copy job. The copy targets the
  machine that runs `llama-server` (`swap_manager.deployment_launch_mode`),
  not every server. Only the main GGUF is copied; mmproj/draft companions
  still require the shared store. New agent endpoints `/files/read`
  (stream) and `/files/write_bin` (stream) are root-confined and
  token-authenticated; keep that invariant.
- **`detected` must be MERGED, never replaced.** Hardware detect and the
  120 s watcher (`routes/hardware.py`) both write it from live stats, which
  do not carry `arch`/`board`/`driver_version`. Replacing the dict wiped a
  Pi's identity (Linux icon regression, wrong prebuilt gate) and floored
  sub-GB RAM to 0. Use `stats_collector.ram_gb()` for RAM (0.4 GB stays
  0.4). Any new writer must merge into the existing dict.
- **CPU/RAM-only placements are first-class**: model chips are
  `<machine>-RAM`, exposure mode `ram`, launch `-ngl 0`; `rpc_manager`
  gives a GPU-less peer its own `cpu` RPC group. `tuner.estimate` falls
  back to a RAM budget (`_cpu_ram_budget`) when no accelerator chips are
  selected — don't reintroduce a GPU-only early raise there.
- Ports: rpc-servers get deterministic per-model ports from
  `_model_rpc_port` (51000–51499); they are NOT rolled. `_roll_port_if_busy`
  is for llama-swap/llama-server HTTP and remote-local proxy ports. Windows
  excludes Hyper-V/WSL reserved ranges. Base 50052 is legacy.
- Current `_peer_server_groups` returns ONE `"all"` group per peer (GPUs +
  CPU when RAM is selected). Older docs/comments describing separate GPU and
  CPU groups are stale.
## 2026-12-02 companion/plugin/cloud/UI update

- **Harness transport:** WebSocket is the primary companion channel
  (`/api/assistant/companion/harness/ws`) with HTTP long-poll fallback. Presence
  now stays live through long polls (`polling_until`) and plugin events are
  pushed over the socket. Keep both transports compatible.
- **Per-chat desktop context:** chat records store `workspace` and `harness_id`;
  opening a chat restores them and locks the harness workspace for that chat.
  Companion defaults to home when unset and exposes a menu workspace switcher.
- **Plugin pipeline:** Farm Addons stores zip/URL/path/npm plugins. Companions
  install declared deps locally with `--ignore-scripts`, skip `@opencode-ai/sdk`
  and `@opencode-ai/plugin` deps, and use adapter shims (OpenCode runtime is not
  required). Function-style plugins, commands, session IDs, core events, toasts,
  tool hooks, and worktree events are supported; TUI/full runtime is not.
- **Plugin grants:** access keys have `plugins: null | [ids]`. Enforcement is in
  `addons_plugins.plugin_bundle`, `_filter_plugin_catalog`, Harness config, and
  the installed-plugin fallback. The Access editor is a paginated modal
  (Basics/Models/Tools/Memory) and uses in-app confirmations, not native
  `window.confirm()`.
- **Ollama Cloud:** keys/model lists/context are per access-key identity;
  legacy global key migrates to the admin identity. Cloud models are excluded
  from the general model grant grid. Context comes from Ollama `/api/show`;
  concurrency reserves one slot for chat, each request gets full model context.
- **Harness behavior:** full-width vertical messages; Markdown is optional and
  structured short paragraphs/lists are preferred; ask_user always offers 2+
  choices plus free text; prose offers are not auto-modalized; tool rounds are
  uncapped by default; tool-call arguments stream live.
- **Artifacts:** merge sandbox + companion workspace artifacts; companion list
  cached; desktop batch delete and ZIP; bulk UI uses Select/All mode.
- **Chats:** New chat always creates history; deleting does not auto-create;
  selection mode uses top Select/All and shared Export/Delete.
- **Performance:** assistant config cached ~2.5s; cloud contexts refresh in
  background; chat open and harness switching avoid full-config waits.
- **Android companion:** resume hook refreshes chats/messages/harness/tasks/
  artifacts/agents; first message save completes before generation so
  backgrounding cannot lose the chat. Bulk chat delete is one request.

## 2026-12-03 prompts, access surfaces, LSP, staging

- **Access groups:** `access_groups` in `settings.yaml`; keys carry
  `groups: [id]`. Group grants are defaults for absent key fields; explicit
  key fields (including empty lists) win. `New key here` and the key editor's
  **Apply group defaults** copy a group's grants into the key for editing.
  Group and key editors share the paginated Basics/Apps/Models/Tools/Memory
  modal.
  Helpers: `access.access_groups`, `access._merge_group_grants`.
- **Surface gates:** keys/groups now carry `assistant`, `addons`, and
  `catalogs`, and `surfaces` (`tests`, `serve`, `logs`, `code_terminals`,
  `machines`, `groups`). `access.features_for_record` and
  `access.feature_denial_for_path` are enforced by `IpGateMiddleware`;
  `/api/auth/me` returns `features` so the UI hides disabled tabs/cards.
  `catalogs` is sub-gated by the matching addon. Do not rely on UI hiding alone.
- **Prompt library:** `farm_addons/prompts.py`, `routes/addons_prompts.py`,
  `routes/prompts_host.py`. Storage is `config/farm_addons/prompts/`; owner
  metadata in `prompt_owners.yaml`. Catalog is PromptMD (public Supabase,
  cached 5 min) with page/search/category/industry/usecase/sort. Hosted
  catalog is `/prompts` + `/prompts/k/<derived-token>`. Prompt bodies are never
  injected into ordinary chat; installed prompts are slash commands expanded
  only on `/slug`. Settings key: `prompts`.
- **Harness tools:** `skill_create/update/delete` reuse the Skills store and
  pass the `skill_write` permission gate (Ask by default). `skill_curate`
  returns duplicate/stale/weak-description proposals without mutating skills.
  `search_sessions` searches the caller's saved chats. Memory nudges fire every
  10 user turns when a collection is configured.
- **LSP:** companion owns real JSON-RPC language-server integration
  (`desktop/lib/lsp.js`), exposed to the farm as `lsp_symbols`,
  `lsp_workspace_symbols`, `lsp_definition`, `lsp_references`, `lsp_hover`,
  `lsp_diagnostics`. Auto-detects typescript-language-server,
  pyright-langserver, gopls, rust-analyzer, clangd. Regex
  `code_outline/code_symbols/code_references` remain fallback.
- **Decision model:** Harness settings now persist `decision_model` (saved,
  not yet used by normal chat turns).
- **Scheduler:** due/event jobs are scheduled concurrently with a semaphore;
  event triggers no longer block chat save/create/delete.
- **Staging:** `staging` branch is the integration branch. Push staging builds
  a `stage-*` prerelease with installers and never touches `release-*` or
  `main-latest`; site staging builds a `site-stage` artifact. Manual
  `Promote staging to main` opens/merges the PR. See `docs/staging.md`.
- **Onboarding:** Settings no longer owns Setup guide; it is a separate
  admin-only System tab. The 8-step modal configures Access groups, starter
  Skills/MCP/prompts, Qdrant/terminal, and Harness defaults inline without
  leaving the modal. Keep the walkthrough and `docs/setup.md` in sync.
- **Tests:** add `tests/test_access_groups.py`, `tests/test_prompts.py`,
  `tests/test_session_search.py`, `tests/test_skill_curator.py`. Companion has
  LSP tests with a fake server and `tools/coding-eval.js`. Keep
  `node --check` for `lib/lsp.js`.

## 2026-12-05 compaction, agent bus, final review agent

- **Summarization compaction:** `_compaction_split`/`_assemble_compacted` +
  `_compact_with_summary` in `src/routes/assistant.py`. Dropped turns are
  summarized by the active model into a rolling summary persisted on the chat
  (`summary`, `summary_upto`, `summary_anchor`); `context_compaction` setting
  is `summarize` (default) or `truncate`; errors fall back to truncation.
  `_normalize_store` must keep the summary fields. Never mutate stored messages.
- **Agent bus:** `assistant_agents.send_message`/`drain_messages`/
  `drain_orchestrator`; tools `message_agents`/`read_agent_messages`
  (kind `agent_bus`). Delivered at round boundaries; no self-echo; cross-run
  rejected; sub-agents get messaging but not spawn.
- **Final review agent:** cards that changed files spawn a `code-reviewer`
  bound by `review_card_id`; its `board_verdict` applies
  `assistant_board.apply_verdict` — PASS lands (`done`), FAIL blocks.
  `_run_review_agent` is separate from `_run_board_card_agent` (no recursion)
  and fails closed. Review fields live on the card (`review_state`,
  `review_verdict`, `review_text`, `diff_text`, `reviewer_agent`); `board_retry`
  clears them.
- **Tool-trace live bug:** `_asstSegmentsHtml` must pass `seg.row || seg` — the
  live final rebuild stores `{type:"tool", row}` while persisted segments are
  flattened; passing the wrapper made every tool render as running.

## 2026-12-05 external harness backends (Cloud Harnesses)

- `src/harness_backends.py` = backend definitions vs per-host instances; `resolve`
  refuses (`harness_offline`/`backend_not_granted`/`backend_auth_required`/
  `backend_unavailable`/`capability_missing`) and never falls back. `auth:"unknown"`
  is accepted (passive detection), `signed_out` refuses.
- `src/assistant_acp.py` = ACP v1 client (transport-agnostic) used for master-hosted
  agents and event mapping. Companion-hosted agents run the bridge in
  `desktop/lib/acp.js`; the farm sends `backend_*` jobs (args under `args`) and
  receives `job_event` frames via `companion_harness.dispatch_job_event`
  (`enqueue_job(on_event=...)`).
- Chats store `backend` + `acp_session_id`. Composer **Harness** selector sends
  `backend`; first external turn pins it. External path lives in
  `_external_backend_chat`; approvals reuse `_ask_raw` → `/api/assistant/answer`;
  only Full bypass auto-approves. Resume via `backend_session_attach`.
- Anti-ban: no credential sharing/probing/relay/resale; official ACP adapter only.

## 2026-12-05 harness MCP + TUI backend

- External ACP sessions receive the Farm Addons MCP endpoint: the companion
  builds an HTTP `mcpServers` entry (`plain :8198/mcp`, Bearer = its own key)
  when `backend_session_new` sets `mcp_farm:true`; the farm never sends the key
  back. Requires Claude Code ≥ 2.1.328.
- TUI: `/backend [id]` sets the chat's external harness; `backend` is sent in
  the chat body and shown as `⇄ <id>` in the header. Chat JSON now carries
  `backend`.

## 2026-12-06 ACP native-tool parity, usage, Ask User

- `farm_addons/aggregator.py` now builds a native-tool catalog from
  `routes.assistant._assistant_tool_specs` and exposes missing native tools to
  MCP/ACP as `farm_<name>`; the catalog is cached ~30s per token. Native
  `mcp_*` tools are skipped because upstream MCP tools/resources/prompts are
  already served by the farm endpoint.
- `routes.assistant._execute_dispatch_tool` is the shared dispatcher for native
  tools (board/kanban/agents/automation/decision/todos/ask_user plus the
  `_execute_tool_text` kinds). The MCP bridge calls it with a synthetic request
  and a question queue; FS/terminal/plugin/authoring approvals publish through
  the Harness settings SSE and resolve via `/api/assistant/answer`.
- `farm_ask_user` is an explicit MCP tool; cloud harnesses must use it instead
  of asking in prose. `farm_board_verdict` is explicit.
- Docs tools: native specs always include `docs_list`, `docs_search`, and
  `docs_read` (kind `docs`) from `src/help_docs.py`. ACP mirrors them as
  `farm_docs_*`. `asset_dir()/docs` is bundled by `packaging/app.spec` and the
  source wheel, so packaged installs can read the same docs.
- `GET /api/assistant/usage/summary` (60s cache; `?refresh=1`) returns farm
  request windows, Harness daily tokens, admin Ollama balance/24h, and
  OpenRouter/DeepSeek balances; unsupported providers return `not_exposed`.
  The web Harness shows selected-provider usage inline and the provider modal
  shows usage + loaded-model cards; the TUI does not yet show provider balances.
- ACP `usage_update` metadata is forwarded as `usage` SSE: `used`/`size`,
  `_meta.quota`, `_claude/rateLimit`, `cost`, and Kiro metadata. The selected
  harness usage line appears after the first turn; the modal is selected-context
  only (harness/provider/farm), while Client config Details shows all sources.
- Staging promotion: auto-promote waits for all checks, groups duplicate check
  runs, ignores intentional cancelled/skipped duplicates, then opens/reuses the
  staging→main PR and enables auto-merge. `PROMOTE_TOKEN` is required.
  `ALLOW_UNSIGNED_MACOS=1` runs unsigned macOS jobs; remove it before signed
  production Mac releases.

## 2026-12-05 farm-hosted ACP backend

- `src/harness_local.py` detects ACP agents on the master and advertises a
  synthetic `farm-host` harness; `_harness_backend_status` and
  `_external_backend_chat` append it to the harness list.
- When the chosen instance is `farm-host`, `_local_backend_stream` runs the
  agent over stdio with `assistant_acp` + `LocalAcpTransport`, a strict env
  allowlist (no FARM_* secrets), and the Farm MCP endpoint `127.0.0.1:8198/mcp`.
- Detection is cached 60s; do not run it on the hot path uncached.

## 2026-12-05 memory brain foundation (feat/memory-brain)

- **Sub-agent compaction (turn-aware).** `_compact_agent_messages` +
  `_agent_turn_blocks` in `src/routes/assistant.py` compact a sub-agent's live
  `convo` under the model's per-slot context. Whole assistant→tool turns stay
  atomic, so a `tool` message is never orphaned. Before dropping, the prefix is
  flushed via `_flush_agent_context` (episodic record, `session=run`,
  non-promotable) and a bounded copy is kept on `agent["context_summary"]`.
  `assistant_agents.add_message` caps the persisted transcript (400 messages /
  60k chars). The stored chat is never mutated.
- **No durable memory writes from sub-agents.** `_assistant_tool_specs` gives
  `for_subagent=True` callers `search_memory` only; `save_memory` is main-chat
  only. Durable promotion belongs to the chat and (planned) the gated
  consolidation pass — a worker that can save is a poisoning vector.
- **Memory brain (new).** `src/farm_addons/memory_brain.py` = file-first,
  human-inspectable memory: curated core markdown blocks with hard char limits
  and pre-image history, append-only daily JSONL episodes, a derived
  rebuildable SQLite FTS index, origin/session provenance, a structural
  promotion gate (untrusted/system and run/cron/heartbeat sessions never
  promote facts/preferences/decisions), deterministic uuid5 ids, and Jaccard
  supersede. Qdrant/Obsidian are optional backends (planned); the file store
  always works. See `docs/memory-brain.md`.
- **Board auto-dispatch trap.** New boards default `auto_dispatch=true`, so
  lead-authored tracking cards WILL be dispatched by the scheduler. Call
  `assistant_board.set_setting(owner, board, "auto_dispatch", False)` before
  using a board purely as a plan/tracking board.

## 2026-12-05 memory brain phases 2–4

- **Board → episodic memory.** `assistant_board._episode` writes a bounded,
  redacted episode on `complete_card`, `apply_verdict`, `land_card`, and
  `fail_card` (scope `board:<chat_id>`, `origin=agent`, `session=run` →
  non-promotable). Best-effort; it never blocks or fails a board write.
- **Durable agent bus.** `assistant_agents.send_message` also persists each
  message as a run episode (`scope run:<run_id>`, kind `note`). The in-process
  bus stays the delivery path; memory is the durable thread.
- **Chief of Staff.** `src/assistant_chief.py` + `agents/team/chief-of-staff.md`.
  Deterministic `status`/`render`, private `directive` (decision @
  `private:<owner>` + bounded `standing_orders`), and a background tick
  (`start`/`stop` in `app.py`) that reclaims stale leases, raises deduped
  notifications, and consolidates memory hourly. Main-chat tools `chief_status`
  and `chief_directive`; routes `GET /api/assistant/chief` and
  `POST /api/assistant/chief/directive`; Agents-toolbar Chief button.
  No model call on the tick path.
- **Key-level memory scopes.** `access_keys.<key>.memory_scopes` (exact or
  `prefix:*`, `*` = all) normalizes into the key record. `_assistant_tool_specs`
  carries it as `allowed_scopes`; `_scope_allowed` filters the base scopes and
  gates `save_memory` — default-deny for scopes outside the key grant.
- **Still planned:** LLM review/escalation lane, hard token-budget enforcement,
  optional Qdrant/Obsidian mirrors, Access-UI editor for `memory_scopes`, and
  the procedural learning loop.

## 2026-12-05 brain operations: budget, decisions, learning, backends

- **Token ledger + swarm gate.** `src/assistant_budget.py` stores per-owner/day
  `{prompt,completion,calls}` under `state_dir(owner)/budget.json`.
  `FARM_DAILY_TOKEN_BUDGET` is the 0 = unlimited default. `assistant_agents._run`
  refuses a spawn over budget; `_finish`, the chat turn, and the chief review
  record usage. `brain_budget` / `POST /api/assistant/budget` set the cap.
- **Async decision queue.** `src/assistant_decisions.py`: question + options +
  TTL + optional default, notification on ask, `answer` writes a private
  decision, `sweep` expires and applies the owner-authorised default. Tools
  `chief_ask`/`chief_decisions`; routes `/api/assistant/decisions*`; the Chief
  panel answers them.
- **Chief autonomy + review.** The tick auto-retries blocked cards (cooldown,
  attempts-gated), sweeps decisions, consolidates hourly, and runs a budgeted
  cadence review (`FARM_CHIEF_REVIEW_SECONDS`, default 6 h) through the
  patchable `_review_completion`. The plan goes to notifications + private
  memory. No key / nothing to review / over budget → no call.
- **Optional backends.** `src/farm_addons/memory_backends.py`: explicit
  `qdrant_sync` rebuild and `qdrant_import` (proxy-only), plus `obsidian_write`
  mirror behind `FARM_MEMORY_OBSIDIAN=1`. Never on the hot write path.
- **Procedural learning.** `src/assistant_learning.py`: candidates from
  successful episodes, structural gate (name/description/body/secret/dedupe),
  explicit `promote` → `skills.create_skill`. Tools `learning_*`; routes.
- **Deep recall.** `memory_brain.deep_recall` scans the raw episode files when
  the FTS lane misses; main-chat `_recall(deep=...)` uses it.
- **Access UI scopes.** `access_keys.<key>.memory_scopes` is editable in the key
  editor Memory step, normalized in `views.py` and enforced by `access.py`.
- **Remaining:** a behavioural (model-scored) evaluation for learned skills and
  per-model budget refinement.

## 2026-12-05 brain UI + live-path hardening

- **Harness → Settings → Memory** now surfaces the brain: file-store stats,
  today's token budget (owner + per-model), granted scopes, set-budget,
  "Rebuild Qdrant index", "Import legacy", and learned-skill staging/promotion.
  Copy is tool-driven, not auto-recall; the collection controls still manage the
  selected Qdrant collection only.
- **Farm Addons → Memory** hub shows a read-only Harness brain stat/card and
  states that Qdrant is a derived index and Obsidian a mirror.
- **`qdrant_sync` hardening:** indexes only `active_records`, prunes
  `inactive_ids` from the collection, refuses a collection whose vector size
  differs from the embedding model, and the `brain_sync` tool now carries
  `c.collection` (it no longer defaults to the hashed owner collection).
- **Chief review targeting:** `_target` resolves the gateway, Ollama Cloud, or
  `prov:` provider (base/key/model) and `_review_completion` uses
  `_openai_chat_url`, so cloud/provider chat models work.
- **Per-model budget:** `assistant_budget` records a per-model breakdown, adds
  per-model caps, and the sub-agent spawn gate checks the agent's model.
- **Learning gate:** `promote(model_eval=True)` adds an optional model-scored
  rubric review (budget-gated) on top of the structural gate; it falls back to
  structural when no model target resolves. Execution-replay eval is still a
  separate, larger harness.

## 2026-12-05 automatic learned-skill scan

- `assistant_learning.auto_scan(owner)` is a throttled (1 h, `FARM_LEARNING_AUTO_SECONDS`)
  proposal pass; `propose()` remains the explicit primitive. `/api/assistant/brain`
  and `/api/assistant/learning` now use `auto_scan`, so the Memory pane fills
  candidates without a button.
- `assistant_chief.tick` calls `auto_scan` (throttled) per owner; the chief loop
  also runs `assistant_learning.sweep_all()` hourly over Assistant owners, so
  users with no auto-dispatch board still get automatic staging.
- The Harness → Settings → Memory "Scan episodes" button is removed; the pane
  says scans run automatically and only the promote action remains.

## 2026-12-05 learned-skill candidates move to the Skills page

- Harness → Settings → Memory no longer renders the Learned skills block; the
  pane is brain stats/budget/scopes + Qdrant index controls only.
- Farm Addons → Skills has a "Learned skill candidates" card (auto-scanned)
  with Promote/Dismiss, beside Installed skills. `loadAddonsSkills()` also calls
  `loadAddonsLearning()`, so the list loads with the page.
- `assistant_learning.dismiss()` + `POST /api/assistant/learning/{id}/dismiss`;
  promote reloads the installed skills list.

## 2026-12-05 formal memory evaluations

- `src/memory_eval.py` + `scripts/memory_eval.py`: LongMemEval, LoCoMo, and a
  generic adapter; ingests into a throw-away owner with `eval:<case>` scopes
  through the real write/recall paths; reports recall@k, token-F1/exact,
  optional model answer/judge, tokens, and latency; writes JSON + Markdown.
- `memory_brain.remember(created=..., unique=...)`: historical timestamps for
  datasets and a unique-episode mode that skips near-duplicate supersede.
- Datasets are not vendored; `docs/memory-evals.md` has download commands,
  schema notes, commands, ablations, and the vendor-comparability caveat.
- CI uses tiny synthetic cases only (`tests/test_memory_eval.py`), no model or
  network. Full runs are opt-in; `--answer model` needs `--owner`.

## 2026-12-05 temporal graph, tiny reranker, eval ablations

- **Bi-temporal entity graph (derived).** `memory_brain` gains `entities`,
  `entity_aliases`, `fact_edges`, and `remember(subject=,predicate=,object=,
  valid_from=,valid_to=)`. A newer fact for the same subject+predicate closes
  the prior edge and `mem` row (`valid_to`, `superseded_by`). `recall(as_of=)`
  filters by validity; `graph_recall(query, as_of=, hops=)` does entity seeding
  + bounded hop expansion. `rebuild_index` rebuilds the graph; the files remain
  canonical. (Entity resolution is exact canonical + alias table today; LLM
  extraction will feed structured facts.)
- **Optional tiny reranker.** `src/farm_addons/rerank.py`: ONNX cross-encoder at
  `FARM_RERANK_MODEL` (`model.onnx` + `tokenizer.json`, e.g.
  `ms-marco-MiniLM-L-6-v2`), lazy/CPU, lexical fallback; no model vendored.
- **Eval ablations.** `src/memory_eval.py` / `scripts/memory_eval.py` add
  `--graph`, `--hops`, `--rerank`; retrieval fuses FTS/deep/graph with RRF then
  reranks. Reports record the config. Tests cover as-of graph, supersede,
  rebuild, lexical rerank, and graph+rerank retrieval.

## 2026-12-05 brain end-to-end: scope recall, extraction, ONNX

- **Board/run episodes are recallable.** Main-chat `search_memory` now includes
  `board:*` and `run:*` scopes; `memory_brain` supports exact + `prefix:*` scope
  filters across recall, deep recall, active records, and `graph_recall`.
- **Structured `save_memory`.** Optional `subject`, `predicate`, `object`,
  `valid_from`, `valid_to`; ISO/epoch parsing; writes graph edges.
- **Fact extraction.** `farm_addons/memory_extract.py` turns trusted episodes
  (origin owner/agent) into structured facts at `org:<owner>` with
  `origin=agent, session=consolidation` (system-only promotion path),
  confidence gate, dedupe/supersede, budget. Triggered hourly by the chief tick
  + an Assistant-owner sweep; manual via Settings → Memory, `brain_extract`,
  or `POST /api/assistant/brain/extract`.
- **ONNX reranker is live.** `onnxruntime` + `tokenizers` in requirements; the
  default `config/farm_addons/rerank` (Xenova ms-marco-MiniLM-L-6-v2 ONNX)
  auto-detects; `rerank_mode` reports onnx. Lexical fallback remains.
- **Smoke test:** `scripts/brain_smoke.py` proves as-of/supersede, board/run
  recall, rerank, extraction, and eval in one command.

## 2026-12-05 as-of recall from chat

- `search_memory` accepts optional `as_of` (ISO/epoch); `_recall` uses it for
  both the index (`recall(as_of=)`) and the temporal graph
  (`graph_recall(as_of=)`), so chat can answer “what was true then”.
- Prompt guidance tells the model to pass `as_of` for historical questions.
  Test covers old vs current facts on the same subject/predicate.

## 2026-12-05 first-run asset fetch + extraction model

- **No bundled weights.** The ONNX reranker is fetched on demand: Settings →
  Memory → **Download ONNX model** (admin only) or
  `POST /api/assistant/brain/rerank/download` (`{force:true}` to refresh).
  `rerank.download()` streams the Xenova ONNX + tokenizer into
  `config/farm_addons/rerank`, validates size, and resets the loader.
  `onnxruntime`/`tokenizers` remain the only added runtime deps; upstream model
  licensing applies.
- **Extraction model.** New `extract_model` setting + **Extraction model**
  picker in Settings → Memory (default Same as chat); `memory_extract` resolves
  it via `assistant_chief._target(owner, model=...)`. `GET
  /api/assistant/brain` reports `extraction.model`, `retrieval.rerank_dir`, and
  `retrieval.can_download`.
- Tests cover the setting, model override, loader reset, and UI markers.

## 2026-12-05 TUI memory parity

- `/memory status|extract|download` in the TUI; `memoryActionCmd` reads
  `GET /api/assistant/brain`, runs `POST /brain/extract`, and fetches the
  optional reranker (`POST /brain/rerank/download`).
- Settings modal gains **Temporal graph recall**, **Rerank recall**, and an
  **Extraction model** picker (Same as chat or a chat model), persisted through
  the existing `/api/assistant/settings` save path. `/help` updated.
- Board bulk select/delete remains web-only; the TUI keeps single-card/board
  delete.

## 2026-12-06 security hardening (fix/security-hardening)

- **Admin-by-default writes.** After the surface check, `IpGateMiddleware`
  calls `access.admin_denial_for_path`: non-admin keys may only send
  POST/PUT/PATCH/DELETE to the user routes and surface operations listed there
  (403 otherwise). A new mutating route is admin-only unless you add it to
  that allowlist on purpose. `/api/fs/*` is admin-only for reads too.
- **Cross-site cookie check + headers.** Cookie-authenticated writes and
  WebSockets with a foreign `Origin` get 403/1008
  (`access.cross_site_cookie_request`); proxies must forward `Host` or
  `X-Forwarded-Host`. Responses carry nosniff, Referrer-Policy and a CSP with
  `frame-ancestors 'self'`. `renderMarkdown` uses marked only with DOMPurify.
- **Sessions/logins.** Vault stores `WEB_SESSION_H<sha256(sid)>`, never the
  raw sid; logins purge expired/legacy entries and are throttled per IP and
  per user (`routes/auth.py`, `_login_*`). Tests reset the throttle in
  conftest.
- **Vault key file.** `FARM_SECRET_KEY` is no longer in `.env`; it lives in
  `secrets_vault.vault_key_path()` (per-install 0600 file in the OS config
  dir, `FARM_VAULT_KEY_DIR` overrides). Tests point that at a temp dir — never
  let a test write into the real config dir.
- **mTLS = loopback.** With `rpc_security: mtls` the agent binds
  ggml-rpc-server and remote-local llama-server to 127.0.0.1; remote-local
  llama-swap proxies go through `rpc_tls` HTTP routes (rebuilt per
  `launch_plan`).
- **Signed updates.** App/agent wheel and agent-binary updates must match the
  Ed25519-signed `SHA256SUMS.txt` (`src/release_verify.py`, key built in; a
  test keeps it equal to `release-signing-public.pem`).
- **Push backups** skip unchanged files and the secrets sidecar, and keep the
  newest `FARM_SWAP_BACKUPS_KEEP` (10).

## 2026-12-06 single sign-on (SSO)

- `src/sso.py` + `src/routes/sso.py`: optional OIDC/GitHub sign-in that ends
  in the SAME `farm_session` cookie as password login. Password login, keys,
  farmctl, gateway and companion pairing are untouched; never make SSO a
  replacement or add a switch that disables password login (lockout safety).
- Config `settings.yaml: sso {enabled, public_url, providers[]}`; client
  secrets only in the vault (`SSO_<ID>_CLIENT_SECRET_ENC`), reported as
  `client_secret_set`. Admin UI: Access -> Single sign-on; `farmctl sso`.
- Identity = (provider id, subject), stored as `access_keys.<tok>.sso`;
  never key by email. `key_update` must keep the `sso` field or the next
  sign-in mints a second key.
- SSO login rows are `LOGIN_SSO_*` with password marker `sso$<id>`;
  `verify_password` rejects it, local usernames normalizing to `SSO_*` are
  refused, and change-password refuses SSO users.
- Flow: PKCE S256 + one-time state bound to a `farm_sso_state` cookie
  (path `/api/auth/sso/`) + nonce; ID tokens verified with PyJWT against
  JWKS, asymmetric algs only, exact issuer, aud/azp, exp/iat. Public paths are
  the regex `_PUBLIC_SSO_RE` in access.py (providers/start/callback only).
- An enabled provider must restrict who may sign in (domains/emails/groups)
  unless `allow_any` is set explicitly. Tests: `tests/test_sso.py` (fake
  IdP with a real RSA key) and `tests/test_farmctl.py::test_sso_*`.


## 2026-12-12 Cascade engine models (`cascade_tune.py`, `cascade_launch.py`, `tune_procs.py`)

- A model whose binary is `llama-cascade-server` (`cascade_tune.is_cascade_bin`) is a Cascade model; every other
  model keeps the stock paths untouched. Cascade runs standalone; the farm only taps in through the probe report
  JSON and `cascade-plan.py --json`. Never make Cascade depend on the farm.
- Tune on a Cascade model: probe every selected machine at once (the swap host locally, peers through
  `/custom/start`), plan with `cascade-plan.py`, then hand the result back. From the form it tunes the UNSAVED form
  (`TuneStartIn.model`) and returns `winner.apply` for the page to fill in; it saves and pushes nothing. Without a
  form (the models table's Tune, API, scripts) it saves the plan and pushes swap scripts. The context is the user's (form field or saved
  `ctx-size`); Tune refuses without one. Recommend placement stays the stock estimate.
- Save keeps a `cascade_plan` only while `plan.placement` (binary, machines, chips, split, ctx) still matches;
  otherwise it drops the plan AND the flags the plan added (`strip_plan_flags`).
- Per-box binary override: `llama_bins: {machine: path}` (generic, not Cascade-only); Windows boxes need it.
  Lookup order in `find_peer_bin`. Model paths on the NAS store are translated per OS by `path_resolver.resolve_for`.
- Agents up to 3.0.37 run the LAST script started on a port as the "stop" step of `/custom/start` and
  `/custom/stop` when no stop script is named: every start and stop names the do-nothing
  `STOP-noop.{sh,cmd}` (`cascade_launch.noop_stop_script`) plus a command-line match, or probes/stages start twice.
- Every process a tune starts is recorded in `tune-procs.json` (`tune_procs.track_*`); restart.sh (UI-only and
  full) and app start-up stop them all. Evict, Evict all, Stop all and Restart stop each model's peer processes
  for any engine (`swap_manager.stop_model_runtime` / `stop_all_model_runtimes`).
- One failed probe fails the tune and stops the other machines' probes at once; its last output lines go to the
  tune log. Peer probes write `probe.out` next to the script; on Windows the engine writes it itself
  (`--log-file`), as an agent-started process has no console (the engine releases a console made only for it).
- Cascade does not serve embeddings or reranking: save and Tune refuse those (`cascade_tune.check_servable`).
  mmproj (image/audio input) is allowed: the engine encodes on the main machine, and the planner budgets it on the
  main machine's last card; an engine build without media input answers image requests with a 400.
- Tests: `tests/test_cascade_tune.py`, `test_stop_cleanup.py`, `test_tune_procs.py`, `test_box_bin_override.py`.
  Never run the farm test suite while probes or speed tests run: it stops them.

## 2026-12-13 native-machine shell and skill scripts

- `_native_shell(ctx)` returns `farm`/`companion` when the chat's selected
  machine has its own shell. Such a chat gets `run_terminal` there even with
  the Terminal toggle off; the toggle only gates the Open Terminal sandbox.
  Farm-machine chats and their sub-agents must never call
  `_ensure_terminal_sync` (it starts the sandbox container).
- The `skill` tool appends `_skill_run_note`: on the farm it names the skill
  folder as `cwd`; elsewhere it says the scripts are only on the farm host.
  Tests: `tests/test_native_shell_skills.py`.
