# Architecture

## What the app is

A single FastAPI process (`src/app.py`) that:

1. Serves the web UI (`ui/templates/index.html` + `ui/static/*`) on :8199.
2. Exposes a JSON API the UI drives.
3. Manages remote machines **only** through the peer agent — starting/
   stopping `ggml-rpc-server` on peers, launching `llama-server`, pushing
   configs and files. Agents are installed from their own packages.
4. Owns the llama-swap daemon lifecycle and its generated config.
5. Subscribes to llama-swap's HTTP log streams and re-publishes them as
   WebSockets for the visualizer and live-logs tabs.
6. Serves a native Chat tab (vanilla JS + `GET /api/chat/models` / streaming `POST /api/chat`, forwarded server-side to llama-swap) — no separate chat service.
7. Runs the `:8090` gateway in-process: API keys, model grants, quotas, and
   routing to llama-swap or straight to an already-loaded model.
8. Hosts the **Harness** (`routes/assistant.py` + `assistant_*`): per-identity
   agent chat, task board, sub-agents, automations, memory, and the bridge to
   companion apps (`companion_harness.py`).
9. Hosts **Farm Addons** (`src/farm_addons/`): MCP servers aggregated behind
   one keyed `/mcp` endpoint, skills, prompts, plugins, memory backends and
   the terminal.

## How it works, in one breath

The machine running the UI is the master; everything else is a peer. Model
configs live as YAML, and each deployment chooses its topology: single-box
local, multi-box RPC, peer-local, custom runtime or MLX. The app generates
the exact launch plan/scripts (RPC peers first, llama-server last, or the
peer agent start for local deployments), and llama-swap fronts it all so
clients always hit one endpoint. The app also runs the `:8090` view/access
gateway in-process — no separate service to install. Secrets (agent tokens,
HF token) live in an encrypted vault on your box, never in configs, never in
scripts.

## Module map (src/)

