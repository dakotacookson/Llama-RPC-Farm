# agents/ — codebase area skills

Version-tracked library of **codebase-area editing skills**. Each skill is
scoped to **one area of the codebase** and tells an AI agent exactly how that
area is wired and how to safely modify it — so changes are faster and less
likely to break invariants.

`AGENTS.md` is the general map. These area skills are the deep, specific
playbooks. **Before editing an area, read its skill first.**

> These skills are code-editing playbooks, not shipped runtime code. They are
> committed to the repo so any agent/contributor can use them; they include no
> secrets (validated pre-commit).

## Layout

```
agents/
  README.md              # this index
  _template/TEMPLATE.md  # copy this to start a new area skill (not SKILL.md, so it isn't auto-loaded)
  <area>/SKILL.md        # one codebase-area editing skill per folder (44 built)
  team/                  # tailored role agents (see "Agent team" below)
    README.md
    project-manager.md developer.md qe.md secops.md devops.md
    docs-site-writer.md web-designer.md code-reviewer.md
```

One folder per area, each containing `SKILL.md` (frontmatter + playbook).
Optional extra reference files (`.md`) may sit beside it for deep detail.

## Agent team

`agents/team/` holds the eight tailored role agents: project-manager,
developer, qe, secops, devops, docs-site-writer, web-designer, and
code-reviewer. They read the area skills here before editing. See
**`agents/team/README.md`** for roles, how to activate them in opencode
(symlink/copy into `.opencode/agent/`), and workflow recipes.

## Skill format

Every `SKILL.md` starts with YAML frontmatter so it is loadable as a skill:

```yaml
---
name: <area>                     # must match the folder name
description: <what area + when to use it>   # routing hint for the agent
area: <path/group in the repo>
files:                           # the files this skill owns
  - src/<module>.py
  - ui/static/app.js
---
```

Then the body should cover, in this order:

1. **What this area is** — one paragraph, mental model.
2. **Ownership map** — which file owns what; single sources of truth.
3. **Invariants / traps** — verified, non-obvious rules; breaking these causes
   silent bugs. Cite `file:line` where it helps.
4. **Recipes** — step-by-step for the common edits (add / edit / remove / wire
   a new X), including which files change together.
5. **Persistence / config / secrets** — where state lives.
6. **Verify** — exact commands (tests, `py_compile`, `node --check`).
7. **Sync obligations** — docs / `farmctl` / public-site updates if user-facing
   (see `AGENTS.md`).

## Build status / roadmap

P0 = highest risk / most trafficked (build first); P1 = high; P2 = nice-to-have.
"built" = skill authored; everything else is planned.

