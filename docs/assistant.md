# Harness: one per-user chat for every model type

The **Harness** tab (under **User**) is a single chat that combines the farm's model
capabilities with the user's Farm Addons context. Everything is scoped to the
caller's access key / login session: model visibility, Skills and MCP grants,
Qdrant collections, the terminal sandbox identity, and the stored conversation.

- UI: `ui/templates/index.html` (`#tab-assistant`), `ui/static/app.js`
- API: `src/routes/assistant.py`
- Markdown: vendored `marked` + `DOMPurify` (sanitized). Fenced code uses a
  shared renderer (`chatCodeHtml`) and a vendored **full** highlight.js bundle
  (all 192 languages), colored from the active theme variables. Unknown or
  unlabeled fences fall back to auto-detection; inline code stays plain.
  ```` ```mermaid ```` fences render as diagrams via a lazy-loaded Mermaid
  bundle (fetched only when a message contains one; `securityLevel: strict`).
  The native Chat tab uses the same full Markdown renderer as the Harness.
  The dynamic system prompt tells the model to use Markdown structure
  (headings, lists, GFM tables), always language-tag code fences, and use
  Mermaid fences for diagrams (never inside another code fence).
- Render vs. save: content the user asks to **see** is rendered inline in the
  reply by default. Files are written under `artifacts/` only when the user
  asks to save/download/persist them; when the intent is ambiguous the
  dynamic system prompt tells the model to ask one short clarifying question
  ("render here in chat, or save as a file?") before acting.
- System prompt in Settings → Generation: your text is **appended** to the
  dynamic prompt. **View full prompt & expand** shows exactly what the model
  receives for your current models/Skills/MCP/terminal/memory selections and
  opens a larger editor to add instructions. The preview is read-only.
- Structured questions: the always-available `ask_user` tool pauses the
  streamed reply and opens a modal with selectable option cards (single or
  multi)   plus a "type your own" field. Questions must go through this tool — the
  prompt forbids asking the user in plain chat text. The model is instructed
  to use it whenever it is unsure how to approach a task — unclear goal, missing
  requirement, ambiguous approach, unknown scope/constraints, or a decision
  that changes the work; render-vs-file is just one example. It also applies a
  **confidence rule**: before non-trivial work it privately rates its
  understanding (0.0–1.0) and asks when that is **below 0.8**, proceeding at
  0.8 or higher (score stays internal). Trivial/casual requests with obvious
  intent are answered directly.
  The model can ask **several questions in one call** (`questions[]`): the
  modal shows **one question at a time** (pagination with a progress bar,
  Back/Next), advancing automatically on a single-choice answer, then
  submits all answers together. The answer is posted to
  `POST /api/assistant/answer`, which resolves the waiting tool call and the
  reply continues. Skip resolves it immediately (no timeout wait).
- A question can be open in several clients at once (web UI, TUI, companion).
  When it is answered or cancelled anywhere, the server publishes
  `{"type":"ask_user_resolved","id":...}` on `/api/assistant/settings/stream` and the
  other clients close their form; a late answer gets 404/409 and is shown as
  "already answered", not as an error.
- Feature flag: `features.assistant` in `settings.yaml` (or
  `FARM_ASSISTANT_ENABLED`). Off hides the tab and returns 404 from the
  Harness APIs.

## Capabilities

| Piece | How it works |
|-------|--------------|
| **Chat** | Streams `/v1/chat/completions` through the farm gateway (`:8090`), so per-key grants + usage accounting apply. |
| **Vision** | Attach an image with the composer `+` button; the turn goes to the selected **vision** model as an `image_url` content part. |
| **Audio (dictation)** | The **mic** button records, re-encodes to 16 kHz mono WAV in-browser, transcribes with the selected **audio** model, and inserts the text into the message box. It does **not** auto-send; edit, then press Enter. |
| **Artifacts** | Files written by the terminal tool under `artifacts/` are listed in the side panel's **Artifacts** tab. Click a whole row (or **All**) to multi-select; **Download** zips multiple files, **Delete** removes immediately with no confirm prompt. |
| **Memory (embeddings)** | Upload documents with `+` (txt, md, csv, json, html/xml, pdf, docx, xlsx, code, …); they are extracted, embedded, upserted into the selected Qdrant collection, and pinned to the current chat's context. Each message recalls matching chunks. |
| **Tools** | Selected **Skills**, selected **MCP server tools**, and the optional **Terminal sandbox** are exposed as native model tools/context. Only checked entries are offered. |
| **Terminal** | When enabled, the model gets a `run_terminal` tool that runs commands in the user's Docker sandbox — or, for the desktop companion, in the user's **native terminal harness**. Selecting the **farm** machine (admin) or a connected companion as the chat's machine gives `run_terminal` on that machine even with the Terminal toggle off; the toggle then only controls the Open Terminal sandbox. A farm-machine chat, and its sub-agents, never start or use the sandbox. It is prompted to use it for real work — running Python/Node/shell, math, coding, file conversion, and zipping artifacts — and to install missing tools (`pip3 install --user`, `npm install`, `sudo apt-get install -y`) rather than refusing. The addon auto-installs on first use. |

## Tool loop and transparency

- Skills are selected in the right-hand **Tools** sidebar. Toggle groups are
  accordions with All/None; selections persist per user.
- MCP servers are also selected there. Their tools are exposed natively as
  `mcp__<namespace>__<tool>` and executed through the Farm Addons MCP manager —
  the model decides when to call them.
- The terminal tool runs through the Terminals addon with a stable
  `X-User-Id` (the farm user) and `X-Session-Id` (the conversation).
- Tool calls and outputs stream to the UI as SSE `tool_call` / `tool_result`
  events and render in a collapsible trace above the answer.
- Side tabs are gated by configured addons: **Artifacts** (and the terminal
  tool) only when Open Terminal is installed, **Tools** only when Skills or
  MCP servers are available, and **Memory** settings only when Qdrant is
  available.
- The system prompt is rebuilt per request from the live/selected
  capabilities: only selected Skills/MCP, enabled memory, terminal, and the
  user's custom instructions are described. Toggling any Skill, MCP server,
  or the terminal updates the next message immediately; the Tools panel shows
  the active context summary and, when terminal is on, the artifact path
  (`~/artifacts`).

## Composer

- **Left `+`**: one picker for images (vision) or documents (memory ingest).
  Multiple images and multiple documents can be queued together (mixed is
  fine); they show as chips and nothing is ingested/uploaded until you press
  Send.
- **Center**: message box; Enter sends, Shift+Enter adds a newline.
- **Right**: mic (dictation into the box) and send.
- **Send** processes the queue first: queued documents are extracted, embedded
  and pinned to the conversation; a queued image is sent to the vision model
  and rendered in the chat message (all queued images). Documents-only sends
  use a short “please review the attached document(s)” message.
- The composer auto-grows up to a cap; the message column is capped at a
  readable width.
- A **Stop** button replaces Send while generating; stopping keeps any partial
  answer. Harness replies have a hover **Copy** action.
- The message log sticks to the bottom only when already near it, so scrolling
  up to read doesn't get yanked back.
- Chats can be searched by title; an empty chat shows starter suggestions.
- **Assistant name** (Settings → Generation, and the TUI `/settings` picker)
  is per user and injected into the dynamic system prompt, so the model can
  introduce itself by the name you chose.
- The old separate Image / Document / Speech buttons and the integrated
  Decision mode are removed. The standalone **Decision** test tab remains.

## Todo lists

The Harness has an OpenCode-style task list. The `update_todos` tool replaces
a list of items (`content`, `status` = pending/in_progress/completed/cancelled,
optional `priority`); the model is prompted to break multi-step work into 3–8
concrete steps with exactly one `in_progress`.

- **Master list**: shown above the composer for the active chat (done/total
  header, status icons). Persisted per owner+chat in the encrypted store and
  loaded when you open a chat; live updates arrive as SSE `todos` events.
- **Per-agent lists**: each sub-agent has its own `update_todos`; its card shows
  `x/y todos` with a progress bar and the detail modal lists the steps.
- `GET /api/assistant/todos?chat_id=` returns the master list.
- Skipped for one-step requests.

## Decision-model layer (optional)

When a user selects a **Decision** model in Harness → Settings → Models, the
Harness injects a decision-layer policy into the live system prompt and exposes
the `ask_decision` tool. The tool sends a concise state, a routing/sorting
question, and 2–8 concrete options to the configured TypeSafe `/v1/systemone`
model, then returns the winning option, probabilities, and confidence.

Use it as a cheap first pass for classification, sorting, ranking, or routing —
especially before heavier automation, heartbeat, or sub-agent reasoning. The
Harness treats confidence below `0.5`, ambiguous options, or a tool failure as
inconclusive and falls back to the active chat or automation model. An explicit
user instruction always wins over the decision model.

## Cloud providers and per-model context

Harness → Settings → **Cloud** exposes provider presets instead of a manual
base-URL form:

- Ollama Cloud (farm-managed admin key)
- OpenRouter
- OpenAI
- DeepSeek
- Qwen / DashScope
- Google Gemini (OpenAI-compatible endpoint)
- OpenCode Cloud
- Anthropic Claude (farm-managed native bridge)

Each card opens a modal to add/edit/verify/save/clear that provider. Users only
enter the fields they can configure; fixed provider IDs and internal bridge URLs
are hidden. `POST /api/assistant/providers/discover` verifies credentials and
imports the provider's model list. Model contexts are stored per model in
`model_contexts`, so discovering many models does not force one shared context.

Provider records live in the encrypted per-user assistant store. Custom OpenAI-
compatible providers remain supported through the API. The farm keeps a
loopback OpenAI-compatible bridge for Anthropic's native API; users configure
only their Anthropic key, never LiteLLM.

### Ollama Cloud

The Ollama card remains admin-managed:

- Key stored in the secrets vault for the admin identity.
- Models are granted per user in Access and grouped under **Ollama Cloud** in
  the pickers.
- Plan concurrency is configured in the cloud modal.
- Context comes from Ollama model metadata, not a user-entered default.

Cloud endpoints: `POST/DELETE /api/assistant/cloud/models`,
`GET /api/assistant/cloud/status`, and `POST /api/assistant/stop`.

### Provider usage

`GET /api/assistant/usage/summary` returns the caller's farm request windows,
today's Harness token budget, Ollama Cloud balance/24h usage for admins, and
provider balances where the provider exposes them. Results are cached for 60
seconds; add `?refresh=1` to bypass it.

| Provider | Remaining usage | Notes |
|---|---|---|
| Ollama Cloud | included + purchased balance, 24h spend/tokens | admin key; farm-wide |
| OpenRouter | per-key `limit_remaining` and usage | `/api/v1/key` |
| DeepSeek | total / granted / topped-up balance | `/user/balance` |
| OpenAI | spend only | requires an organization Admin API key |
| Anthropic | spend only | requires an Admin API key |
| Gemini | not exposed | no remaining-quota API |
| Qwen / DashScope | not exposed | Alibaba billing is separate |
| OpenCode Cloud | not exposed | no public usage API |

The Harness shows the selected provider's usage inline next to
`Type / for commands`, and the provider modal shows the same source plus
loaded-model cards. Client config has a compact Usage card; click it for all
sources.

## Cloud harness backends (ACP)

The Harness can hand a turn to an external coding agent instead of the farm
tool loop. Supported definitions ship for **Claude Code**, **Codex**,
**Cursor**, **Kiro**, **GitHub Copilot**, **Antigravity**, and **OpenCode**;
the adapter command and install/login hint are shown on the Cloud Harnesses
page when a host does not have it.

- **Hosts, not relays.** An ACP agent runs on a farm-registered host (the farm
  master or a connected companion) under that host's own login. The farm
  brokers sessions and streams them into the same transcript; it never copies
  or centralizes provider credentials.
- **Per-key gating.** Access → *Agent harnesses this key may use* controls
  which definitions a key can see and select. The farm backend is not gated and
  has no card; it is always the default.
- **Dynamic model discovery.** A host advertises its definition after a passive
  `--version` probe. The farm opens a short ACP session and reads the adapter's
  own model list (`configOptions` for ACP v1, `models.availableModels` for
  Kiro v2) plus any context-window metadata. Each active harness appears as its
  own provider in the Chat/Vision/Agent model pickers.
- **Redundancy.** If several hosts advertise the same definition, one that
  looks signed in is preferred. If the active host is offline before a turn,
  another configured host is used; if none is usable the turn refuses with
  `harness_offline`, `backend_auth_required`, or `backend_unavailable` instead
  of silently swapping runtimes.
- **Session content.** On a new ACP session the prompt carries the machine
  context, delegation policy, selected Skills, recent transcript, and the
  farm MCP server. The farm MCP endpoint already aggregates the key's allowed
  upstreams, so adapters are not given separate stdio MCP servers. It exposes
  the native Harness tools as `farm_<name>` and the question tool as
  `farm_ask_user`; approvals use the normal Harness modal (or Full bypass when
  enabled).
- **MCP scope.** Upstream MCP access is key-scoped. The per-chat MCP selection
  is not yet applied to ACP sessions, so a cloud harness sees every upstream
  allowed by the key.
- **Usage.** ACP `usage_update` events supply session context and, when the
  adapter emits them, token quota, cost, and rate-limit metadata. The selected
  provider's usage line updates after the first turn.
- **Vision and model choice.** Vision turns can target a harness image-capable
  model; the selected model is applied with `session/set_config_option` or the
  legacy `session/set_model` fallback.
- **Context budget.** Where the adapter advertises a model context window the
  Harness uses it; otherwise it uses the provider's documented input window so
  compaction does not silently exceed a small backend.

See [Harness backends](harness-backends.md) for the host/definition protocol
and the anti-ban policy.

## Skills and prompts

Skill scripts live in the farm's skills store on the farm host. The `skill` tool says where: on the farm machine it gives the skill folder to use as `cwd` for `run_terminal`. On the sandbox or a companion it says those files are not there and to switch to the farm with `machine_select`. A farm-machine chat is also told the store path, so a skill named by the user can be found even when it is not selected.

The Harness can list, create, update, delete, and import existing skill/prompt
files:

- `skill_create`, `skill_update`, `skill_delete`, `skill_import`
- `prompt_create`, `prompt_update`, `prompt_delete`, `prompt_import`

`skill_import` / `prompt_import` take a desktop workspace path and upload the
existing files byte-for-byte; they do not rewrite frontmatter or reconstruct
content. Imports accept Windows-created zips (backslash paths), CRLF/BOM files,
and hand-written frontmatter that is not strict YAML. Skill descriptions have no
length cap beyond the upload limit. Import errors are relayed as-is; the agent
must not fall back to `skill_create` unless the user explicitly asks.

## Chat view and sync

- Refreshing or opening Harness starts a fresh local chat; it never auto-creates
  an empty server chat. The server chat is created only when the first message
  is sent.
- Deleting a chat is local-first: the card disappears and the active chat resets
  immediately; the server delete syncs in the background and broadcasts to other
  connected clients.
- Chat history stores the harness/workspace used by that chat. The web list and
  TUI session picker show the backend machine and workspace when known.
- Assistant text and tool calls are persisted as ordered `segments`; interleaved
  narration/tool output re-renders in the original order after reload.
- **Live sync reconnects** on its own. The web client retries its settings
  event stream with capped backoff (and recovers if the browser closes it);
  the TUI reconnects its sync stream with jittered backoff up to 30 s.
- **Interrupted turns are recoverable.** A stream that ends without its
  terminal frame is treated as a dropped connection rather than a clean
  finish. The web Harness shows a Retry/Details error card; the TUI keeps an
  interrupted message in a local outbox and offers `/retry`. The farm persists
  the finished turn server-side before the terminal frame, so a client that
  disconnects right after the last token still sees the answer on reload.

## Companion terminal harness

The desktop companion can act as the terminal instead of the farm's Open
Terminal sandbox. It enables a **harness** toggle; the app sets a
`farm_companion=1` cookie for the farm origin and long-polls
`/api/assistant/companion/harness/poll` for jobs. The farm routes that user's
`run_terminal` calls (main chat and sub-agents) to the harness, executes them
locally (PowerShell on Windows, bash on Linux/macOS), and posts results back to
`/api/assistant/companion/harness/result`. Open Terminal is not used while the
harness is active. Jobs/results are owner-scoped and the harness is considered
connected only while it polls. Android keeps using Open Terminal (no arbitrary
native shell).

A companion that stops answering is never allowed to hang a turn. Chat
preparation gives its plugin catalog a ~1 s budget; if it does not reply, the
farm marks that harness offline and closes its live channel so it reconnects.
The **selection is kept** and offline companions stay listed, so a saved
machine backend does not disappear or silently switch to Open Terminal/farm.
A command that needs the offline backend fails explicitly, naming the backend
and stating that no command was run; the next successful poll/WebSocket
registration clears the offline state. `run_terminal` and the file tools accept
an optional `machine` argument for a one-call override (`sandbox`, `farm`/
`farm-host`/`native`, or a companion id/name) without changing the session's
selected machine. This is server-side, so it applies to the web Harness, the
TUI, and mobile clients on Linux, Windows, and macOS alike.

## Sub-agents

The Harness can delegate independent subtasks to background **sub-agents**
(orchestrator-worker). Each runs with its own context and tool loop, returns a
concise report to the parent, and never talks to the user, asks questions, or
spawns more agents. The main chat folds their reports into one answer.

- **Concurrency** comes from the model's real inference slots:
  load-balanced `replicas × lb_max_inflight` (which is also `--parallel`),
  otherwise `flags.parallel`. **One slot is always reserved for the chat**, so
  the sub-agent ceiling is `slots − 1`. Example: LB to 2 machines × 5 slots =
  10 → **9 sub-agents**.
- **Context** follows llama.cpp: `--ctx-size` is split across `parallel` slots,
  so each concurrent request (chat or sub-agent) gets `ctx-size / parallel`.
  Load balancing adds independent replicas with their own full ctx-size, so it
  does **not** shrink per-slot context — raising `parallel` does. Example:
  128k with `parallel 2` → **64k per agent**; LB to 2 machines × 2 → 4 slots,
  still ~64k each. The Harness's context compaction uses this per-slot
  budget, not the headline ctx-size.
- **Context compaction** runs when the estimated prompt exceeds the
  per-model **Auto-compact at** percentage (Settings → Context). The default
  **Summarize** mode condenses the dropped older turns with the active model
  into a rolling `[conversation summary]` that is persisted on the chat and
  extended incrementally, so nuance survives long chats without re-summarizing
  every turn. **Truncate** mode keeps the older deterministic behavior (dropped
  turns behind a `[context compacted]` marker). Any summarization error, cold
  model, or timeout falls back to truncation so a turn is never blocked. The
  stored chat history is never mutated; the summary is context-only.
  Sub-agents compact the same way but **turn-aware**: an assistant
  ``tool_calls`` turn is never separated from its ``tool`` results. The
  dropped prefix is flushed to episodic memory before it is dropped, and the
  persisted per-agent transcript is capped.
- **Shared run board (Phase 0)**: a spawn with more than one agent creates a
  run directory in the master user's space (`runs/<run_id>/`) with
  `CONTRACT.md`, an append-only `events.jsonl`, a human `BOARD.md`, and a
  locked `board.py`. Agents read the contract, post a `plan` (scope/owned
  files/interfaces) before editing, and post progress/blocked/done; the
  orchestrator can update the contract. A first-round nudge forces a plan if
  the agent hasn't posted one. The Agents tab has a **Board** view for the
  contract + events. This is coordination, not sandbox isolation.
- **Chat-scoped runs**: each spawned agent records its parent chat; the Agents
  tab filters to the open chat. Deleting or clearing a chat cancels its running
  agents and removes their cards, persisted transcripts, and master todo list.
- **Tools**: `spawn_agents` (batch of tasks, optional per-task model),
  `wait_agents`, `cancel_agent`. Sub-agents inherit the chat's Skills/MCP/
  terminal grants but never get `ask_user`/`spawn_agents`; destructive MCP
  tools stay gated. When a collection + embedding model are selected,
  sub-agents get scoped `search_memory` but **not** `save_memory` — durable
  promotion stays on the chat (and the gated consolidation pass).
- **Memory scopes.** An access key's `memory_scopes` narrows what the memory
  tools may read or write (exact scope or `prefix:*`); default-deny. The main
  chat searches `private+org`, sub-agents `org+team`.
- **Memory settings pane.** Harness → Settings → Memory shows the file-store
  stats, today's token budget (owner + per-model), and the scopes this key can
  use, with buttons to set the daily cap, rebuild the derived Qdrant index,
  import a legacy collection, and review learned skills (scanned
  automatically as work completes). The collection
  controls below it manage the selected Qdrant collection only; memory itself
  is tool-driven.
- **Chief of Staff.** Main chat gets `chief_status` (a deterministic operating
  picture: board health across projects, blocked/failed/stalled cards, agents,
  memory, standing orders) and `chief_directive` (private standing guidance).
  A background chief tick reclaims stale leases, raises escalations into the
  notification inbox (deduped for 6 h), and consolidates memory hourly.
  `GET /api/assistant/chief` and `POST /api/assistant/chief/directive` expose
  the same; the Agents toolbar's Chief button renders it.
- **Brain operations.** `brain_sync` rebuilds the derived Qdrant index,
  `brain_import` copies a legacy collection into the file store, and
  `brain_budget` sets the daily token cap. `learning_propose` / `learning_list`
  / `learning_promote` stage and install skills from successful episodes.
  Recall has a deterministic deep lane over raw episode files when the index
  misses. The Chief tick auto-retries blocked cards, sweeps expired decisions
  (applying owner-authorised defaults), and runs a budgeted review lane.
- **Inter-agent messages**: `message_agents` (to a sibling id, the
  `orchestrator`, or `*` to broadcast) and `read_agent_messages` share a live
  coordination bus scoped to the run. Messages are delivered at each agent's
  next tool-round boundary — never mid-stream — so a busy agent is not
  preempted, and an agent never receives its own broadcast. Sibling agents and
  the parent can coordinate interface/contract changes and blockers without
  waiting for the final report. Messages stay in-process; the durable record is
  the board/agent transcripts.
- **UI**: the **Agents** side tab lists running/finished agents as cards with
  live status + per-agent context usage. While the tab is open it refreshes
  every ~1.2 s from backend data and patches text/widths in place (no DOM
  rebuild or scroll jump); a new/removed agent is the only structural change.
  Click a card to watch its live transcript and tool steps, or cancel it.
  Completed transcripts persist per owner (encrypted store, last 40).
- **Reliability/retries**: model calls share one retry policy
  (`src/model_retry.py`): up to 5 attempts with jittered exponential backoff,
  a server `Retry-After` honored but capped at 15 s, and a separate retry nudge
  for malformed tool-call JSON (llama-server's "Failed to parse tool call
  arguments") that keeps tool arguments small and avoids large heredocs. The
  same policy covers transient 429/5xx and connection errors. Unknown per-task
  `model` overrides fall back to the chat model with a warning instead of
  launching against a hallucinated id.
  The orchestrator is told to split failed work into smaller tasks and retry;
  tool loops are uncapped by default; profile step budgets or request max_rounds can cap them.
- **Decision policy** (dynamic prompt): clarify below 0.5 confidence →
  terminal for real execution/bulk work → sub-agents only for independent,
  reasoning-heavy, context-bloating subtasks within the slot budget → do it
  yourself for single/sequential tasks. Agents cost ~4-15× the tokens of a
  normal turn, so they are not spawned just to fill slots.
- The dynamic system prompt states the slot count, sub-agent ceiling, and
  per-slot context budget so the model can size the delegation.

## Desktop agent workspace (companion only)

Anyone signed in to the farm can use a **live** desktop companion’s terminal
and workspace by opening the **Desktop** tab; the companion must be connected
with the harness enabled. When connected with a workspace, the Harness gets a
gated code toolset: `read`, `list_dir`, `glob`, `grep`, `write`, `edit`, and
`patch`. These tools run only on the companion machine, are confined to the
selected workspace, and are omitted entirely for the web Harness and Android.

- `/api/assistant/config` exposes `desktop_agent`, `desktop_agent_connected`,
  and `desktop_agent_workspace`.
- The Desktop tab lists connected companions as selectable cards and updates
  live as they open/close. Selecting one switches terminal/file/git tools to
  that machine; multiple companions can be registered per user.
- If a companion has no workspace, its terminal still runs in the companion
  home folder; file/git buttons stay disabled until a workspace is chosen.
- A **None — use Open Terminal** card disables companion routing and switches
  the Harness back to the farm’s Docker Open Terminal sandbox.
- Permissions, saved approvals, and custom profiles/commands live in
  **Harness Settings → Desktop**, not the Desktop tab.
- Harness polls carry the workspace root; filesystem jobs run in the companion
  and return structured data.
- The dynamic prompt tells the model to inspect before editing and report paths
  and diffs.
- Terminal remains available when enabled; file tools are preferred for code.

## Desktop agent permissions (companion only)
### Full bypass

Harness Settings → Desktop includes **Full bypass — trust every tool
action**. It skips desktop permission approvals for edits, shell, plugins,
Skills, and MCP resources. It is per-user, saved encrypted, and intentionally
loud; it does not bypass model access, authentication, or workspace sandboxing.


Desktop file and terminal tools evaluate an ordered allow/ask/deny policy.
Defaults allow reads, while edits and shell commands ask. The approval modal
offers **Allow once**, **Always allow**, and **Reject**; “always” saves a
project-scoped pattern (exact path or command prefix). Saved approvals are
owner-scoped and can be listed/cleared from **Tools → Desktop agent**.

Web Harness and Android keep their existing terminal/MCP gates.

## Desktop agent undo and snapshots (companion only)

Every desktop `write`, `edit`, and `patch` takes a file snapshot before it
runs. The Harness can list and restore snapshots with `list_snapshots` and
`restore_snapshot`; snapshots live on the companion, outside the workspace.
Chats also support **Undo last turn** (`POST /api/assistant/chats/{id}/revert`)
to drop the latest user/assistant exchange and continue from a clean boundary.

## Desktop project instructions (companion only)

In desktop-agent mode the Harness reads `AGENTS.md` files from the selected
workspace (root plus nested directories) and adds them to the system prompt.
Reads are cached briefly and refreshed per turn. Web and Android sessions do
not discover local project files.

## Desktop agent profiles and commands (companion only)
### Command shell blocks

Desktop commands may include ``!`command` `` blocks. They run on the selected
desktop harness in the workspace before the prompt is sent; web sessions skip
them. Background command subagents are not enabled yet.


Desktop sessions can select an agent profile (Build, Plan, Explore, Review,
or a custom profile) from **Harness Settings → Models**. Profiles add a
system prompt, optional model, step budget, and ordered permission rules;
`spawn_agents` tasks can request a profile by name.

Slash commands are **farm-shared** (`/review`, `/explain`, or admin-defined in
Farm Addons → Plugins): the last user message is expanded with `$ARGUMENTS` /
positional arguments before the turn starts. MCP prompts and farm plugin
commands also appear in the composer command menu.

## Chat sessions (desktop agent and web)

Chats can be forked (full history or a message boundary), exported/imported as
JSON, archived, and counted with session stats. Fork/import publish live chat
events. Imported messages are cleaned and capped like normal history.

## Desktop agent git/worktrees (companion only)

Desktop-agent sessions can inspect git with `git_status`, `git_diff`, and
`git_branch_list`, and manage isolated worktrees with `worktree_list`,
`worktree_create`, and `worktree_remove`. Worktrees are created outside the
main workspace, and create/remove go through the desktop permission policy.
No git command auto-pushes.

## Desktop plugins (companion only)

Farm admins install desktop plugins in **Farm Addons → Plugins** by uploading a
zip, installing from a URL/path, or installing an npm package from the
OpenCode catalog (built from awesome-opencode). Zips can use the simple
`plugin.json` + `index.js` format or an OpenCode-style package (`package.json` +
`main` exporting `setup(ctx)`). npm catalog installs fetch the package on the
farm, then the companion runs `npm install --ignore-scripts` locally so native
dependencies match its OS/CPU. OpenCode compatibility covers a subset: tools, agents, providers, storage,
plugin commands, real chat session IDs, core session/message/tool/permission/
file events, native toasts, tool before/after hooks, and worktree events.
Full internal event streams, TUI/terminal-UI, OAuth/provider-login, LSP/editor
integrations, and plugins requiring the full OpenCode runtime are not supported.
Catalog entries are not guaranteed to work, and installing OpenCode separately
does not extend the companion adapter.

## Prompt library and slash commands

**Farm Addons → Prompts** installs prompt templates from PromptMD, a URL, an
upload, or a hand-written prompt. Prompts can be private to the creating key,
shared by an admin, or granted through access groups. They are markdown files
with frontmatter (`name`, `description`, tags, optional model/agent) and
`$ARGUMENTS` placeholders.

Installed prompts do **not** get injected into every chat. They appear as
`/prompt-slug` options in the composer command menu; the server expands the
template only when the user sends that slash command. Prompt bodies are never
added to the ordinary system prompt. Prompt grants and catalog access are
separate: a key can use installed prompts while being denied the PromptMD
catalog and vice versa.

The Prompt Library serves a scoped catalog at `/prompts` and
`/prompts/k/<derived-token>`, mirroring Skills. Access rules live in
`access_keys.prompts` and `access_groups.*.prompts`; catalog install/search is
sub-gated by the `catalogs` grant.

## Skill creation and curation

The Harness can propose `skill_create`, `skill_update`, and `skill_delete`
actions. They reuse the existing Farm Addons Skills store/endpoints and pass
through the desktop permission gate (`skill_write`, default **Ask**); no
parallel skill store exists. `skill_curate` runs a read-only scan for duplicate,
stale, or weakly described skills and returns proposals. Curation never mutates
a skill automatically.

## Language server (LSP) code intelligence

When a desktop companion is connected, the Harness can use real language
servers through the companion harness:

- `lsp_symbols` / `lsp_workspace_symbols`
- `lsp_definition`
- `lsp_references`
- `lsp_hover`
- `lsp_diagnostics`

The companion auto-detects common servers by file type: TypeScript/JavaScript
(`typescript-language-server`), Python (`pyright-langserver`), Go (`gopls`),
Rust (`rust-analyzer`), and C/C++ (`clangd`). Missing servers return an install
hint. The regex-based `code_outline` / `code_symbols` / `code_references` tools
remain as a fallback.

## Session search and memory nudges

`GET /api/assistant/sessions/search?q=` searches the caller's saved chats and
returns matching snippets. The model can call `search_sessions` with the same
owner-scoped behavior. Memory nudges are emitted every ten user turns when a
memory collection is configured; the model is told to `save_memory` only for
durable preferences/decisions, never secrets or ordinary chat.

## App and catalog permissions

Access keys/groups now gate whole surfaces, not just model grants:

- `assistant` — the Harness tab and `/api/assistant/*`
- `addons` — `mcp`, `skills`, `prompts`, `plugins`, `memory`, `terminal`
- `catalogs` — `mcp`, `skills`, `prompts`, `plugins`; effective only when the
  matching addon is allowed

The Access modal has a dedicated **Apps** page for these toggles. The middleware
returns 403 for a disabled surface, and the nav/tab/catalog cards are hidden for
that key.

## Progressive Skills and MCP resources

Selected Skills expose a `skill` tool that loads `SKILL.md` and supporting
files on demand instead of putting every body in the prompt. MCP servers also
expose `mcp_list_resources` / `mcp_read_resource` and
`mcp_list_prompts` / `mcp_get_prompt`, restricted to the selected/connected
servers. Elicitation, OAuth management, and provider transforms remain future
work.

## Desktop workspace browser and diffs

The Desktop agent tools panel includes read-only git status, unified diff, and
a workspace file browser/file viewer. These call gated desktop endpoints and
never expose files outside the selected workspace.

## Desktop plugin safety

Plugins are trusted local Node code. They can be disabled with the companion
config `plugins_disabled` list, reloaded from the menu, and tool calls time out
after `timeout_ms` (default 60 seconds). No sandbox is claimed.

## Plugin commands and agents

Trusted desktop plugins can register commands (namespaced `plugin-<id>-<name>`)
and agent profiles in addition to tools. They appear in the desktop command
menu/profile picker only while the harness is connected; permissions still
apply. Plugin-provided inference providers are supported through the
OpenAI-compatible provider transform.

## Desktop plugin transforms

Trusted desktop plugins can transform prompts and model requests, and can veto
tool permissions. Prompt/model transforms run through the harness before model
calls; a permission hook denial is reported to the model as a denied tool.
Context/prompt session hooks and the core event bridge are supported.

## Desktop plugin session events

Desktop plugins receive `chat_created`, `chat_saved`, `chat_cleared`,
`chat_deleted`, `chat_forked`, `chat_imported`, and `chat_archived` session
events through the `session` hook. Events are fire-and-forget and never block
the chat response.

## MCP instructions

Connected MCP servers’ initialization instructions are included in the
Harness prompt for selected servers. MCP resources/prompts are available as
tools; prompt-as-slash-command, elicitation, and OAuth UI remain open.

MCP prompts are exposed as slash commands using `<namespace>:<prompt>` with
positional arguments filling the prompt’s declared argument names. They appear
in the composer command menu while the server is connected.

## Message queue

Messages sent while a reply is streaming are queued. Each one is also offered
to the running turn (`POST /api/assistant/steer {chat_id, text, id}`): the
tool loop folds it in before its next step and emits `user_injected`, and the
page/TUI then drop it from the queue and show it above the reply. A message
the turn does not take (no tool step left, or a cloud harness turn) sends
after the reply as before. In the TUI, after a stop, Enter on an empty prompt
sends the next queued message, and reloading the open chat keeps the queue.

When the browser is offline, Harness text messages are queued locally and a
banner offers Send/Clear. Queued messages are not sent automatically; the user
flushes them when back online. Attachments are not queued yet.

## Custom and plugin providers

Users can configure per-owner OpenAI-compatible providers (base URL, key,
models, context). Their models appear as `prov:<id>:<model>` and route chat and
tool calls directly to that endpoint. Trusted desktop plugins may also register
providers; those appear only while the harness is connected. Provider/model
transform hooks remain future work.

## Companion pairing QR

The User tab can create a single-use, 5-minute pairing code and render a QR
for it. Scanning opens `/companion/pair`, which tries the
`llamafarm-companion://` deep link and otherwise offers the companion
download. The companion exchanges the code once for the farm URL and API key;
the code is then invalidated.

## Live client sync

Settings are per owner, not per tab. A model, skill, MCP, terminal, context,
or system-prompt change saves to the encrypted owner store and is immediately
broadcast over `/api/assistant/settings/stream` to every other open Harness
client for that owner (web tab, companion, phone). The originating client
ignores its own event via a per-page `client_id`; other clients apply the new
settings without a reload.

The same owner-scoped stream also carries:

- **Chats** — create, save, clear, and delete. Other clients refresh the chat
  list; the active chat reloads if it changed.
- **Artifacts** — terminal commands and artifact deletes trigger an artifacts
  refresh in any client with the Artifacts pane open.
- **Theme** — `/api/settings` theme writes notify other clients, which re-read
  their identity-scoped settings and apply the theme immediately.

## Per-user context and persistence

Multiple chats are kept per user in the left side panel's **Chats** tab:
open, start a new one, clear messages, or delete. The same side panel has a
**Tools** tab for terminal/Skills/MCP selection and an **Artifacts** tab for sandbox files (download/delete). Collapse the panel from its
chevron or the header toggle to give the chat the full width; the active tab
and collapsed state are remembered. The active chat is restored on open;
titles come from the first user message. Everything remains scoped to the
caller.

History and settings are stored per user under
`config/assistant/<owner>.json` (mode 0600), where `<owner>` is
`sha256("assistant:" + access_key)[:16]`; a web-login cookie resolves to its
mapped key. The file is **AES-GCM encrypted at rest**, with the key derived
via HKDF from the caller's access key and owner. There is no admin override
and no cross-user read path: another key resolves to a different owner file
and cannot decrypt this one. Rotating a user's access key makes the old store
unreadable. Legacy plaintext files are encrypted in place on their first
authenticated read. Keyless console history uses a separate install-local
0600 secret.

Settings include selected chat/vision/audio/embedding models, memory
collection, system prompt, temperature, max tokens, `decision_model`,
`skills` (slugs), `prompts` (slugs),
`mcp_servers` (namespaces), and `terminal` (bool). They are saved on change
and restored on open; the settings flush is guarded so an unopened/empty
Harness page can never overwrite saved preferences.

The Harness never shares conversations, settings, collections, or sandbox
workspaces across keys.

## Documentation tools

Every Harness surface gets three read-only documentation tools:

- `docs_list` — list installed docs with slug, title, description, and size.
- `docs_search` — keyword search across all docs; returns slug, line, score,
  and a snippet.
- `docs_read` — read a whole doc by slug, or one `section` heading.

They are available to native/farm models, cloud provider models, ACP cloud
harnesses (mirrored as `farm_docs_list`, `farm_docs_search`, `farm_docs_read`),
and sub-agents. Use them only for questions about **Llama RPC Farm itself** —
pages, setup, config, API, Harness, addons, releases, or how to change/operate
this farm. Do **not** use them for upstream llama.cpp, model releases/news,
general programming, library docs, or web research; use web search/fetch or an
MCP docs server (e.g. context7) for those. Docs are read-only and come from the
installed `docs/` tree.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/assistant/config` | Model groups, allowed Skills, MCP servers/tools, collections, memory state |
| GET | `/api/assistant/chats` | Chat list + active chat |
| POST | `/api/assistant/chats` | Create a chat |
| GET/POST/DELETE | `/api/assistant/chats/{id}` | Open/save/delete one chat |
| POST | `/api/assistant/chats/{id}/clear` | Clear a chat's messages |
| GET/POST/DELETE | `/api/assistant/history` | Legacy active-chat alias |
| GET/POST | `/api/assistant/settings` | Per-owner Harness settings (including tool selections) |
| GET | `/api/assistant/settings/stream` | Owner-scoped SSE: settings changes pushed to every open Harness client |
| POST | `/api/assistant/chat` | Streaming chat (SSE; `memory`, `tool_call`, `tool_result` events) |
| POST | `/api/assistant/stop` | Cancel sub-agents + close upstream streams for a chat |
| POST/DELETE | `/api/assistant/cloud/models` | Admin: save/refresh or clear Ollama Cloud key + model cache |
| GET | `/api/assistant/cloud/status` | Admin: Ollama Cloud balance + 24h usage |
| GET | `/api/assistant/usage/summary` | Farm quota, daily tokens, Ollama/OpenRouter/DeepSeek usage; 60s cache |
| GET | `/api/assistant/harness-backends` | ACP definitions, instances, availability/refusal reasons |
| GET | `/api/assistant/harness-backends/models?definition=` | ACP model list for one definition |
| POST | `/api/assistant/harness-backends/select` | Select the default ACP definition |
| POST | `/api/assistant/answer` | Resolve a pending `ask_user` / `farm_ask_user` form |
| POST | `/api/assistant/ingest` | Extract + embed uploaded documents |
| POST | `/api/assistant/memory/create` / `clear` / `delete` | Manage a granted collection |
| POST | `/api/assistant/memory/document` | Reconstruct a document from its chunks (by doc_id) |
| POST | `/api/assistant/decide`, `/api/assistant/decision` | Legacy/standalone decision helpers; not part of the Harness composer |

Conversations are capped and stored server-side; history is never put in
browser localStorage.

## Notes

- **Document context is attached once:** uploaded/pinned docs are
  reconstructed once into a hidden `[farm-doc-context]` system message in
  that chat's history. Later turns reuse that history entry instead of
  re-reading and re-injecting the whole document set. Large documents are
  better served by `search_memory`; pinned context is capped at 40k chars.
- **Agentic memory:** the assistant does not auto-recall or pre-warm the
  embedding model for chat. When memory is enabled, the model gets a
  `search_memory` tool and decides when to query the RAG collection; only
  that tool call starts the embedding model and retrieves chunks.
- **Thinking history:** assistant messages persist `reasoning` alongside
  `content`, so reloading a chat shows the previous thinking in a collapsed
  block. Reasoning is display-only; it is not re-sent as assistant context.
- **Streaming:** both direct chat and the tool-calling loop stream content
  deltas as they arrive; tool calls/results are emitted as separate SSE
  events before the final answer. A structured `{"type":"done"}` event and
  `[DONE]` close the stream, so a truncated response is detected instead of
  being mistaken for a completed one.
- **Model preflight:** before a send, the UI calls `POST /api/assistant/warm`
  for every model that turn needs (audio, embedding, chat/vision) and waits
  for all to be ready before audio transcription, ingest, recall, or chat.
  Warm calls go through the gateway, so cold starts stay serialized by the
  gateway lock and use the 2-hour read timeout.
- **Document extraction:** prefers MarkItDown (`markitdown[all]`) for
  PDF/DOCX/PPTX/XLSX/CSV/TSV/HTML/XML/JSON/EPUB/RTF/ODT/ODS/ODP/EML/IPYNB/
  ZIP; without it, pypdf/python-docx/openpyxl and a stdlib CSV/TSV →
  Markdown table fallback cover the older formats.
- **Per-user collection:** when a logged-in user opens the Harness and
  Qdrant is running, `<login>-assistant-farm` is created automatically and
  selected by default.
- **Temperature and max tokens are not sent by the Harness.** Each model's
  own launch flags define them; the Harness never overrides per-model
  sampling.
- The **Chat** list includes vision-capable models (they handle text too);
  Audio/embedding models are excluded from Chat.
- Vision, audio, memory, MCP, and terminal controls are disabled or hidden
  when the capability/addon is unavailable; the reason is shown.
- Audio must be WAV/MP3/FLAC for llama.cpp's decoder; the browser converts it
  before transcription.
- Uploaded documents are embedded immediately and pinned to the chat for
  `summarize this` style questions; **New chat** clears pins (vectors remain
  in the collection).


## 2026-12-02 compatibility and transport update

- **Harness transport:** WebSocket is primary (`/api/assistant/companion/harness/ws`);
  HTTP long-poll remains as fallback. Presence survives long polls, and plugin
  lifecycle events are pushed over the same socket.
- **Per-chat desktop context:** chats save the selected harness + workspace and
  restore them on open. The companion defaults to the user home when no
  workspace is chosen; the menu can change workspace while connected.
- **Plugin installs:** Farm Addons accepts zip, URL/path, and npm packages.
  Companions fetch package source, install dependencies locally with npm, and
  use `@opencode-ai/plugin` + `@opencode-ai/sdk` shims. OpenCode itself is not
  required. Catalog compatibility is classified as likely/partial/unsupported;
  unsupported entries are hidden.
- **Plugin access:** access keys now have an All/Selected plugin grant. The
  companion bundle, plugin catalog, tools, commands, agents, providers, and the
  installed-plugin fallback are filtered by that grant.
- **OpenCode adapter:** supports function-style plugins, commands, real chat
  session IDs, tools, agents, providers, storage, context/prompt hooks,
  `tool.execute.before/after`, core session/message/permission/file events,
  native toast notifications, and worktree lifecycle events. Full TUI/runtime,
  OAuth/provider-login, LSP/editor integrations, and full internal event streams
  are not supported.
- **Artifacts:** Artifacts merges the Open Terminal sandbox with the connected
  companion workspace (`artifacts/`), supports source labels, batched desktop
  delete, and a single ZIP for desktop multi-download.
- **Ollama Cloud:** API keys, model lists, and context lengths are per access-key
  identity. Cloud models are not part of the general model-grant grid; legacy
  farm-wide keys migrate to the admin identity. Context is fetched from
  Ollama `/api/show`; concurrency still reserves one slot for chat.
- **Harness UX:** full-width vertical messages; Markdown only when useful;
  structured short paragraphs/lists for multi-part answers; ask_user always has
  2+ options plus free text; prose offers are no longer auto-modalized; no fixed
  tool-round cap by default; tool calls stream arguments live.
- **Access editor:** the key editor is a paginated modal (Basics, Models, Tools,
  Memory) with one save action. Destructive actions use the in-app confirmation
  dialog, never `window.confirm`.
- **Performance:** assistant config is cached ~2.5s; cloud context refresh is
  backgrounded; companion artifact lists are cached briefly; chat open/harness
  switching avoid full-config waits.
- **Android:** resumes refresh chats/current messages/harness/tasks/artifacts/
  agents; initial message save completes before generation so backgrounding does
  not lose the chat.


## Design acknowledgement

The Harness terminal and chat UI are heavily inspired by
[OpenCode](https://opencode.ai)'s harness and interaction design. No OpenCode
source code is copied or bundled; this is an independent implementation.

## Cloud harnesses (external agent backends)

The Harness can run a chat on an external agent harness instead of the farm's
own tool loop. Starting with **Claude Code** (ACP), the agent runs on a
connected machine that advertises it; the farm brokers the session and renders
its text, thinking, tool calls, and approvals in the same transcript. Configure
and inspect backends under **Harness Settings → Cloud Harnesses** (the model
provider section is now **Cloud API**). Pick the backend in **Settings → Models → Chat** (a *Cloud harnesses* group
appears when a harness is connected and granted).

A backend that cannot start refuses explicitly (`harness_offline`,
`backend_not_granted`, `backend_auth_required`, `backend_unavailable`,
`capability_missing`) rather than falling back to another machine or the farm
loop. Approvals use the normal Harness modal; only **Full bypass** auto-approves,
and credentials stay on the host. See `docs/harness-backends.md`.
