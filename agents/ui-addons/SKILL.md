---
name: ui-addons
description: Farm Addons UI — MCP server host (registry, ACE editor, env/services), Skills install/serve/registry index, Memory (RAG/Qdrant, graph, 3D visualizer), and the terminal sandbox panel. Load when editing addons tabs/functions (~app.js:12573-16633), `/api/addons/*`, skills hosting, registry paging, or the 3D canvas visualizers.
area: frontend
files:
  - ui/static/app.js (MCP 12573-13668, Skills 13669-14274, Memory/RAG/viz 14275-16196, terminal addon 16556-16633)
  - ui/templates/index.html (#tab-addons-mcp 1653-1860, #tab-addons-skills 1861-1967, #tab-addons-rag 1968-2148, #tab-addons-terminal 2149-2182; ACE vendored 2498-2505)
  - ui/static/style.css (Farm Addons 6636-6759: registry filters 6636, loading 6667, banner 6688, memory hub 6707, addons hero/cards 6713, MCP filters 6724, memory viz toggle 6736, agent terminals 6742)
  - src/routes/addons_mcp.py
  - src/routes/addons_skills.py
  - src/routes/addons_qdrant.py
  - src/routes/addons_graph.py
  - src/routes/addons_terminal.py
  - src/routes/addons_status.py
  - src/routes/skills_host.py
---

# Farm Addons — MCP, Skills, Memory, Terminals

## What it is

Farm Addons is four mostly-independent sub-apps behind gated nav: host MCP
servers, install/serve Agent Skills, manage memory backends + a 3D visualizer,
and a Docker sandboxed terminal. They share the addon hero/card CSS and the
`/api/addons/*` auth/feature-gate surface but almost no JS state.

## Ownership map

| Sub-app | app.js functions | index.html | Backend |
|---|---|---|---|
| MCP servers | `addonsAceInit` 12588-12599, `renderAddonsRuntimes` 12601-12612, `renderAddonsUpdates` 12613-12620, `renderAddonsServers` 12621-12674, `addonsServerAction` 12675-12718, registry 12720-13023, editor/env/deps 13024-13158, `openAddonsEditor` 13159-13211, `_addonsReadSpec` 13212-13234, save/validate 13235-13268, backup 13285-13345, skillmd/clients 13346-13398, `loadAddonCompatibility` 13434-13460, `loadAddonsMcp` 13461-13491, access grids 13492-13601 | `#tab-addons-mcp` 1653-1860 (`#addons-code`, `#addons-env-rows`, `#addons-dep-rows`, modals) | `addons_mcp.py`, `addons_status.py` |
| Skills | `addonsSkillsMsg` 13675-13681, `renderAddonsSkills` 13689-13730, `loadAddonsSkills` 13731-13767, view/install/upload/export/create 13768-13873, clients 13874-14034, index/pagination 14035-14239, `showAddonsTextModal` 14240-14274 | `#tab-addons-skills` 1861-1967 | `addons_skills.py`, `skills_host.py` |
| Memory hub | `refreshMemoryNavVisibility` 14275-14287, `loadMemoryHub` 14311-14389, `openMemoryPanel` 14390-14400, graph 14401-14658, `loadVizCollections` 14659-14684, palette 14697-14758 | `#tab-addons-rag` 1968-2148 (`#memory-hub`, panels) | `addons_qdrant.py`, `addons_graph.py` |
| Memory visualizer | activity polling 14759-14819, 3D renderers 14820-15886 (`renderCloud3D` 14972, `renderBrain` 15301, `renderBrain3D` 15605), `runMemoryViz` 15887-15947 | `#memory-viz-canvas` ~2120 | `addons_qdrant.py` `/api/addons/qdrant/collections/*/points3d`, `/activity` |
| RAG / Qdrant | `loadRagProviders` 15948-15974, `openRagProvider` 15975-15983, `loadAddonsRag` 15988-16028, `loadQdrantCollections` 16029-16059, `loadQdrantConfig` 16065-16127, `loadRagIngest` 16128-16152, `ragIngestRun` 16153-16196 | `#memory-panel-rag` 1980-2100 | `addons_qdrant.py`, `addons_graph.py` |
| Terminal addon | `loadTerminalAddon` 16557-16606, `_termAddonAction` 16584-16606, `_termOutputText` 16607-16633 | `#tab-addons-terminal` 2149-2182 | `addons_terminal.py` |

## Invariants & traps

- **Registry catalog is client-paged after a streamed fetch.**
  `loadAddonsRegistryCatalog` reads `/api/addons/mcp/registry/stream` as NDJSON,
  appends `event === "page"` items into `_addonsRegResults` deduped by
  `name@version`, then `applyAddonsRegistryFilters`/`renderAddonsRegistryPage`/
  `renderAddonsPager` paginate **in memory** (`app.js:12921-12971`,
  12756-12901); server search only supplements. Don't switch to offset paging.
- **ACE is a real editor, mounted once.** `addonsAceInit` creates the editor on
  `#addons-code` (JSON/monokai) and caches `_addonsAce` (`app.js:12588-12599`;
  vendor scripts `index.html:2498-2505`). Read/write via `ace.getValue/setValue`
  (`_addonsReadSpec` 13212-13234) — never edit the `#addons-code` DOM.
- **Env values and Docker services are structured rows.** `renderAddonsEnvRows`
  /`readAddonsEnvRows` and `renderAddonsDepRows`/`readAddonsDepRows`
  (13060-13158) are the only readers/writers; env values are vault-backed and
  are never echoed back (only presence).
- **3D visualizers are page-scoped and expensive.** `renderCloud3D`/
  `renderBrain`/`renderBrain3D` run their own RAF loops; `runMemoryViz`
  orchestrates. Activity polling (`startVizActivityPolling` 14787-14819) ticks
  every 1.5s but returns early when hidden or off the RAG tab;
  `stopVizActivityPolling` (14780-14786) runs from the tab handler else
  (`app.js:452-458`). Never leave it running off-tab.
- **Memory nav is access-gated.** `refreshMemoryNavVisibility` (14275) hides the
  `addons-rag` button when `/api/addons/memory/access` says no pool, and bounces
  to Dashboard if active. MCP/Skills/Terminals use `loadAddonCompatibility`
  (13434) and the terminal template gate (`index.html:2148`).
- **Skills URLs use derived tokens, never API keys.** `skills_host.py` serves
  `/skills/k/<hmac>`; `addonsSkillsClientsText` (13892) and the client/snippet
  modals build those URLs. Never place a raw access key in a URL (logs,
  referrers, history) — prefer `Authorization: Bearer`.
- **Qdrant is proxy-only.** Activity/viz reads use
  `/api/addons/qdrant/*` (including point paths); direct `:6333` calls are
  untracked. `data_rev` bumps refresh open visualizers. Don't add a second
  tracker in the UI.
- **Artifacts belong to the Assistant/Terminal sandbox.**
  `/api/addons/terminal/artifacts` backs the Assistant Artifacts pane; keep
  paths under the sandbox `artifacts/` dir — never accept a host path.

## Recipes
### Add an addon sub-tab

1. Add the nav button under the Farm Addons `nav-sec` (`index.html:88-94`) and a
   `#tab-addons-<name>` section.
2. Add the tab handler branch in `app.js:453-467` (`loadAddons*` on enter,
   cleanup in `else`).
3. Gate visibility server-side (access) and/or via `loadAddonCompatibility`.
4. Add CSS under `style.css:6636-6759`.
5. Run `node --check ui/static/app.js`.
### Add an MCP server field / service

1. Input in `#addons-modal` (`index.html:1756-1805`).
2. Read it in `_addonsReadSpec` (13212) and prefill in `openAddonsEditor`
   (13159).
3. Extend the pydantic model + CRUD in `src/routes/addons_mcp.py`
   (`POST`/`PATCH /api/addons/mcp/servers`).
4. Env/secret values: write via the vault; return presence only.
### Add a Skills action (install/export/create)

1. Backend in `addons_skills.py` (`/api/addons/skills/*`) or `skills_host.py`
   for serve URLs.
2. Button in `#tab-addons-skills`; wire in `loadAddonsSkills`/the one-time
   bindings (`app.js:13731-13873`).
3. Refresh the list after mutation; keep built-ins read-only.
### Add a memory view / provider

1. Provider data from `/api/addons/rag/providers` or `/api/addons/graph/providers`
   (see `loadMemoryHub` 14311).
2. Add a hub card via `_memHubCard` and a panel `#memory-panel-*`.
3. For a canvas view, reuse `_vizPalette` and add a stop path to the viz
   lifecycle. Keep activity polling page-scoped.

## Persistence / config / secrets

- MCP servers + env in `config/addons.yaml` (env values in the vault) — served by
  `farm_addons`; the UI never sees plaintext secrets.
- Skills live in `config/settings.yaml` `skills_dir` (default `.skills` in the
  app dir); skills URLs are derived HMAC tokens (`skills_token_secret`).
- Qdrant is a Docker-managed container; collections are Qdrant state, activity
  is proxy-recorded. Obsidian graph is a poll watcher (no inotify).
- Terminal sandbox: Docker Open Terminal, per-user `X-User-Id`/`X-Session-Id`,
  0700 home — workspace separation, not hard isolation.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/addons_mcp.py src/routes/addons_skills.py \
  src/routes/addons_qdrant.py src/routes/addons_graph.py \
  src/routes/addons_terminal.py src/routes/addons_status.py src/routes/skills_host.py
.venv/bin/python -m pytest tests/test_farm_addons.py tests/test_addons_skills.py \
  tests/test_addon_compat.py tests/test_addons_clients.py tests/test_qdrant_addon.py
```

Manual: load the MCP catalog and page/filter it; edit a server in ACE and
validate/save; install + export a skill and copy its derived-token URL; open
Memory → RAG/Qdrant, Visualize (Points + Brain) and confirm polling stops on
leave; run a sandbox terminal command.

## Sync obligations

Addon changes are user-facing: update `docs/api.md`, addon/skills/memory docs,
`src/farmctl.py` (`farmctl addons`/`terminal`) when scriptable, and the sibling
`../llama-rpc-farm-site`. Restart `./restart.sh --ui` after Python edits.