### Backend core
| Area | Folder | Pri | Status |
|---|---|---|---|
| App runtime (FastAPI assembly, startup, gateway takeover, flags) | `app-runtime/` | P0 | ✅ |
| Config & settings (comment-preserving YAML, stores, write boundary) | `config-settings/` | P0 | ✅ |
| Secrets vault (Fernet, agent tokens, sidecar, injection quoting) | `secrets-vault/` | P0 | ✅ |
| Access & auth (keys, logins, grants, default-deny gate) | `access-auth/` | P0 | ✅ |
| Fleet & machines (identity/MAC, discovery, hardware, groups) | `fleet-machines/` | P0 | ✅ |
| Models catalog (model YAML, variants, GGUF, store://, placement) | `models-catalog/` | P0 | ✅ |
| Model sync (shared vs sync storage, agent file transfer) | `model-sync/` | P1 | ✅ |
| Stats & telemetry (GPU/RAM, history, usage quotas, captures) | `stats-telemetry/` | P1 | ✅ |
| Onboarding & quickstart (recipes, wizard, pairing) | `onboarding-quickstart/` | P1 | ✅ |
| HF downloads (search, shard fan-out, icons) | `hf-downloads/` | P1 | ✅ |
| Realtime streams (llama-swap logs → WS, sched/flow parsing) | `realtime-streams/` | P1 | ✅ |

### HTTP routes / API
| Area | Folder | Pri | Status |
|---|---|---|---|
| HTTP API contract (web_shared policy, shapes, route conventions) | `http-api-contract/` | P1 | ✅ |
| Inference & test API (chat stream, embeddings/audio/vision tests) | `inference-test-api/` | P2 | ✅ |
| Client config endpoints (data-driven `/api/endpoints`) | `client-config-endpoints/` | P1 | ✅ |

### Serving & engines
| Area | Folder | Pri | Status |
|---|---|---|---|
| RPC cluster (numbering, deterministic ports, scripts, mTLS, reaper) | `rpc-cluster/` | P0 | ✅ |
| Swap daemon (llama-swap config gen, push, lifecycle, serve groups) | `swap-daemon/` | P0 | ✅ |
| Swap gateway (`:8090` proxy, views/keys, quotas, replica rewrite) | `swap-gateway/` | P0 | ✅ |
| Engine registry (the one engine seam, manifest/UI hints) | `engine-registry/` | P1 | ✅ |
| Tuner (VRAM estimate + staged benchmark, write-back) | `tuner/` | P1 | ✅ |
| Load balance (per-machine replicas, co-serve, cold-start retry) | `load-balance/` | P1 | ✅ |
| Engines installer (llama.cpp/llama-swap by OS/vendor/arch/glibc) | `engines-installer/` | P1 | ✅ |

### Farm Addons
| Area | Folder | Pri | Status |
|---|---|---|---|
| Addons core (shared config/scoping/compat/backup/status) | `addons-core/` | P1 | ✅ |
| Addons — MCP (aggregated `/mcp`, upstream manager, grants) | `addons-mcp/` | P1 | ✅ |
| Addons — Skills (install/export, derived-token host, catalog) | `addons-skills/` | P1 | ✅ |
| Addons — Agents (private custom roles, per-key allowlist, `/agents` host) | `addons-agents/` | P1 | ✅ |
| Addons — Memory (Qdrant RAG, Obsidian, visualizers, tracking) | `addons-memory/` | P1 | ✅ |
| Addons — Terminals (Open Terminal sandbox, agent PTY, artifacts) | `addons-terminal/` | P1 | ✅ |
| Assistant (per-identity store, streaming tool loop, ingest) | `assistant/` | P1 | ✅ |

### Frontend / UI
| Area | Folder | Pri | Status |
|---|---|---|---|
| Themes (Settings → Theme, tokens, built-in + custom) | `themes/` | P1 | ✅ built |
| UI shell (nav, app.js core/api/auth, settings/access tabs) | `ui-shell/` | P0 | ✅ |
| UI dashboard & fleet (overview cards, machines, groups, stats) | `ui-dashboard-fleet/` | P1 | ✅ |
| UI model editor (flags triple-view, variants, device chips, tune) | `ui-model-editor/` | P0 | ✅ |
| UI downloads & HF (browser, jobs, file explorer) | `ui-downloads-hf/` | P2 | ✅ |
| UI launch & serve groups (launch, groups, metrics, perf) | `ui-launch-servegroups/` | P1 | ✅ |
| UI visualizer & logs (flow, sched WS, live logs, backdrops) | `ui-visualizer-logs/` | P1 | ✅ |
| UI addons (MCP/Skills/Agents/Memory/Terminal tabs) | `ui-addons/` | P1 | ✅ |
| UI assistant (chat/vision/audio/embeddings/decision tabs) | `ui-assistant/` | P1 | ✅ |
| TUI shell (Go/Bubble Tea Harness: modal navigation, pickers, board overlay) | `tui-shell/` | P1 | ✅ |

### Infra / packaging / deploy / cross-cutting
| Area | Folder | Pri | Status |
|---|---|---|---|
| Installer & bootstrap (venv/uv, roles, services) | `installer-bootstrap/` | P1 | ✅ |
| Peer agent (the only peer transport; typed endpoints, TLS, files) | `peer-agent/` | P0 | ✅ |
| Packaging & release (PyInstaller, installers, CI, GHCR) | `packaging-release/` | P1 | ✅ |
| Deploy & ops (run/restart, nginx/443, remote install, docker) | `deploy-ops/` | P1 | ✅ |
| farmctl CLI (API-only commands + wire contracts) | `farmctl-cli/` | P1 | ✅ |
| Docs & site sync (docs index + mandatory sync process) | `docs-site-sync/` | P1 | ✅ |
| Public site (sibling repo; separate theme studio) | `public-site/` | P2 | ✅ |
| Testing & verification (pytest, exact-string asserts, syntax gates) | `testing-verification/` | P1 | ✅ |

## Ordering & overlap notes

- **Foundations first:** `config-settings` + `secrets-vault`, then
  `app-runtime` + `http-api-contract`, then the P0 spine: `rpc-cluster`,
  `swap-daemon`, `access-auth`/`swap-gateway`, `fleet-machines`+`peer-agent`,
  `models-catalog`+`ui-model-editor`, `ui-shell`.
- **Shared-file hotspots (assign one owner):**
  - `src/config_loader.py` → `config-settings` owns the store/write boundary;
    `fleet-machines`/`models-catalog`/`engine-registry` own their domain methods.
  - `src/access.py` → owned by `access-auth`; `swap-gateway` and
    `client-config-endpoints` only consume it.
  - `src/usage_collector.py` → lives in `stats-telemetry`; policy lives in
    `access-auth`/`swap-gateway`.
  - `ui/static/app.js` + `style.css` + `index.html` → build `ui-shell` first,
    then per-tab skills cite function ranges instead of duplicating core.
- **Possible merges if the library feels too big:** `app-runtime` +
  `http-api-contract` → `app-http-core`; `access-auth` + `swap-gateway` →
  `access-gateway`; `model-sync` → into `models-catalog`; `engine-registry`
  into `swap-daemon`.
- **Keep separate:** `themes` vs `public-site` (two unrelated theme systems);
  `docs-site-sync` vs `public-site`; `peer-agent` vs `fleet-machines`;
  `installer-bootstrap` vs `engines-installer`.

## Add a new area skill

1. `mkdir agents/<area>` and copy `agents/_template/TEMPLATE.md` to `agents/<area>/SKILL.md`.
2. Set frontmatter `name: <area>` (matches folder), a sharp `description`, and
   the `files:` it owns.
3. Fill the body from the section list above using **verified** facts (read the
   code; do not guess). Cite `file:line`.
4. Add a row to the **Build status** table.
5. Keep it tight — this is a playbook, not a copy of the source.