| Module | Responsibility |
|--------|----------------|
| `app.py` | FastAPI assembly, middleware, startup/gateway lifecycle, the index page, and cluster ops (`__main__`). |
| `routes/` | APIRouter modules by feature: `flow`, `hf`, `chat`, `inference`, `scanning`, `swap`, `readiness`, `hardware`, `files`, `ui_state`, `views`, `install`, `tools`, `tools_install`, `auth`, `machines`, `models`, `settings`, `launch`. Each imports canonical modules directly. |
| `web_shared.py` | Cross-router HTTP policy: access-key model filtering, gateway URL/headers, private-model raw lookup, session cookie name, token masking. |
| `settings_store.py` | Canonical `settings.yaml` location + comment-preserving load/save + view-name lookup (shared by app and routers). |
| `update_state.py` | Shared lock for long-running update/install jobs. |
| `llama_version.py` | llama.cpp build/version probing + latest-release TTL cache. |
| `hf_icons.py` | Permanent model-icon cache (`config/model_icons.json`) shared by HF and model routes. |
| `swap_client.py` | Low-level llama-swap HTTP helpers (activity reads, unload proxy) shared by routes and startup. |
| `swap_apply.py` | Cascades major config mutations into the swap deployment: regenerate config/scripts + background daemon reload. |
| `machine_conn.py` | One-machine connectivity probe (local vs peer agent) shared by machine and scanning views. |
| `config_loader.py` | YAML CRUD store classes (`machines`, `groups`, `models`, `swap_groups`), model helpers (`list_models`, variant resolution), hardware fingerprinting, model↔hardware sync. Owns the engine enum vocabulary. Machine reads strip secret fields; all writes funnel through one vaulting/sanitizing save boundary. |
| `secret_fields.py` | Single naming policy for secret fields (`is_secret_key` / `strip_secret_keys`) shared by the machine store, API responses, and `farmctl` snapshot redaction. |
| `engine_registry.py` | Engine adapter seam (`llama_cpp`): `load_settings` applies the engine schema (enum — bad values are startup errors, never silent fallback); `get_engine(settings)` is the one seam app.py dispatches on. Adapters implement the `EngineAdapter` Protocol (build_command / probe / swap_entries / validate_model_config / validate_hosts / ui_hints); `LlamaCppAdapter` is pure delegation to rpc_manager/swap_manager. |
| `swap_gateway.py` | The `:8090` gateway (~1.5k lines): key/grant/quota checks, model-id rewrite, direct route to loaded models, drain before swaps, one-at-a-time cold loads, stuck-stop watchdog (see *Serving flow*). |
| `cascade_tune.py` / `cascade_launch.py` | Cascade engine models: Tune runs Cascade's probe on each machine (reports cached per command+model+binary+cards) and `cascade-plan.py --json`; the start script launches each peer's stage server through its agent, then the main server, and stops them together. |
| `load_balance.py` / `placement.py` | Replica selection across machines; device/layer placement used by the model editor and tuner. |
| `access.py` / `sso.py` | Access keys, grants, default-deny gate; single sign-on for companion apps. |
| `companion_harness.py` | Bridge between the Harness and companion desktop apps (jobs run on the user's machine). |
| `routes/assistant.py` | The Harness backend (~15.6k lines, the largest file): chat tool loop, sessions, per-identity store, board, memory, streaming. Helpers live in `assistant_*.py`. |
| `farm_addons/` | Addons: `manager.py` + `upstream.py` (one actor task per MCP server, see *Farm Addons*), `aggregator.py` (the `/mcp` endpoint), `skills.py`, memory backends, terminal. |
| `rpc_manager.py` | The biggest serving module (~3.4k lines): RPC server start/stop/status, port rolling, per-port state files, `build_llama_command`, `compute_rpc_map`, bash/PowerShell script generation, RDMA gating, llama-swap host bin resolution. |
| `rpc_tls.py` | Optional mutual-TLS transport wrapper for RPC: CA/peer/master certs, peer TLS ports, master-side client proxies. Existing RPC ports and numbering are unchanged. |
| `swap_manager.py` | llama-swap daemon: settings, `generate()` (builds full config.yaml plan from model configs), push, `launch()` orchestration, `stop()`, `reload_daemon()`, systemd/win/mac service paths, backup + validation. |
| `tuner.py` | (~3.2k lines) Math estimate (VRAM fit, KV bytes, split weights) + staged live benchmark search. Writes tuning results back into model configs. |
| `llamacpp_installer.py` | Downloads the right llama.cpp prebuilt per OS/vendor/arch/glibc and updates `llama_bin`. |
| `swap_installer.py` | Downloads the official llama-swap prebuilt per OS/arch, skip-if-present, updates swap settings' binary. Single-host tool — no fleet install. |
| `stats_collector.py` | GPU/CPU/RAM stats: local or peer-agent; three OS branches (linux `/proc`+nvidia-smi, Windows PowerShell, macOS sysctl/top). |
| `discovery.py` | LAN identity helpers: UDP peer-agent discovery + ARP/MAC healing. No network sweep. |
| `local_node.py` | Which machine am I? `is_local()` decides master vs peer everywhere. |
| `machine_tokens.py` | Peer-agent token lifecycle: farm-token generation, per-machine vault persistence, pairing + readiness guards. Extracted from `app.py` so HTTP routes don't own token policy. |
| `gpu_vendor.py` | Vendor normalization + device token prefixes (`CUDA0`, `ROCm0`, `SYCL0`, `Metal`). |
| `model_parser.py` | Directory scan for GGUF; collapses `-000XX-of-000YY` shards into one model. |
| `gguf_inspect.py` | Minimal GGUF metadata reader (arch, tensor count, MTP layers, byte sizes) without deps. |
| `path_resolver.py` | `store://` alias ↔ real path per platform (`config/stores.yaml`). |
| `hf_browse.py` / `hf_downloader.py` | Hugging Face GGUF search/collections + download jobs (single + shard fan-out), proxied through the app. |
| `secrets_vault.py` | Fernet vault in git-ignored `.env` (`FARM_SECRET_KEY`, `FARM_SALT`, `HF_TOKEN_ENC`, `AGENT_TOKEN_ENC`, `MACHINE_<ID>_AGENT_TOKEN_ENC`, mode 0600); agent tokens/HF token decrypted only at point of use, never written back to YAML or sent to the browser (`agent_token_set` / `hf_token_set` flags only). SHA-256+salt `hash_password`/`verify_password` for one-way fingerprints (login passwords only; no remote-login password transport). |
| `onboarding.py` | Curated recipes, client snippets, safety checks, pairing command, local onboarding metrics. |
| `quickstart.py` | Headless one-command flow: install engines → apply recipe → create key → test completion. |
| `routes/onboarding.py` | HTTP surface for the setup wizard, Connect page, safety card, and quickstart CLI. |
| `steps.py` | Shared step-runner for launch reports (used by both single-model launch and swap launch). |
| `reaper.py` | Conservative orphan `ggml-rpc-server` reaper: protects loaded/loading models, active `--rpc` endpoints, and young processes; kills only per-port orphans. |

## Two clusters of ownership (don't blur them)

**RPC cluster** (`rpc_manager`): per-peer `ggml-rpc-server` processes,
`--rpc` endpoint list, RPC<N> numbering, generated `start-*.sh` scripts.

**Swap daemon** (`swap_manager`): llama-swap itself — generates
`config.yaml` from every model config, pushes scripts + sidecar to the
host, launches via systemd/detached/Win32_Process.

Both produce step reports via `steps.run_steps`; files are pushed through
the peer agent (`/files/write`) or written locally.

## Engine registry (llama.cpp)

`engine_registry.py` is the only seam app.py branches on. Settings
`engine: llama_cpp` (default, backward compatible when the key is
missing); a typo is a startup error listing valid values. The adapter
implements the Protocol so callers get stable shapes:

| Operation | llama.cpp |
|---|---|
| command | RPC wrapper script / `llama-server --rpc` |
| probe | TCP port-open check |
| serving | multi-machine RPC cluster |
| stop | process group |
| hosts | any |
| kv cache | q4_0/q8_0 |

## Request flow (typical "Launch All")

```
UI (Launch tab) → POST /api/swap/launch
  → swap_manager.launch()
      → generate()          # builds plan: yaml + per-model scripts
      → backup + write yaml to host
      → push_scripts()      # SFTP scripts + swap-secrets.env sidecar
      → validate binary
      → stop leftovers
      → _start_linux_service / _start_windows_* (daemon start)
      → health check (port probe)
  ← steps report → UI renders
```

Single-model live launch: `POST /api/launch` → `rpc_manager` starts each
peer's rpc-server (`start_rpc`), then `_start_llama_server` on the master,
then waits for the HTTP port.

## Serving flow (runtime)

```
client → gateway :8090
  → key, model grant, quota; model id rewritten to the canonical id
  → model already loaded and serving?  → sent straight to its llama-server port
                                          (FARM_GATEWAY_DIRECT, in-flight requests counted)
  → otherwise (cold or swapping)       → llama-swap; a swap first drains in-flight direct
                                          requests of the models it will stop
                                          (FARM_GATEWAY_DRAIN_SECONDS); cold loads run one at a
                                          time so several multi-GB loads don't starve the NAS link
  → watchdog: a model stuck in "stopping" longer than FARM_GATEWAY_STUCK_STOP_SECONDS
    (default 180) gets its script processes ended (Linux, via /proc)
client → llama-swap :8080 (proxy)
  → matches model id → starts/keeps warm its wrapper script
    → script starts RPC peers through each agent (/rpc/ensure) + llama-server --rpc host:port,host:port
  → llama-server logs GGML_SCHED_DEBUG per-tensor lines + upstream chunks
    → app tails /logs/stream/{proxy,upstream} → WebSockets → UI
```

**Cascade models** (`llama_bin` is `llama-cascade-server`) skip `ggml-rpc-server`.
Their start script (`cascade_launch.py`) writes each peer's planned stage script
through the agent, starts it on the stage's own port, waits until every stage
listens, then runs the main server on llama-swap's port. When the main server
exits, every stage it started is stopped, so the model fails as one, like stock
RPC. The farm only uses Cascade's documented interfaces (probe report,
`cascade-plan.py --json`); Cascade runs without the farm.

