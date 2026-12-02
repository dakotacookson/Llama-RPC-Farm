---
name: ui-dashboard-fleet
description: Dashboard live status + fleet pages (Machines, Groups) — stat cards, in-place bar updates, machine detail modal, add-machine wizard, group CRUD. Load when changing `/api/stats` rendering, machine online/offline colors, `_upsertMachineCard`, `loadMachines`, `loadGroups`, readiness, or hardware detect.
area: frontend
files:
  - ui/static/app.js (status 1326-2440: statCardHTML 1340, fetchReadiness 1424, openMachineDetail 1673, renderMachineDetail 1704, renderGroupedStats 1998, loadStatus 2065, _paintStats 2075, _upsertMachineCard 2134, _loadStatusInner 2196, startAutoRefresh 2380; machines 2522-3454; groups 3455-3646)
  - ui/templates/index.html (#tab-dashboard 116-206, #tab-machines 207-381, #tab-groups 382-426)
  - ui/static/style.css (overview 1040-1386, machine cards & groups 1386-1671, chips 1556-1671, scan results 1671-1764, machine overview cards 5699-6315, machine detail 5953-6636)
  - src/routes/machines.py
  - src/routes/hardware.py
  - src/routes/scanning.py
  - src/routes/readiness.py
---

# Dashboard & Fleet — live status, machines, groups

## What it is

Covers the cluster overview cards, per-machine status cards, the machine detail
modal, machine add/edit/discovery, and groups. The dashboard is the only always-
polling page; getting its DOM-patching and tab scoping wrong is the usual cause
of "bars jump" or "stats keep hitting a hidden tab".

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Overview totals | `_paintTotals` 2091-2133, `_paintMetricCard` 2084-2090, `barColor`/`valColor` 1327-1332 | `#tab-dashboard` 116-206 (`#ov-*`) | overview 1040-1386 | `routes/scanning.py` `/api/stats`, `/api/stats/stream` |
| Status cards | `statCardHTML` 1340-1421, `renderGroupedStats` 1998-2039, `loadStatus` 2065-2074, `_paintStats` 2075-2083, `_upsertMachineCard` 2134-2178, `cardBarValues` 2179-2191, `_loadStatusInner` 2196-2292 | `#status-grid` 205 | machine overview cards 5699-6315 | `scanning.py` `/api/stats`, `/api/stats/stream`; `hardware.py` `/api/machines/{name}/status` |
| Machine detail | `openMachineDetail` 1673-1699, `renderMachineDetail` 1704-1873, `_mergeMachineDetail` 1638-1672, `_detailCache*` 1579-1592, `runLlamaCppUpdate` 1917 | `#tab-dashboard` (modal injected) | machine detail 5953-6636 | `scanning.py` `/api/machines/{name}/detail` |
| Readiness | `fetchReadiness` 1424-1430, `loadReadiness` 1454-1496, `readinessBadgeHTML` 1434-1441 | `#setup-readiness` 202 | — | `routes/readiness.py` `/api/readiness`, `/api/machines/{name}/readiness` |
| Machines CRUD / wizard | `machineFormLoad` 2569-2633, wizard 2634-2750, `machineFormRead` 2751-2780, `loadMachines` 2781-2969, discovery 3113-3137, detect 3306-3454 | `#tab-machines` 207-381 | chips 1556-1671, scan 1671-1764 | `machines.py` `/api/machines*`, `/api/discover*`, `/api/machines/{name}/detect` |
| Groups | `loadGroups` 3557-3623, `renderGroupMachines` 3624-3663, `grp*` 3456-3556 | `#tab-groups` 382-426 + `#grp-modal` | machine cards & groups 1386-1671 | `machines.py` `/api/groups*`, `/api/groups/{name}/status` |
| Poll loop | `startAutoRefresh` 2380-2426, `stopAutoRefresh` 2419-2426, `_dashboardActive` 2377 | — | — | — |

## Invariants & traps

- **Bars animate only on persistent nodes.** CSS transitions on `.bar` /
  `.metric-fill` (0.8s width+color) require the same DOM node to change width.
  `_upsertMachineCard` (`app.js:2134-2178`) replaces one card but first copies
  each old fill's width/background onto the fresh node, forces a reflow via
  `replaceWith`, then writes the new widths in a double `requestAnimationFrame`.
  A full `#status-grid` innerHTML rebuild (`_paintStats` 2075-2083) is only for
  first paint / grouping changes — do not call it on every poll.
- **`cardBarValues` order is exactly CPU, RAM, VRAM** (`app.js:2179-2191`).
  `statCardHTML`'s GPU table has values-only cells (no mini-bars). Appending
  per-GPU values here shifts widths onto the wrong fills (the comment records
  this bug). Keep the three-fill contract.
- **Online/offline is semantic, not opacity.** Cards carry `online` (green
  border + top line + glowing dot) or `offline` (red border + pulsing top bar +
  red dot); see `style.css:1455-1476` and the `.machine-status-card.offline`
  dot rule at `style.css:1015`. A down machine must read DOWN; motion is
  reserved for offline.
- **Stats polling is dashboard-scoped.** `_loadStatusInner` returns early when
  `document.hidden` or `#tab-dashboard` is not active (`app.js:2196-2199`), and
  the click handler calls `startAutoRefresh` only for the dashboard, else
  `stopAutoRefresh` (`app.js:418-419`). A new poller must respect the same
  guards.
- **Machine detail merges, never replaces.** `_mergeMachineDetail` 1638-1672
  combines cached detail with fresh stats so fields absent from a poll (arch,
  board, driver) are not wiped — the same class of bug as the backend `detected`
  merge (AGENTS.md).
- **`parseChip` splits on the LAST hyphen** (`app.js:5694-5699`) because machine
  names may contain hyphens; this mirrors backend `_parse_chip`. Do not use
  `split("-")[0]`.
- **Readiness is advisory.** `fetchReadiness` caches and `loadReadiness`
  renders the "what this machine still needs" card; it must never block the
  status render.
- **Hardware detect fills the form only, never auto-saves** (`app.js:3306-3454`,
  `/api/machines/{name}/detect`); the wizard's 3 steps and edit-mode entry are
  gated by `wizEditing()` (`app.js:2634`).

## Recipes
### Change a dashboard metric card

1. Edit the metric markup in `#tab-dashboard` (`index.html:116-206`) and its
   bar id (`#ov-*`).
2. Update `_paintTotals` (`app.js:2091-2133`) — it owns used/total/pct/meta and
   bar class+width.
3. Only touch `_paintMetricCard` for the ring/percent state.
4. Verify `GET /api/stats` shape in `routes/scanning.py`; keep totals keys.
### Change per-machine status card

1. Edit `statCardHTML` (`app.js:1340-1421`).
2. Mirror any new fill class in `_upsertMachineCard`'s selector list
   (`app.js:2157-2168`) and in `cardBarValues` order.
3. Keep `data-machine` on `.machine-status-card` — the stream upsert looks it up.
4. Run `node --check ui/static/app.js`.

### Add a machine-detail field

1. Ensure the backend returns it from `/api/machines/{name}/detail`
   (`routes/scanning.py:272`).
2. Render it in `renderMachineDetail` (`app.js:1704-1873`).
3. If it is also in the live stats feed, add it to the `_mergeMachineDetail`
   merge (do not let a missing stat erase the cached value).

### Add/edit a group

1. Group CRUD is `GET/POST/PUT/DELETE /api/groups` (`routes/machines.py:903-952`);
   UI at `loadGroups` 3557 and modal 3456-3556.
2. Member chips come from `renderGroupMachines` / `readGroupMachines`
   (3624-3648); master-vs-peer role is shown by the badge.
3. Status uses `/api/groups/{name}/status` (`machines.py:1035`).

### Add a machine

1. Wizard steps: Scan (`#wiz-step-1`), Select (`#wiz-step-2`), Configure
   (`#wiz-step-3`) in `index.html:214-365`; logic `app.js:2634-2750`.
2. Save path: `/api/machines` POST / `/api/machines/{name}` PUT
   (`routes/machines.py:309,362`). Agent token is write-only — never display.

## Persistence / config / secrets

- Machines live in `config/machines.yaml`; groups in `config/groups.yaml` — both
  runtime YAML CRUD (in-memory wins until restart). Machine identity keys on
  `name`, not `id` (they can diverge). Agent tokens live only in the Fernet
  vault; responses carry `agent_token_set` flags, never plaintext.
- `/api/stats` is live (master local + peer agents); `/api/stats/stream` is
  NDJSON. `/api/stats/history` (perf tab) is a separate skill.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/machines.py src/routes/hardware.py \
  src/routes/scanning.py src/routes/readiness.py
.venv/bin/python -m pytest tests/test_machine_rename.py tests/test_machine_secrets.py \
  tests/test_web_server.py
```

Manual: Dashboard bars glide on each poll (no jump-cut); stop a peer and confirm
its card turns red/pulsing; open a machine detail modal; add + detect a machine;
create/edit/delete a group.
## Sync obligations

User-facing fleet changes need `docs/*` (setup, architecture, api), `farmctl` if
scriptable, and the sibling `../llama-rpc-farm-site`. Restart with
`./restart.sh --ui` after Python edits. See `AGENTS.md` "CLI, docs, and
public-site sync".
