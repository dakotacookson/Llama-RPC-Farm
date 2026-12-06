# Llama RPC Farm — Documentation Index

Web UI (FastAPI, port 8199) that manages a llama.cpp RPC cluster through
peer agents: a Linux master runs llama-swap + llama-server, peers run
`ggml-rpc-server`. Agents ship as separate platform packages.
Frontend is vanilla JS; all state lives in `config/*.yaml`.
In the running app, press `?` (or the **Help** button) for access-aware
help, and `Ctrl`/`⌘` + `K` for the command palette.

## Start here

- **New install:** [quickstart.md](quickstart.md) → [setup.md](setup.md) → [access.md](access.md) → client config in the app.
- **Add a machine:** [peer-agent.md](peer-agent.md) → [machines](api.md#machines) → [cross-platform.md](cross-platform.md).
- **Add/serve a model:** [model-loading.md](model-loading.md) → [models-and-variants.md](models-and-variants.md) → [tuner.md](tuner.md).
- **Use the Harness:** [assistant.md](assistant.md) → [cloud-providers.md](cloud-providers.md) → [harness-backends.md](harness-backends.md).
- **No farm (local Harness, sync later):** [standalone.md](standalone.md).
- **Memory:** [memory-brain.md](memory-brain.md) → [memory-addons.md](memory-addons.md) → [memory-evals.md](memory-evals.md).
- **Fix a problem:** [faq.md](faq.md) → [development.md](development.md) → **Help → Troubleshooting** in the app.
- **Inside the app:** press `?` for task-based Help; every topic links to related pages and can ask the Harness to search these docs.

## Reading order

| Doc | What it covers |
|-----|----------------|
| [quickstart.md](quickstart.md) | One-command solo demo, Docker, starter recipes, endpoints |
| [assistant.md](assistant.md) | Harness tab: per-user chat, tools/memory/terminal, cloud providers, usage-at-a-glance, ACP harnesses/tool parity, per-model contexts, sync and recovery |
| [standalone.md](standalone.md) | Local Harness without a farm: sidecar, Settings → Local, backups, signed catalogs, sync with a farm, packaging |
| [cloud-providers.md](cloud-providers.md) | Provider presets, discovery, usage/remaining matrix, per-model contexts, Anthropic bridge, endpoints |
| [prompts-addons.md](prompts-addons.md) | Prompt store, ownership, create/import/lifecycle tools, HTTP endpoints |
| [plugins-addons.md](plugins-addons.md) | Farm-managed desktop plugin catalog, runtime shims, per-key default-deny |
| [harness-terminal.md](harness-terminal.md) | LRF TUI (`harness`/`lrf`): login, models/providers, memory commands, machine header, `/retry`, reconnect/outbox, parity notes |
| [litellm-proxy.md](litellm-proxy.md) | Trial LiteLLM cloud gateway and the farm-managed Anthropic bridge |
| [setup.md](setup.md) | Full setup & installation guide: prerequisites, vault, machines, stores, llama.cpp build, llama-swap, gateway, client config, troubleshooting |
| [staging.md](staging.md) | Staging builds, auto-promote/manual PR promotion, unsigned macOS note |

| [raspberry-pi.md](raspberry-pi.md) | Raspberry Pi / Linux arm64: Bookworm vs Trixie install routes, agent, CPU-only RPC peers |
| [jetson.md](jetson.md) | NVIDIA Jetson/Tegra: GPU support by JetPack generation, CPU-only RPC on JetPack 4 (Nano/TX) |
| [topologies.md](topologies.md) | Single-box, RPC, peer-local, custom, MLX; deployment recipes and anti-patterns |
| [examples.md](examples.md) | Minimal worked examples and step-by-step smoke tests |
| [access.md](access.md) | Users, API keys, per-key model grants + request limits, gateway, client config |
| [sso.md](sso.md) | Single sign-on: Google, Microsoft, GitHub, Okta, Authentik, Keycloak, any OIDC provider |
| [benchmarks.md](benchmarks.md) | Real measured runs, how to reproduce them, and a template for submitting yours |
| [testing.md](testing.md) | In-app test bench and the development/e2e test suite |
| [faq.md](faq.md) | RPC speed, matching GPUs, Windows/macOS, security, common questions |
| [architecture.md](architecture.md) | Module map, request flow, data flow, what owns what |
| [api.md](api.md) | HTTP + WebSocket endpoints, grouped by tab |
| [cli.md](cli.md) | `farmctl`: headless CLI over the same API — status, models, start/stop, launch/unload, tune, assistant/ask, terminal/addons, machines/groups, doctor, snapshot |
| [host-dependencies.md](host-dependencies.md) | Main-machine host deps (Docker, Node, uv, git): OS/distro/arch-aware detection + install, API/CLI |
| [configuration.md](configuration.md) | All `config/` files: what each stores, who writes it, safe-to-edit rules |
| [secrets.md](secrets.md) | The Fernet vault, agent tokens, `.env` keys, sidecar, injection tests |
| [../SECURITY.md](../SECURITY.md) | Threat model, trusted-network rules, vulnerability reporting, hardening |
| [cross-platform.md](cross-platform.md) | Linux/Windows/macOS handling: remote exec patterns, process mgmt, paths, installer + glibc rules |
| [rpc-model.md](rpc-model.md) | RPC numbering, `compute_rpc_map`, device tokens, ports, generated scripts |
| [visualizer.md](visualizer.md) | Flow visualizer + Live Logs: data sources, sched parsing, attribution policy, priming |
| [tuner.md](tuner.md) | Auto-tune: math estimate, staged live search, safe defaults |
| [tuner-internals.md](tuner-internals.md) | Exact tuner phases, stages, TPS/PP ranking, constants, outputs |
| [memory-addons.md](memory-addons.md) | Memory tab: Qdrant RAG + Obsidian graph providers, memory-pool key grants, Points/Brain visualizer, activity, client configs |
| [memory-evals.md](memory-evals.md) | Formal memory evals: LongMemEval/LoCoMo adapters, recall@k, token-F1, optional model judge, ablations |
| [memory-brain.md](memory-brain.md) | Harness long-term memory: file-first store, tiers, provenance/promotion gate, scopes, recall lanes, core blocks, compaction contract |
| [chief-of-staff.md](chief-of-staff.md) | Chief of Staff: deterministic oversight, escalations, private directives/standing orders, scheduler tick |
| [terminals.md](terminals.md) | All terminal surfaces: admin Agent PTY (Linux/macOS only) and per-user Open Terminal sandbox (Docker; platform limits), security, artifacts |
| [mcp-addons.md](mcp-addons.md) | MCP host: keyed `/mcp` endpoint, registry/runtime, per-key grants, native-tool mirror and ACP cloud-harness caveats, client configs |
| [skills-addons.md](skills-addons.md) | Skills host: central catalog, private ownership, file/import flow, per-key scopes, derived-token URLs |
| [prompts-addons.md](prompts-addons.md) | Prompt library: private ownership, import/export, client catalog |
| [plugins-addons.md](plugins-addons.md) | Desktop plugin catalog, local execution, compatibility shims, grants |
| [addons-compatibility.md](addons-compatibility.md) | Linux/macOS/Windows and ARM compatibility matrix for each addon |
| [models-and-variants.md](models-and-variants.md) | Model configs, flags, device_order, variants, serve groups |
| [model-loading.md](model-loading.md) | **Start here: how a model can load** — single, remote-local, RPC split, load-balanced replicas |
| [development.md](development.md) | Running, testing, the string-assertion test style, common pitfalls (see also `AGENTS.md`) |
| [peer-agent.md](peer-agent.md) | Peer agent: agent-first transport, endpoints, discovery, auto-start, in-place updates, packaging roadmap |
| [release.md](release.md) | Rolling `main-latest` build pipelines and native artifacts |
| [distribution.md](distribution.md) | Docker/GHCR, Homebrew, winget, Proxmox, Unraid, CasaOS, TrueNAS |
| [secure-rpc.md](secure-rpc.md) | Optional mTLS transport for unauthenticated llama.cpp RPC |
| [reverse-proxy.md](reverse-proxy.md) | nginx TLS, proxy-aware auth, public exposure rules |
| [public-api.md](public-api.md) | Tailscale vs public 443 API setup and installer |
| [windows-signing.md](windows-signing.md) | Windows SmartScreen, code-signing options, and how to run an unsigned build safely |
| [gpu-e2e.md](gpu-e2e.md) | GPU backend E2E: hosted runner limits, self-hosted labels, ROCm/XPU/Metal |

## Quick orientation

```
src/app.py        FastAPI entrypoint (routes; logic lives in the modules below)
src/rpc_manager.py   RPC servers, llama-server commands, script generation
src/swap_manager.py  llama-swap daemon lifecycle + config push
src/tuner.py         model auto-tune (estimate + live benchmark search)
ui/static/app.js     single-page frontend (vanilla JS, ~6.5k lines)
config/              runtime state (YAML, CRUD'd by the app at :8199)
```

Agents: read `../AGENTS.md` first — it holds the traps and gotchas.