## Farm Addons: MCP hosting

Each upstream MCP server (stdio, Streamable HTTP or SSE) is owned by one
long-lived asyncio task (`farm_addons/upstream.py`); every request to it goes
through that task's queue, so requests to one server run **one at a time**.
`aggregator.py` exposes all servers behind the keyed `/mcp` endpoint as
`<namespace>__<tool>`. A health loop (`manager.py`, every 30 s, 10 s timeout)
refreshes each server's tool list; a server busy with a tool call is skipped
(its refresh would queue behind the call), and a server in error or whose
process exited is reconnected. Spawned servers get a minimal environment
(`sanitized_env`): farm secrets never reach third-party server code.

## Frontend structure (ui/static/app.js)

Single global JS file, organized by tab: dashboard, machines, groups,
visualizer (`initFlowVisualizer`), logs (`initLogsTab`), models wizard
(`mowiz*`), downloads, tests (chat/vision/audio/embeddings), launch,
serve groups, settings. Tab activation dispatches via `data-tab` buttons
in `nav`. State kept in module-level maps (`flowModelMachines`,
`flowRpcMaps`, ...). Rendering is innerHTML-based with RAF coalescing.

**Bar animations:** CSS transitions on `.bar`/`.metric-fill` (width +
color, 0.8s) only work on persistent DOM nodes. Any polling renderer that
rebuilds cards must patch fills in place (`_upsertMachineCard` for
dashboard cards, per-job patching in `loadDownloads`) — full innerHTML
rebuilds make bars jump-cut. Overview totals use `style.width` on
persistent elements, so they transition naturally.

**Dashboard status colors:** machine cards carry `online` (green border
+ top line + glowing dot) or `offline` (red border + pulsing top bar +
red dot) classes — a down machine must read as DOWN, not just faded.
Motion (pulsing) is reserved for offline; healthy cards are static green.

## Companion local mode

The companion repo's `local/` is a near-complete copy of this app for its
local mode. `scripts/farm-sync.py` there keeps it in step: it records the farm
commit `local/` was synced from, copies farm-only changes, 3-way merges files
both sides changed, skips farm-only features (sign-in, remote access) and lists
shared files that need a hand port. Changes to shared modules here show up in
its weekly drift report.

## State copies (important)

- `config/*.yaml` — source of truth, edited by the app in-process.
- `~/.config/llama-swap/` on the host — generated output, overwritten on
  every push. Never hand-edit.
- In-memory: the running app holds parsed YAML; external edits need a
  restart to be seen.