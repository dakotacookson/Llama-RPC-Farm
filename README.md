# Llama RPC Farm

[![Stars](https://img.shields.io/github/stars/dakotacookson/Llama-RPC-Farm?style=flat-square)](https://github.com/dakotacookson/Llama-RPC-Farm/stargazers)
[![Release](https://img.shields.io/github/v/release/dakotacookson/Llama-RPC-Farm?style=flat-square)](https://github.com/dakotacookson/Llama-RPC-Farm/releases)
[![CI](https://github.com/dakotacookson/Llama-RPC-Farm/actions/workflows/ci.yml/badge.svg)](https://github.com/dakotacookson/Llama-RPC-Farm/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/dakotacookson/Llama-RPC-Farm?style=flat-square)](LICENSE)

**True llama.cpp, from one box to your whole house.** One dashboard for
real llama.cpp serving: run a model on a single machine, pool GPUs and RAM
across machines over RPC, or serve many models on demand through
llama-swap — any mix of Linux, Windows, and macOS machines. Any client
that speaks OpenAI or Anthropic.

It started with the GPUs already in the house: a few machines, different
cards, and no clean way to make them one usable endpoint. Hand-rolled
`llama-server --rpc` scripts worked until a second model, a Windows box, or
a family member needed access. Llama RPC Farm is the dashboard that grew
out of that: stock llama.cpp underneath, one place to arrange machines and
models, and one OpenAI- and Anthropic-compatible endpoint on top.

![Quick tour: Flow Visualizer, model editor, hardware placement, downloads, tests, launch, and themes](docs/img/tour.gif)

- **Good fit:** spare GPUs across a few boxes, mixed OSes, one endpoint,
  stock llama.cpp flags, per-user model access and request limits.
- **Not the goal:** public multi-tenant serving, a new inference runtime,
  or automatic device discovery with its own scheduler. The farm drives
  stock llama.cpp builds; placement stays explicit and visible.

**[Download installers](https://github.com/dakotacookson/Llama-RPC-Farm/releases/latest)**
· [Quick start](#quick-start) · [Documentation](#documentation) ·
[Discussions](https://github.com/dakotacookson/Llama-RPC-Farm/discussions)

**Companion apps:** [Android + desktop clients for the Harness](https://github.com/dakotacookson/llama-farm-chat-companion)
· [Companion releases](https://github.com/dakotacookson/llama-farm-chat-companion/releases)

## What it does

- **Pool machines into one cluster** — pick which GPUs (and RAM) each box
  shares; peers run RPC servers started through the peer agent.

  ![Model editor: pick GPU/RAM chips across machines, device order at the bottom](docs/img/model-hardware-2026b.png)

- **Serve many models on demand** — llama-swap starts and stops each model's
  llama-server the moment a client asks, and frees the GPUs when it's done.
  Group models to run together, stay always-on, take turns, or run solo.

  ![Serve groups: per-cluster loading behavior](docs/img/cluster-behavior-2026b.png)

- **Keep it simple day to day** — live dashboard (VRAM, temp, RPC state),
  per-model flag editor, one-click generated launch scripts, auto-tuner.

  ![Cluster dashboard: live per-machine GPU/VRAM/temp status](docs/img/dashboard-2026b.png)

- **Share it with a team** — per-person access keys and groups, request
  limits, and optional single sign-on (Google, Microsoft, GitHub, Okta,
  Authentik, Keycloak or any OIDC provider) next to the built-in
  username/password login.

- **Farm Addons: MCP, Skills, Prompts, Plugins, Memory, Terminals** — host MCP
  servers behind one keyed endpoint; serve private Agent Skills and reusable
  prompts; publish a farm-managed desktop plugin catalog; run a RAG/memory stack
  (Docker-managed Qdrant, Obsidian graph, live Points/Brain visualizer); and give
  each user a Docker-managed Open Terminal sandbox. Access is per-key, with
  default-deny plugin/MCP grants. See [MCP addons](docs/mcp-addons.md),
  [Skills addons](docs/skills-addons.md),
  [Prompts addons](docs/prompts-addons.md),
  [Plugins addons](docs/plugins-addons.md),
  [Memory addons](docs/memory-addons.md), and [Terminals](docs/terminals.md).

- **Harness** — one per-user chat across chat, vision, audio dictation,
  document memory, and tools. Give the assistant a name, pick which Skills and
  MCP servers the model may use, optionally enable the per-user terminal
  sandbox, and watch the tool calls it makes. Live sync reconnects on its own;
  retries handle transient provider errors; an interrupted reply is detected
  and can be retried instead of silently lost. Cloud providers are configured
  per user from a preset card list (Ollama Cloud, OpenRouter, OpenAI, DeepSeek,
  Qwen, Gemini, OpenCode, Anthropic through a farm-managed bridge), with
  discovered per-model contexts. Settings and history stay scoped to the
  signed-in user. The **Help** modal (`?`) documents everything in-app, and the
  User page copies your API key, gateway URL, or both. See
  [Harness](docs/assistant.md) and the
  [Android/desktop companion apps](https://github.com/dakotacookson/llama-farm-chat-companion).

- **Cloud harnesses (ACP)** — run a Harness turn on an external agent runtime
  instead of the farm loop. Claude Code, Codex, Cursor, Kiro, GitHub Copilot,
  Antigravity, and OpenCode are supported through their official ACP adapters.
  Each host advertises only the adapters that are installed **and** signed in;
  the farm shows them as separate providers in the model picker, discovers
  their models dynamically from the agent, and keeps chat history, Skills,
  selected MCP upstreams, delegation, and machine context in the session.
  Harnesses are gated per access key, run only on the host's own credentials,
  and fail over to another configured host if one goes offline. The farm
  backend stays the always-on default. See
  [Harness backends](docs/harness-backends.md).

  <p align="center">
    <img src="docs/img/assistant-chat.png" alt="Harness with tools, memory, and sub-agents" width="90%">
  </p>
  <p align="center">
    <img src="docs/img/assistant-panels.png" alt="Harness Tools & Skills panel and Agents cards" width="80%">
  </p>
  <p align="center">
    <img src="docs/img/assistant-cloud.png" alt="Harness settings: optional Ollama Cloud provider" width="65%">
  </p>

- **Watch the cluster think** — the Flow Visualizer shows real per-tensor
  device assignment straight from llama.cpp's scheduler: which GPU on
  which machine is handling what, live, as models run. Pulsing GPUs are
  compute in flight.

  ![Flow visualizer: real per-tensor device assignment across your cluster](docs/img/visualizer-2026b.png)

- **Find and fetch models without leaving the farm** — the built-in
  Hugging Face browser searches the Hub with GGUF-aware filters (quant,
  task, company, collection), shows sharded variants as one model, and
  downloads them as self-contained per-model folders (weights + shards,
  `mmproj`/draft GGUFs, tokenizer metadata, license). Xet-backed repos use
  `hf_xet` when installed. Failed or canceled jobs have a real **Retry** that
  re-plans the bundle and resumes only the missing files.

  ![Hugging Face browser: search, filter by quant/task, download to a store](docs/img/downloads-2026b.png)

- **Store models your way** — either a shared NAS/CIFS mount
  (`storage_mode: shared`, every machine reads the same `store://`), or
  **Model sync** (`storage_mode: sync`) with a per-machine model dir; the
  farm copies missing GGUFs through the peer agent (no shell) from any
  machine that already has them.

- **Update a fleet safely** — engine updates stay per-machine, but a
  machine in a group only updates when **every** member can reach the same
  llama.cpp tag; the group update preflights each peer's assets and
  toolchain first and reports blockers instead of leaving a mixed-version
  cluster.

## Deployment topologies

Each model picks the topology that suits its hardware — automatically
(`launch_mode: auto`) or explicitly. All of them sit behind the same
llama-swap endpoint.

| Topology | Where inference runs | Use it when |
|---|---|---|
| **Single box** | one machine, no RPC | the model fits on one box. CUDA, ROCm, Vulkan, Metal and CPU-only are all first-class |
| **Multi-box RPC cluster** | host machine, with `--rpc` to peers | the model is too big for one box; pool GPUs and host RAM across machines |
| **Peer-local** | a peer, started through its agent | compute belongs on another box, but clients still use one farm endpoint |
| **Custom runtime** | an external OpenAI-compatible server the agent starts/stops | you already have a non-llama.cpp stack |
| **MLX** | Apple Silicon via `mlx_lm.server` | Mac-native serving without RPC or device flags |

MLX and custom runtimes are **separate runtimes, not llama.cpp RPC
peers** — one model is either MLX (one Mac), custom (one external server),
or llama.cpp (which may span boxes). Recipes, topology details, and
combinations to avoid: **[docs/topologies.md](docs/topologies.md)**.

## Quick start

### One command (solo demo)

```bash
curl -fsSL https://raw.githubusercontent.com/dakotacookson/Llama-RPC-Farm/main/scripts/quickstart.sh | bash
```

This installs the app and engines, downloads the tiny Qwen3-0.6B recipe,
launches llama-swap, verifies a completion, and prints the OpenAI and
Anthropic endpoints plus a generated access key. CPU-only is fine. Windows:
`irm .../scripts/quickstart.ps1 | iex`.

### Docker

```bash
docker compose --profile demo up --build          # tiny CPU model, fully automatic
docker compose --profile demo-wizard up --build   # CPU demo that opens the wizard
docker compose --profile solo up                  # normal single box
docker compose --profile gpu up                   # NVIDIA
docker compose --profile gpu-rocm up              # AMD ROCm
docker compose --profile gpu-intel up             # Intel SYCL/Vulkan
```

Demo data persists in the `farm-data` volume. GPU profiles need the host
driver/runtime exposed to Docker; NVIDIA uses device reservations, ROCm
needs `/dev/kfd` + `/dev/dri` + `render`/`video` groups, Intel/Vulkan needs
`/dev/dri`. Apple Metal cannot run in a Linux container — use the native
macOS app. Details: **[docs/distribution.md](docs/distribution.md)**.
Images are published to GHCR on every `main` build.

### Install a release (recommended)

Grab the newest
[release](https://github.com/dakotacookson/Llama-RPC-Farm/releases/latest):
Linux `.deb`, macOS `.pkg`, Windows `setup.exe` for the app, plus matching
peer-agent packages and a universal agent wheel. Packaged builds start at
login and include the embedded gateway.

### From source

```bash
./install.sh    # Linux/macOS     (Windows: install.bat)
./run.sh        # then open http://localhost:8199

./farmctl status                       # headless CLI over the same API
./farmctl start                       # start llama-swap (loads on demand)
./farmctl launch --model my-model     # warm ONE model
./farmctl tune my-model --start --wait # estimate, benchmark, save winner
./farmctl assistant --config          # Harness models/tools/memory
./farmctl ask "Summarize this" --model my-model  # stream one reply
./farmctl terminal --status           # Open Terminal addon
./farmctl addons --compatibility      # Linux/macOS/Windows/ARM support
./farmctl deps                        # host deps (Docker/Node/uv); --install ID
./farmctl doctor                      # readiness checklist
```

The install script sets up the app and Python environment only. A fresh
install opens a guided walkthrough: create the admin account, choose model
storage (**shared** NAS/CIFS store or **Model sync** with a local dir per
machine), then install engines. The dashboard's **Setup needed** panel
installs llama.cpp + RPC on peers and llama-swap on the swap host, and
reports anything still missing. Full walkthrough:
**[docs/setup.md](docs/setup.md)**.

> **LAN/VPN only.** llama.cpp's RPC server is unauthenticated by design.
> Keep RPC ports, the UI, and the gateway on a trusted network or VPN — do
> not port-forward them to the internet. The optional
> **[secure RPC transport](docs/secure-rpc.md)** wraps RPC in mutual TLS
> without changing llama.cpp or the existing port allocation. Details:
> **[SECURITY.md](SECURITY.md)** · [reverse-proxy.md](docs/reverse-proxy.md).

**No cluster yet?** Run it solo on one machine first — one GPU, several
GPUs, or CPU/RAM only. The same UI, model configs, and endpoint work when
you add peers later; nothing needs to be rebuilt. A two-machine test path
is in **[docs/examples.md](docs/examples.md)**.

For models that fit on one machine, the model editor can **load balance
full replicas**: select hardware across two or more machines, enable load
balance, and the farm runs one complete copy per machine, keeps them warm,
and distributes requests through the same public model name on `:8090`
instead of splitting the model with RPC. Details:
**[docs/models-and-variants.md](docs/models-and-variants.md)**.

### Let your AI agent do it

This repo ships an agent playbook (`AGENTS.md`). Tell your coding agent:

> Clone https://github.com/dakotacookson/Llama-RPC-Farm, open the folder,
> and follow the "AI agent quick playbook" in AGENTS.md to install and
> start the app. Then walk me through adding my machines and models per
> docs/setup.md.

## Connect a client

Point any OpenAI- or Anthropic-compatible client at the **gateway (`:8090`)**.
llama-swap (`:8080`) binds **loopback only** on a local swap host so the
gateway is the LAN-facing entry point; never expose `:8080` to the LAN. The in-app **Connect** tab generates
copyable configs and can test the endpoint. **User → Client config** shows
every system that identity can actually use (models, Qdrant proxy, MCP,
Skills, Obsidian, Terminal, Harness) with per-system copy/download cards
and an all-in-one AI setup config. Keys, per-user model grants, optional
daily/weekly/monthly request limits, and client configs:
**[docs/access.md](docs/access.md)**.

```bash
curl http://<master-ip>:8090/v1/chat/completions \
  -H "Authorization: Bearer sk-farm-XXXX" \
  -H "Content-Type: application/json" \
  -d '{"model":"my-model-128k",
       "messages":[{"role":"user","content":"hi"}],
       "stream":true}'
```

Anthropic Messages API clients (Claude Code, Cline, etc.) use the same key
and model grants:

```bash
curl http://<master-ip>:8090/v1/messages \
  -H "x-api-key: sk-farm-XXXX" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{"model":"my-model-128k","max_tokens":512,
       "messages":[{"role":"user","content":"hi"}]}'
```

The gateway adapts newer Claude Code requests (effort levels, mid-conversation
system messages) to what llama.cpp chat templates accept. Claude Code setup and
HTTPS via Tailscale: **[docs/access.md](docs/access.md#claude-code)**.

## Supported hardware

Master and peers can be any mix; llama.cpp decides the backends. This code
supports a wide matrix, but only a slice of it is battle-tested so far —
**everything untested below works exactly as the tested paths do (same
scripts, same probe, same dashboard), it just needs real-world users**:

| Setup | Status |
|---|---|
| x86_64 Linux (master & peers) | ✅ Tested — daily-driver config |
| NVIDIA GPUs, Linux (CUDA) | ✅ Tested by @dakotacookson — multi-GPU tensor-split, RPC + local GPU mix |
| NVIDIA GPUs, Windows peers | ✅ Tested by @dakotacookson — RPC over the peer agent |
| CPU + RAM sharing over RPC | ✅ Tested by @dakotacookson |
| Raspberry Pi 4/5, 64-bit (Trixie / Ubuntu 24.04) | ✅ arm64 prebuilt — CPU-only RPC peer or single-box (glibc ≥ 2.38) |
| Raspberry Pi 4/5, 64-bit (Bookworm) | ✅ source build — Bookworm's glibc 2.36 cannot load the arm64 prebuilt |
| NVIDIA Jetson Nano / TX (JetPack 4.6) | ✅ CPU-only RPC peer — CUDA 10.2 is too old for current llama.cpp GPU builds |
| AMD GPUs (ROCm/HIP, `rocm-smi` stats) | 🧪 Code paths complete, needs contributors to test |
| Apple Silicon (Metal backend) | ✅ Tested by @joshuamsalazar — Metal backend |
| Intel XPU (SYCL) | 🧪 Vendor supported in detection/scripts, untested |

Raspberry Pis are CPU-only over llama.cpp RPC (no VideoCore backend): use
one as a small single-box endpoint or as an extra RAM/CPU peer. Setup and
the Bookworm-vs-Trixie matrix: [docs/raspberry-pi.md](docs/raspberry-pi.md).
Legacy Jetson/Tegra boards (JetPack 4.6 / CUDA 10.2) are also CPU-only for
the same reason: [docs/jetson.md](docs/jetson.md).

Each backend speaks the same tokens (`CUDA0/1..`, `ROCm0/1..`, `Metal`,
`CPU`) and flows through identical launch scripts — see
[docs/rpc-model.md](docs/rpc-model.md) for internals. If your setup is in
the 🧪 rows and it works (or breaks), that's a valuable bug report /
contribution — [open an issue](https://github.com/dakotacookson/Llama-RPC-Farm/issues)
with your hardware, logs, and what you tried, or start a thread in
[Discussions](https://github.com/dakotacookson/Llama-RPC-Farm/discussions).
"Works on my box" reports are exactly what turns a 🧪 row into ✅.

## Performance

Pooling over RPC trades tokens/sec for reach. A split model across
machines will be slower per-token than the same model on one box — that's
physics, and it's the price of using GPUs that would otherwise sit idle.
If a model fits on one machine, keep it there.

Real auto-tune runs from the maintainer's fleet (server-reported llama.cpp
timings, decode tok/s, 64 generated tokens — not a controlled benchmark):

| Scenario | Model | Placement | Context | Decode |
|---|---|---|---|---|
| 4B Q4_K over RPC | 4B-class Q4_K | 3 Linux boxes, 6 GPUs, split `8,3,3,2,1,1` | 16k | ~130 tok/s |
| 27B Q8_0 over RPC + MTP | Qwen3.8-27B-Uncensored Q8_0 | 3 Linux boxes, 6 GPUs | 180k | ~24.6 tok/s |

The tuner writes every trial to `generated/tune-history.csv`. Methodology
and a report template: **[docs/benchmarks.md](docs/benchmarks.md)**.

## How is this different?

| | Llama RPC Farm | Hand-rolled llama.cpp RPC | exo |
|---|---|---|---|
| **Inference engine** | Stock llama.cpp builds | Stock llama.cpp | Its own runtime/device mesh |
| **Cluster setup** | UI: pick machines + GPU/RAM chips | You write the `--rpc` scripts | Automatic peer discovery |
| **Many models, one endpoint** | llama-swap on demand + serve groups | You wire it yourself | Different model/runtime model |
| **Lifecycle** | Start/stop/status per model and per machine | Shell scripts + manual cleanup | Managed by exo |
| **Mixed OS fleet** | Linux, Windows, macOS peers via typed agent | Per-OS scripts and quoting | Varies by support |
| **Client access** | Per-key model allowlists + `:8090` gateway | Not included | Not the focus |
| **Placement visibility** | Live per-tensor Flow Visualizer from llama.cpp sched logs | Logs only | Not llama.cpp sched |

The trade-off is deliberate: the farm does **not** invent a new inference
runtime. It drives the same llama.cpp binaries you would use by hand, so
every upstream flag and backend upgrade works as-is. If you already have a
working hand-rolled script, the farm removes the per-model/per-machine
script sprawl and adds llama-swap's on-demand start/stop, the dashboard,
and per-user keys. It is not a replacement for LocalAI/vLLM model zoos or
serving stacks — it is for people who want **stock llama.cpp** and explicit
control over where every layer runs. More:
**[docs/faq.md](docs/faq.md)**.

## Documentation

| Doc | What it covers |
|-----|----------------|
| [docs/quickstart.md](docs/quickstart.md) | One-command demo, Docker profiles, starter recipes |
| [docs/setup.md](docs/setup.md) | Step-by-step install, machines, stores, engines, clients |
| [docs/model-loading.md](docs/model-loading.md) | **How a model can load**: single machine, remote-local, RPC split, load-balanced replicas |
| [docs/topologies.md](docs/topologies.md) | Single-box, RPC, peer-local, custom, MLX; recipes and anti-patterns |
| [docs/access.md](docs/access.md) | Users, API keys, per-key model grants, gateway, client config |
| [docs/sso.md](docs/sso.md) | Optional single sign-on (OIDC + GitHub) beside password login |
| [docs/mcp-addons.md](docs/mcp-addons.md) | MCP host: one keyed `/mcp` endpoint, per-key server grants, client configs |
| [docs/skills-addons.md](docs/skills-addons.md) | Skills host: catalog, export zip, scoped tokens, OpenCode sync |
| [docs/memory-addons.md](docs/memory-addons.md) | Memory tab: Qdrant RAG, Obsidian graph, visualizer, per-key pools |
| [docs/benchmarks.md](docs/benchmarks.md) | Real measured runs, reproduction, submit your numbers |
| [docs/testing.md](docs/testing.md) | Test bench (chat/vision/audio/embeddings/decision) and test suite |
| [docs/faq.md](docs/faq.md) | RPC speed, matching GPUs, Windows, security, and common questions |
| [docs/architecture.md](docs/architecture.md) | Module map, request/data flow |
| [docs/rpc-model.md](docs/rpc-model.md) | RPC numbering, device tokens, ports, generated scripts |
| [docs/host-dependencies.md](docs/host-dependencies.md) | Main-machine host deps (Docker/Node/uv/git): OS-aware detection and one-click install |
| [docs/configuration.md](docs/configuration.md) | Every config file, what owns it — incl. `storage_mode` / model sync and engine selection |
| [docs/api.md](docs/api.md) | Full HTTP/WebSocket endpoint reference |
| [docs/staging.md](docs/staging.md) | Staging build prereleases, download testing, and manual promotion to main |
| [docs/assistant.md](docs/assistant.md) | Harness tab (under User): per-user chat, dictation, memory, selected Skills/MCP tools, optional terminal sandbox, agentic memory and document context |
| [docs/terminals.md](docs/terminals.md) | All terminal surfaces: admin Agent PTY (Linux/macOS) and per-user Open Terminal Docker sandbox, artifacts, platform limits |
| [docs/cli.md](docs/cli.md) | `farmctl` commands for tune, assistant/ask, terminal, addons, machines and groups |
| [docs/harness-terminal.md](docs/harness-terminal.md) | `lrf` / `harness` terminal client: install, commands, sync, and long-chat behavior |
| [docs/addons-compatibility.md](docs/addons-compatibility.md) | Addon support matrix for Linux, macOS, Windows, ARM/Raspberry Pi |
| [docs/tuner-internals.md](docs/tuner-internals.md) | Exact tuner phases and TPS/PP search stages |
| [docs/distribution.md](docs/distribution.md) | Docker/GHCR, Homebrew, winget, Proxmox, Unraid, CasaOS |
| [docs/reverse-proxy.md](docs/reverse-proxy.md) | nginx TLS, trusted proxy headers, public exposure rules |
| [docs/public-api.md](docs/public-api.md) | Tailscale or public 443 API setup (one-command nginx installer) |
| [docs/README.md](docs/README.md) | Full documentation index |

Security: **[SECURITY.md](SECURITY.md)**. Contributing:
**[CONTRIBUTING.md](CONTRIBUTING.md)**. Wrapped-engine licenses:
**[THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md)**.

## Community

- [Discussions](https://github.com/dakotacookson/Llama-RPC-Farm/discussions) — questions, setups, show and tell
- [Issues](https://github.com/dakotacookson/Llama-RPC-Farm/issues) — bugs and hardware reports
- [Roadmap](https://github.com/dakotacookson/Llama-RPC-Farm/issues/108) — what would make the farm more useful to you
- Hardware reports wanted: [AMD ROCm #105](https://github.com/dakotacookson/Llama-RPC-Farm/issues/105), [Intel SYCL #107](https://github.com/dakotacookson/Llama-RPC-Farm/issues/107)
- Benchmarks wanted: [1 vs 2 vs 3 boxes #106](https://github.com/dakotacookson/Llama-RPC-Farm/issues/106)

## Standing on giants

This project is an orchestration layer only — the engines are the real
work of two projects we build on and depend on, installed as required
downloads (both MIT-licensed):

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)** — `llama-server`,
  `ggml-rpc-server`, tensor splitting, Metal/CUDA/ROCm/SYCL backends.
- **[llama-swap](https://github.com/mostlygeek/llama-swap)** — the
  on-demand model start/stop proxy behind the one endpoint.

We do not copy or modify their code — the farm talks to them by
downloading official builds and over HTTP.

The catalogs are other people's work too. Thank you to:

- **[SkillMD](https://skillmd.com)** and **[skills.sh](https://skills.sh)** —
  the Agent Skills catalog, sitemap index, and registry search APIs.
- **[PromptMD](https://promptsmd.com)** — the public prompt catalog used by
  the Prompt Library.
- **[MCP Registry](https://registry.modelcontextprotocol.io)** — the official
  Model Context Protocol server registry.
- **[awesome-opencode](https://github.com/awesome-opencode/awesome-opencode)** —
  the OpenCode plugin registry used by the plugin catalog.
- **[Qdrant](https://qdrant.tech)** and the **Obsidian Local REST API** —
  memory, vector search, and note-graph integrations.

Catalog availability and metadata belong to those projects. The farm only
adapts their public APIs and always links back to the source where possible.

### Design giant: OpenCode

The Harness chat and terminal interface also stand on the shoulders of
**[OpenCode](https://opencode.ai)**. Its terminal harness was a massive design
inspiration for LRF: the calm terminal-first workflow, focused composer,
session-first navigation, command palette, theme language, and the way thinking
and tool activity stay visible without overwhelming the answer.

We did not copy, vendor, or incorporate OpenCode source code — the Harness
here is an independent implementation built for Llama RPC Farm. Thank you to
the OpenCode team and community for showing what a fast, focused, humane agent
harness can feel like.


## Verifying releases

Every release includes `SHA256SUMS.txt`, `SHA256SUMS.sig`, and the project
public key `release-signing-public.pem`. Verify before installing:

```bash
openssl pkeyutl -verify -rawin -pubin   -inkey release-signing-public.pem   -sigfile SHA256SUMS.sig -in SHA256SUMS.txt
sha256sum -c SHA256SUMS.txt
```

Full license details:
[THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md).

## Status

Current release line: **3.0.x** — see
[GitHub Releases](https://github.com/dakotacookson/Llama-RPC-Farm/releases)
for the newest build and installers. llama.cpp RPC + llama-swap is the
supported engine. The rolling build publishes Linux `.deb`, macOS `.pkg`,
and Windows `setup.exe` artifacts, plus the peer-agent packages, on every
`main` build.

### Local HTTPS / certificate pinning

For a paid-CA-free deployment, generate a local CA and server certificate:

```bash
./scripts/farm-tls.sh
. ~/.config/llama-farm/tls/farm.env
```

Restart the farm after sourcing `farm.env`. The script prints the certificate
SHA-256 pin. Connect first-party clients with:

```bash
lrf --url https://your-host:8199 --pin-sha256 <fingerprint>
```

Non-loopback plain HTTP is rejected by the TUI unless `--allow-http` is passed
explicitly for a trusted LAN. Tailscale HTTPS remains the easiest trusted option.

A supplemental installer/EULA notice is included in [EULA.md](EULA.md). It is
informational only; the AGPL controls if there is any conflict.

Licensed under **AGPL-3.0** (this project's own code; download engines
llama.cpp and llama-swap remain MIT under their own terms). Network use of
modified versions must offer the corresponding source under AGPL-3.0. If it saves you a GPU headache, the GitHub
**Sponsors** button is right up there. Contributions welcome — see
[CONTRIBUTING.md](CONTRIBUTING.md); every PR is review-approved by the
maintainer.
