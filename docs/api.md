# HTTP & WebSocket API

All routes live in `src/app.py`. Prefix: `http://localhost:8199`. JSON
unless noted. Errors are FastAPI `HTTPException` (4xx) or `{"error": ...}`.

## Machines

| Method + Path | Purpose |
|---|---|
| `GET /api/machines` | List machines (agent-only: no login password fields; legacy fields scrubbed) |
| `POST /api/machines` | Add machine (wizard payload) |
| `PUT /api/machines/{name}` | Update machine |
| `DELETE /api/machines/{name}` | Remove machine |
| `POST /api/machines/fingerprint` | Hardware fingerprint of one machine (pre-save probe) |
| `POST /api/machines/{name}/detect` | Detect hardware (GPUs/cores/RAM) and persist into `detected` |
| `POST /api/machines/detect-all` | Detect hardware on every machine |
| `POST /api/machines/probe` | Probe hardware on an unsaved machine (wizard) |
| `POST /api/machines/agent-check` | Pre-save peer-agent health check for Add/Edit |
| `GET /api/machines/connections` | Detected transport capability: local/agent/none |
| `GET /api/machines/{name}/agent-version` | Current agent version vs highest published release |
| `POST /api/machines/{name}/update-agent` | Install the latest release agent (standalone binary or wheel), restart it, verify health |
| `GET /api/machines/{name}/status` | Reachability + rpc-server running + IP sync |
| `POST /api/machines/{name}/rpc/start` | Start rpc-server(s) on that machine |
| `POST /api/machines/{name}/rpc/stop` | Stop rpc-server(s); body may carry `port` for per-port stop |
| `POST /api/rpc/stop-all` | Stop every llama process on all machines |
| `POST /api/start-all` | Start RPC on all machines + llama-swap |
| `GET /api/machines/{name}/detail` | Machine detail card (kernel, cpu, disks, llama version, RDMA) |
| `GET /api/stats` | Cluster stats snapshot (blocking: waits for every machine's collection; 5s cache) |
| `GET /api/stats/stream` | **Per-machine stats as NDJSON**: one JSON line per machine as its collection completes, then a final `{totals, ts}` line. Dashboard consumes this so one slow/offline machine can't delay the others — each card paints the moment its own data lands |
| `GET /api/stats/history?minutes=15&points=180` | Rolling per-machine GPU/CPU/RAM samples for the Performance tab, kept in memory for the last hour by a background sampler (`FARM_STATS_HISTORY_SEC`, default 10 s; `0` disables) |
| `GET /api/readiness` | Setup checklist for every machine: agent reachability, `llama-server`, `ggml-rpc-server`, and (on the swap host) llama-swap. Drives the dashboard “Setup needed” panel and machine-page badges/buttons |
| `GET /api/machines/{name}/readiness` | Same checklist for one machine |

## Discovery

| `GET /api/discover/subnets` | Candidate subnets for scanning |
| `POST /api/discover` | Discover peer agents over UDP (`agent_only: true`) |
| `GET /api/hardware/changes` | Hardware fingerprint diff polling |

## Groups (machine clusters)

| `GET/POST /api/groups`, `PUT/DELETE /api/groups/{name}` | CRUD |
| `GET /api/groups/{name}/status` | Per-machine serving status |

## Models

| Method + Path | Purpose |
|---|---|
| `GET /api/models` | All model configs (with variants) |
| `POST /api/models` | Save model (wizard save); llama.cpp keys (`flags`, device chips) pass through untouched |
| `GET/PUT/DELETE /api/models/{model_id}` | Read/update/delete one config |
| `POST /api/models/{model_id}/test` | Live load test (single model) |
| `POST /api/models/cleanup` | Remove configs whose GGUF file no longer exists |
| `POST /api/models/recommend` | Recommend a baseline placement (servers, device_order, split, flags) from GGUF size + live/detected hardware; math-only, no loads |
| `GET /api/models/scan-file` | Resolve a single path → model info |
| `GET /api/scan?path=&recursive=` | Directory GGUF scan (shards collapsed) |
| `GET /api/models/{model_id}/file` | GGUF file info + metadata |
| `POST /api/models/{model_id}/icon` | Set icon |
| `POST /api/models/{model_id}/pin` | Toggle pin |
| `GET /api/rpc-map` | **RPC<N> → {machine, resource} for every model** (visualizer ground truth) |
| `GET /api/safe-defaults` | Math-derived flags for a path (tuner.estimate) |

## Access / usage

| Method + Path | Purpose |
|---|---|
| `GET /api/views` | Access keys (masked) + grants + request limits |
| `POST /api/views/keys/generate` | Create key; accepts `limits: {day,week,month}` |
| `POST /api/views/keys/{mask}/update` | Update grants/admin/visibility/limits |
| `POST /api/views/keys/revoke` | Revoke by masked token |
| `GET /api/usage` | Caller's usage buckets/totals |
| `GET /api/usage/quota` | Current day/week/month request count, limits, reset times |
| `GET /api/usage/by-model` | Per-model usage series/totals |

Quota exhaustion on a generate path returns `429` with `Retry-After` and
rate-limit headers; Anthropic clients get the Anthropic error envelope.

## Load-balanced models

A model config may set `load_balance: true`; `servers`/`device_order` are
grouped by machine into full replicas. Clients still call the single public
model id. Relevant fields: `lb_strategy`, `lb_keep_warm`,
`lb_max_inflight`.

`GET /api/swap/loaded` collapses replica ids to the public id; evicting the
public id evicts all replicas.

## Tuning

| `GET /api/tune/estimate`, `GET /api/models/{id}/tune/estimate` | Pure-math VRAM fit estimate |
| `POST /api/models/{id}/tune/defaults` | Safe defaults (estimate-based, no loads) |
| `POST /api/models/{id}/tune/start` | Start live benchmark search (background thread) |
| `GET /api/models/{id}/tune/status` | Progress + trials |
| `POST /api/models/{id}/tune/cancel` | Cancel |
| `GET /api/models/{id}/tune/drift` | Historical best-vs-now comparison |
| `POST /api/models/{id}/tune/seed` | Seed a config as tune baseline |

The tuner ranks by a balanced TPS×PP score using cache-free short and long
prefill probes; see [tuner-internals.md](tuner-internals.md).

## Launch (single model)

| `POST /api/launch` | Stop old instances on its servers → RPC peers up → llama-server up; returns steps. Unreadable settings → `400` with the engine error |
| `POST /api/launch/stop` | Stop a model's processes |
| `GET /api/launch/active` | Per-machine serving booleans (cheap) |

## llama-swap (daemon)

| Method + Path | Purpose |
|---|---|
| `GET/POST /api/swap/settings` | Host, binary, port, config path |
| `GET /api/swap/preview` | Generate yaml + scripts without writing (dry run) |
| `POST /api/swap/push` | Push config + scripts to host |
| `POST /api/swap/launch` | Full orchestration (generate → push → start → health check) |
| `POST /api/swap/stop` | Stop daemon (peers stay up) |
| `GET /api/swap/status` | Running + port |
| `GET /api/swap/loaded` | Currently loaded model ids (from llama-swap) |
| `GET /api/swap/activity?limit=200` | Recent requests from llama-swap's activity log + per-model totals (scoped keys: granted models only, no client address) |
| `POST /api/swap/evict/{model_id}`, `/api/swap/evict-all` | Evict loaded models |
| `GET /api/swap/reload-status` | Async reload progress |

## Serve groups (model co-serving)

| `GET/POST /api/swap-groups`, `PUT/DELETE /api/swap-groups/{name}` | CRUD |
| Members are model ids; `swap`/`exclusive`/`persistent` map to llama-swap group behavior |

## Always Loaded (System page, unrestricted admins only)

Scheduled jobs that load chosen models (default 02:00 every day). Every route
answers 404 unless the caller is an admin key with the unrestricted chip on.
A job runs with the access key of the admin who saved it (stored encrypted in
the vault, re-checked before each run). Already-loaded models are skipped, a
run never unloads another model (serve-group rules), and loads go one at a
time through the gateway. A run missed by more than an hour (app down) waits
for the next time instead of firing late.

| Method & path | Purpose |
|---|---|
| `GET /api/always-loaded` | Jobs (without keys), loadable models with their serve group, loaded models |
| `POST /api/always-loaded/check` | `{models}` → `{conflicts}`: why they could never all stay loaded |
| `POST /api/always-loaded` | Create `{name, models, hour, minute, days, enabled}`; `days` are cron numbers 0=Sun..6=Sat, empty = every day. 400 on a serve-group conflict |
| `PUT /api/always-loaded/{id}` | Update (re-stores the saving admin's key) |
| `POST /api/always-loaded/{id}/enabled` | `{enabled}` pause/resume |
| `POST /api/always-loaded/{id}/run` | Run now (blocks; returns per-model loaded/skipped/failed) |
| `DELETE /api/always-loaded/{id}` | Delete the job (loaded models stay loaded) |

Model renames and deletes are followed automatically: saving a model under a
new id, removing a variant, or deleting a model updates every job **and every
serve group** that named it (a job left with no models is paused). A run skips
any model that no longer exists. Loads run one queue per box in parallel.

Jobs live in `config/always_loaded.json` (0600). `GET /api/auth/me` reports
`unrestricted_admin` so the UI can show the nav entry.

## Downloads / HF

| `GET /api/downloads` | Download job list |
| `POST /api/downloads` | Start download (`link` = `hf://repo/file`, `store` alias, `all_shards`) |
| `POST /api/downloads/{job_id}/retry` | Re-plan a failed/canceled job's bundle; already-present files are skipped, so this resumes the missing pieces |
| `POST /api/downloads/{job_id}/cancel` | Cancel |
| `GET /api/downloads/stores` | `store://` aliases |
| `GET /api/hf/search` | GGUF search (quant filters, author snapshots) |
| `GET /api/hf/models/{author}/{name}/gguf` | Repo file list |
| `GET /api/hf/access/{author}/{name}` | Gated-repo access check (uses HF token) |
| `GET /api/hf/companies` · `pipeline-tags` · `collections` · `collection` | Browse facets |
| `GET /img-proxy` | Cached image proxy for HF assets |

## UI state

| `GET/POST /api/flow/layout` | Visualizer node positions |
| `GET/POST /api/accordion` | Collapsible panel open/closed state |
| `GET/POST /api/settings` | App settings (model_dir, llama_bin, theme) plus the engine schema: responses carry `engine`, `hf_token_set`, and `ui_hints` (adapter vocabulary: labels, hidden panels, flag presets). POST accepts optional `engine` (enum-checked, `400` with valid values on a typo); writes go through the comment-preserving persister so unrelated keys and comments survive. Raw `hf_token` is never returned — only `hf_token_set` |
| `GET/POST /api/themes/custom`, `DELETE /api/themes/custom/{tid}` | Custom themes |

## Installer

| `POST /api/install-llama-cpp` | Detect existing local install, configure path |
| `POST /api/install-llama-cpp/install?name=` | Install the right prebuilt on one machine |
| `POST /api/install-llama-cpp/all` | Check all machines, optionally install missing |
| `POST /api/install-llama-swap?name=` | Install llama-swap on a machine if missing (local or via the agent); updates swap settings' binary |
| `POST /api/restart` | Restart this web app (POSIX/Windows aware) |

## Onboarding / quickstart

| Method + Path | Purpose |
|---|---|
| `GET /api/onboarding/recipes` | Curated starter models with hardware fit |
| `POST /api/onboarding/recipes/{id}/apply` | Download → configure → launch → warm one recipe |
| `GET /api/onboarding/recipes/jobs/{job_id}` | Recipe job phase / progress / error |
| `POST /api/onboarding/access-key` | Create a one-time quickstart access key |
| `GET /api/onboarding/pairing-command` | Per-platform peer-agent install/pair command |
| `GET /api/onboarding/clients?model=` | Copyable OpenAI/Anthropic/client configs, model list, live model selection |
| `POST /api/onboarding/test` | Test gateway + tiny completion |
| `GET /api/onboarding/safety` | LAN exposure / key / Tailscale checks |
| `POST /api/onboarding/local-store` | Pick the default local model root |
| `POST /api/onboarding/mark` · `GET /api/onboarding/metrics` | Local-only onboarding funnel timing |

## RPC security

| Method + Path | Purpose |
|---|---|
| `GET /api/rpc/security/status` | mTLS state, local proxy endpoints, certs |
| `POST /api/rpc/security/enable` | Generate/distribute certs, turn on mTLS, reload |
| `POST /api/rpc/security/disable` | Turn off mTLS, stop proxies/TLS fronts, reload |
| `POST /api/rpc/security/refresh` | Re-sync master-side client proxies |

## Misc

| `GET /api/fs/browse` | File explorer (local or per-machine, OS-aware) |
| `GET /api/embeddings|audio|vision/models` + `POST /api/embeddings` etc. | Test-tab inference probes |
| `GET /api/chat/models` + streaming `POST /api/chat` | Native chat test (model list with loaded flags, SSE chat completions via swap) |

## WebSockets

| Path | Purpose |
|---|---|
| `/ws/flow` | Parsed proxy-request events (visualizer left column) |
| `/ws/flow/upstream` | Token-chunk events (model currently streaming) |
| `/ws/flow/sched` | Per-tensor backend events from GGML_SCHED_DEBUG logs + peer rpc-server logs |
| `/ws/logs/stream` | **Raw** proxy+upstream lines for the Logs tab (`{src, line}`), primed ~1.5s |
| `/ws/swap/faults` | Structured model-load failure notices (one per model per cooldown) |
| `/ws/terminal` | Agent terminal (admin): `?agent=opencode\|hermes&cwd=&session=&cols=&rows=`; binary = input, text = JSON control, server sends `hello` then PTY bytes |

All log-feed WebSockets must tolerate llama-swap's history replay on
connect — the backend primes silently; clients ignore the first ~1.5s.

## Farm Addons — Memory (Qdrant / Obsidian)

Memory providers are key-scoped. `GET /api/addons/memory/access` reports what
the caller may use; the UI hides the Memory tab/cards accordingly.

| Method + Path | Purpose |
|---|---|
| `GET /api/addons/memory/access` | `{admin,qdrant,obsidian,show}` for this identity |
| `GET /api/addons/rag/providers` | RAG provider list (Qdrant) + status |
| `GET /api/addons/graph/providers` | Graph provider list (Obsidian) + status + `allowed` |
| `GET /api/addons/qdrant/status` | Docker availability + container state |
| `POST /api/addons/qdrant/install` | Pull/run the Qdrant container (admin) |
| `POST /api/addons/qdrant/start` / `stop` / `restart` / `remove` / `uninstall` | Container lifecycle (admin; uninstall keeps data) |
| `GET /api/addons/qdrant/logs` | Container logs (admin) |
| `GET` / `PATCH /api/addons/qdrant/config` | Docker/Qdrant config (admin; API key masked on GET) |
| `POST /api/addons/qdrant/recreate` | Recreate container from config (admin) |
| `GET /api/addons/qdrant/collections` | Collections the caller may see |
| `POST /api/addons/qdrant/collections` | Create collection (admin) |
| `GET` / `DELETE /api/addons/qdrant/collections/{name}` | Collection info / delete (scope-checked) |
| `GET /api/addons/qdrant/collections/{name}/sample` | Sample points with vectors |
| `GET /api/addons/qdrant/collections/{name}/points3d` | All points PCA/random-projected to 3D for the visualizer |
| `GET /api/addons/qdrant/graph` | Provider→collection graph data |
| `GET /api/addons/qdrant/activity` | Recent Qdrant point IDs + Obsidian note paths (provider-aware) |
| `GET /api/addons/qdrant/client-config` | Proxy-only client snippets (AI setup; tracks visualizer activity) |
| `POST /api/addons/qdrant/proxy` | Backward-compatible Qdrant passthrough (alias) |
| `POST /api/addons/rag/{provider}/proxy` | Provider-generic passthrough; 503 unless installed+running |
| `GET /api/addons/graph/{provider}/status` / `config` | Obsidian status/config (admin) |
| `PATCH /api/addons/graph/{provider}/config` | Save vault dir/ports/API key (admin) |
| `POST /api/addons/graph/{provider}/install` / `start` / `stop` / `uninstall` | Obsidian lifecycle (admin; uninstall keeps vault) |
| `GET /api/addons/graph/{provider}/client-config` | Obsidian test config (admin) |
| `GET /api/addons/graph/obsidian/notes3d` | Vault notes + wikilink graph in 3D (memory-scoped) |

Qdrant proxy body: `{"method","path","body"?,"params"?,"headers"?,"track"?}`.
It supports the whole Qdrant REST API (including binary snapshots) and only
answers when Qdrant is installed **and running**. Point reads/writes are
recorded (point IDs) and bump `data_rev` so open visualizers refresh; pass
`"track": false` only for bulk scans/visualization you do not want lighting
the brain. Internal app Qdrant calls re-enter this same public endpoint with
the caller's auth.

## Farm Addons — Terminals

| Method + Path | Purpose |
|---|---|
| `GET /api/addons/terminal/status` | Docker/container state, port, limits, egress allowlist |
| `POST /api/addons/terminal/install` / `start` / `stop` / `restart` / `uninstall` | Container lifecycle (admin; uninstall keeps per-user homes unless `purge=true`) |
| `GET` / `PATCH /api/addons/terminal/config` | Terminal config (admin; API key masked) |
| `GET /api/addons/terminal/logs` | Container logs (admin) |
| `POST /api/addons/terminal/exec` | Run a command as the caller's sandbox user |
| `GET /api/addons/terminal/user/output` / `POST /api/addons/terminal/user/input` | Read/send the caller's active shell |
| `GET /api/addons/terminal/artifacts` | List the caller's sandbox artifacts |
| `GET /api/addons/terminal/artifacts/download?path=` | Download an artifact |
| `POST /api/addons/terminal/artifacts/zip` | Zip selected artifacts (`{"paths": [...]}`) into one download |
| `DELETE /api/addons/terminal/artifacts?path=` | Delete an artifact |
| `POST /api/assistant/answer` | Resolve a pending `ask_user` or cloud-harness `farm_ask_user` form (`{"question_id", "answers": [{"selected", "custom"}]}`; legacy single `selected`/`custom` still accepted). 404 once answered or cancelled; every client then gets `ask_user_resolved` on `/api/assistant/settings/stream` |
| `GET /api/addons/terminal/client-config` | Sandbox client setup text |
| `GET /api/addons/compatibility` | Addon support matrix for host OS/arch (Docker and ARM gates) |

Agent PTY (`/ws/terminal`) is POSIX-only; Windows is explicitly unsupported
and should use the Docker-backed Open Terminal addon.

## Host dependencies (main machine)

| Method + Path | Purpose |
|---|---|
| `GET /api/host-deps` | Host dependency report for the app machine: `platform`, distro family, `arch`, per-dependency `{id,name,present,ready,satisfied,version,installable,install_command,url,required_by,reason}`, `missing` list |
| `GET /api/host-deps/{id}` | One dependency's status (`python`, `docker`, `node`, `uv`, `pipx`, `git`) |
| `POST /api/host-deps/{id}/install` | Install one dependency; streams NDJSON `{"event":"log"|"done"}`. Body `{"dry_run": true}` prints the OS/distro command only. Admin key required. |

Separate from peer engine installs (`/api/tools/install`): this resolves
dependencies on the machine running the app. See `docs/host-dependencies.md`.

## Harness

| Method + Path | Purpose |
|---|---|
| `GET /api/assistant/config` | Models, allowed Skills, MCP servers/tools, collections, memory state |
| `GET/POST/DELETE /api/assistant/history` | Legacy active-chat history |
| `GET/POST /api/assistant/chats` | List / create per-user chats |
| `GET/POST/DELETE /api/assistant/chats/{id}` | Open / save / delete one chat |
| `POST /api/assistant/chats/{id}/clear` | Clear one chat's messages |
| `GET/POST /api/assistant/settings` | Per-user models, skills, MCP servers, terminal preference, assistant name |
| `GET /api/assistant/usage/summary` | Farm quota, Harness daily tokens, Ollama/OpenRouter/DeepSeek usage, explicit unsupported rows; 60s cache (`?refresh=1`) |
| `GET /api/assistant/harness-backends` | ACP definitions, instances, availability/refusal reasons |
| `GET /api/assistant/harness-backends/models?definition=` | ACP model list for one definition |
| `POST /api/assistant/harness-backends/select` | Select the default ACP definition |
| `POST /api/assistant/system-prompt` | Preview the assembled dynamic system prompt for current capabilities + extra instructions |
| `GET /api/assistant/sessions/search?q=` | Search this owner's saved chats; returns chat ids, titles, and snippets |
| `GET /api/addons/prompts` | Installed prompt templates allowed for this key |
| `POST /api/addons/prompts` | Create a private prompt template |
| `GET/PUT/DELETE /api/addons/prompts/{slug}` | Read/update/delete a prompt (owner/admin rules) |
| `GET /api/addons/prompts/catalog` | PromptMD catalog with q/page/per_page/category/industry/usecase/sort |
| `POST /api/addons/prompts/install` | Install a prompt by catalog id or URL |
| `GET /api/addons/prompts/client-config` | Scoped prompt catalog/client instructions |
| `GET /api/addons/skills/curator` | Read-only skill curation proposals |
| `POST /api/addons/skills/curator/scan` | Run the skill curator (stale_days) |
| `GET /prompts`, `/prompts/index.json` | Prompt catalog for clients (header auth) |
| `GET /prompts/k/{token}/index.json` | Scoped prompt catalog (derived token in path) |
| `POST /api/assistant/companion/harness/poll` | Desktop companion long-poll: fetch the next terminal job |
| `POST /api/assistant/companion/harness/result` | Desktop companion: submit a harness job result |
| `GET /api/assistant/todos?chat_id=` | Master todo list for a chat |
| `GET /api/assistant/agents/board?chat_id=` | Shared run contract + board events |
| `GET /api/assistant/agents` | List the caller's sub-agents + capacity (optional `?model=`) |
| `GET /api/assistant/agents/stream` | SSE: live sub-agent status/step/delta events |
| `GET /api/assistant/agents/{id}` | Sub-agent detail/transcript |
| `POST /api/assistant/agents/{id}/cancel` | Cancel a running sub-agent |
| `GET /api/assistant/chief` | Chief of Staff operating picture (board, agents, memory, standing orders) |
| `POST /api/assistant/chief/directive` | Record a private standing directive/decision (`{text,title}`) |
| `GET /api/assistant/decisions` | Pending async Chief decisions |
| `POST /api/assistant/decisions/{id}` | Answer a pending decision (`{choice}`) |
| `GET /api/assistant/brain` | Brain stats + token budget (owner/per-model) + pending decisions + learned candidates + granted scopes + live metrics |
| `GET /api/assistant/brain/metrics` | Live save/recall/extract reliability, hit rate, and latency percentiles for this identity |
| `POST /api/assistant/brain/sync` | Rebuild the derived Qdrant index from active records; prunes superseded/expired ids (dimension-guarded) |
| `POST /api/assistant/brain/import` | Import a legacy Qdrant collection into the file store |
| `POST /api/assistant/brain/code/index` | Index an explicit farm-host git workspace into the Qdrant code lane |
| `POST /api/assistant/brain/extract` | Run the fact extractor now (episodes → structured facts) |
| `POST /api/assistant/brain/rerank/download` | Admin: fetch the optional ONNX reranker into `config/farm_addons/rerank` (`{force}`) |
| `POST /api/assistant/budget` | Set the daily token budget (`{limit}`, optional `model`, 0 = unlimited) |
| `GET /api/assistant/learning` | Pending learned-skill candidates |
| `POST /api/assistant/learning/propose` | Stage candidates from successful episodes |
| `POST /api/assistant/learning/{id}/promote` | Promote a learned-skill candidate |
| `POST /api/assistant/chat` | SSE chat; emits `memory`, `ask_user`, `tool_call`, `tool_result`, content/reasoning deltas, a structured `{"type":"done"}` marker, then `[DONE]`. The finished turn is persisted server-side before the terminal frame |
| `POST /api/assistant/warm` | Wait for selected models to be ready before a turn |
| `POST /api/assistant/steer` | Offer a message to this chat's running turn; `accepted:false` when none runs |
| `POST /api/assistant/docs/context` | Reconstruct pinned docs once for hidden chat-history context |
| `POST /api/assistant/ingest` | Extract + embed documents |
| `POST /api/assistant/decide`, `/decision` | Chat-integrated decision / Laya proxy |
| `POST /api/assistant/memory/ensure` | Create/return this user's assistant memory collection |
| `POST /api/assistant/memory/{create,clear,delete,document}` | Manage/reconstruct a granted collection |
| `GET /api/endpoints` | Per-user dynamic endpoint directory + all-in-one client config |
| `GET /api/addons/qdrant/client-config`, `/api/addons/terminal/client-config`, `/api/addons/graph/{provider}/client-config` | Per-system copy/download client setup |

## Auth model

Identity is the farm access key (`Authorization: Bearer` / `X-Api-Key`)
or the web-login session cookie, resolved by `src/access.py`; a scoped
key only sees/stops its granted models.

The control plane is **default-deny**: every `/api` and `/ws` route (and
root routes such as `/img-proxy`) requires a credential, including from
loopback. Unauthenticated requests get `401` (websockets close with 1008).
Only a small allowlist is public (`/`, `/static/*`, the favicon,
`/api/auth/{me,login,logout,bootstrap}`, `/api/version`, `/api/app-version`,
the single sign-on login trio `/api/auth/sso/{providers,<id>/start,<id>/callback}`)
plus the first-run window before any access key exists. SSO admin routes
(`/api/auth/sso/config`, `/api/auth/sso/<id>/test`) need an admin key; see
[sso.md](sso.md). `/docs`, `/redoc`,
and `/openapi.json` are disabled. Secrets never cross the API:
agent tokens appear only as `agent_token_set`, the HF token as
`hf_token_set`, and model configs as `private: true/false`-filtered.

## Farm Addons — Skills, Prompts, Plugins, Providers

### Providers

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/assistant/providers` | caller's providers (keys masked) |
| GET | `/api/assistant/providers/catalog` | built-in provider cards/presets |
| PUT | `/api/assistant/providers` | replace caller's provider list |
| POST | `/api/assistant/providers/discover` | verify base URL/key and discover models + contexts |
| POST/DELETE | `/api/assistant/cloud/models` | admin Ollama Cloud key/models |
| GET | `/api/assistant/cloud/status` | admin Ollama usage/balance |

Provider model IDs are `prov:<provider>:<model>`; contexts are stored per model.
The Anthropic card uses an internal loopback bridge; users never configure it.

### Skills

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/addons/skills` | scoped skill list + scoped catalog URL |
| GET | `/api/addons/skills/export.zip` | scoped export |
| POST | `/api/addons/skills` | create private skill |
| POST | `/api/addons/skills/upload` | upload zip (Windows paths/CRLF accepted) |
| POST | `/api/addons/skills/install` | admin URL/path install |
| GET/PUT/DELETE | `/api/addons/skills/{slug}` | read/update/delete with owner check |
| GET | `/api/addons/skills/catalog` | remote registry catalog |
| GET | `/api/addons/skills/index` | local registry index |

### Prompts

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/addons/prompts` | scoped prompts |
| POST | `/api/addons/prompts` | create private prompt |
| POST | `/api/addons/prompts/upload` | upload prompt zip |
| POST | `/api/addons/prompts/install` | install from URL/catalog id |
| GET | `/api/addons/prompts/export.zip` | scoped export |
| GET | `/api/addons/prompts/client-config` | client snippet + scoped URL |
| GET/PUT/DELETE | `/api/addons/prompts/{slug}` | read/update/delete with owner check |

### Plugins

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/addons/plugins` | admin installed plugins |
| POST | `/api/addons/plugins/install` | admin npm/url/path install |
| POST | `/api/addons/plugins` | admin save plugin |
| POST | `/api/addons/plugins/import` | admin zip import |
| GET | `/api/addons/plugins/{id}/download` | admin zip download |
| DELETE | `/api/addons/plugins/{id}` | admin delete |
| GET | `/api/addons/plugins/bundle` | companion bundle, filtered by key grant |
| GET/PUT | `/api/addons/commands` | shared commands |

Non-admin keys default to no plugins/MCP unless explicitly granted.

### Addon status/endpoints/backup

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/addons/status` | addon status |
| GET | `/api/addons/compatibility` | OS/arch compatibility matrix |
| GET | `/api/addons/endpoint` | configured addon endpoint |
| PATCH | `/api/addons/endpoint` | update addon endpoint |
| GET | `/api/addons/clients` | client config snippets |
| GET | `/api/addons/skill-md` | SkillMD catalog helper |
| GET | `/api/addons/backup.zip` | per-key scoped backup |
| POST | `/api/addons/backup/restore` | restore (config admin-only) |
| GET | `/api/endpoints` | all advertised API/WebSocket endpoints |
