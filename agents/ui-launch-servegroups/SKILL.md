---
name: ui-launch-servegroups
description: Launch tab, Serve Groups, Activity (swap metrics), Performance charts, and the User usage graphs — model warmup/evict/pin, serve-group co-serving wizard, step reports, pollers. Load when editing `loadSwap`, `loadLaunch`, `loadServeGroups`, `loadActiveModels`, `sm*`, `perf*`, `loadUsage*`, or routes `swap.py`/`launch.py`/`auth.py` usage.
area: frontend
files:
  - ui/static/app.js (usage 542-776 + 11861-12237; activity sm* 12244-12377; performance perf* 12379-12572; active models 5403-5434; swap/launch 6684-7027; serve groups 3647-4059)
  - ui/templates/index.html (#tab-launch 991-1023, #tab-servegroups 1024-1108, #tab-swapmetrics 456-472, #tab-perf 473-505)
  - ui/static/style.css (launch grid 1842-1961, serve-group wizard 2823-2854, serve-group cards 2854-2945, usage gauges 3028-3085, activity & performance 3106-3165)
  - src/routes/swap.py
  - src/routes/launch.py
  - src/routes/scanning.py
  - src/routes/auth.py
---

# Launch, Serve Groups, Activity & Performance

## What it is

The serving surface: starting llama-swap, warming/evicting/pinning individual
models, co-serving groups, and the read-only metrics pages. Everything here is
downstream of the running swap daemon, so most failures are "daemon not
running" or "replica prewarm" rather than pure UI bugs.

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Launch All / swap card | `loadSwap` 6715-6785, `swapPayload` 6684-6692, `fmtSwapSteps` 6693-6708, `syncStartAll` 6709-6714 | `#tab-launch` 991-1023 (`#swap-card`) | launch grid 1842-1961 | `swap.py` `/api/swap/{settings,status,preview,launch,stop,push,reload-status}`; `launch.py` |
| Per-model cards | `loadLaunch` 6786-7027, per-card Load/Evict/Disable handlers 6932-7027 | `#launch-grid` 1019, `#disabled-models-strip` 1020 | launch grid 1842-1961 | `swap.py` `/api/swap/load/{id}`, `/api/swap/evict/{id}`, `/api/models/{id}/swap-disable` |
| Active models | `loadActiveModels` 5403-5421, `#evict-all` 5422-5434 | `#active-models` 1013 | — | `swap.py` `/api/swap/loaded`, `/api/swap/evict-all` |
| Serve Groups | `listDeployments` 3649-3663, `renderServeGroupMembers` 3664-3710, `readServeGroupMembers` 3711-3717, estimates 3718-3788, `describeServeGroup` 3765-3788, `updateServeGroupExplainer` 3789-3852, presets 3853-3877, modal 3878-3948, `loadServeGroups` 3949-4025, `pushSwapRoutes` 4026-4063 | `#tab-servegroups` 1024-1108 + `#sg-modal` | serve-group wizard/cards 2823-2945 | `machines.py` `/api/swap-groups*`; `swap.py` `/api/swap/push` |
| Activity (swap metrics) | `smRenderActivity` 12283-12314, `smRenderRows` 12333-12360, `smRefresh` 12361-12374, `smStart`/`smStop` 12375-12376, charts `smLine` 12259-12282 | `#tab-swapmetrics` 456-472 | activity & performance 3106-3165 | `swap.py` `/api/swap/activity`, `/api/swap/capture/{id}` |
| Performance | `perfChart` 12392-12434, `perfRender` 12477-12527, `perfRefresh` 12528-12549, `perfStart`/`perfStop` 12554-12555 | `#tab-perf` 473-505 | performance 3137-3165 | `scanning.py` `/api/stats/history`, `/api/stats/history/interval` |
| User usage | `loadUsageByModel` 542-612, `loadUserQuota` 631-664, `_gaugePatch` 687-730, `loadUsageTotals` 12066-12148, `loadUsageSeries` 12149-12226, `loadDecodeSpeed` 12227-12243 | `#tab-user` 1167-1278 | usage gauges 3028-3085 | `auth.py` `/api/usage*` |

## Invariants & traps

- **Launch is a step report, not a boolean.** `POST /api/swap/launch` returns
  `{failed, port, host, models, port_rolled, steps}`; `fmtSwapSteps`
  (`app.js:6693-6708`) renders it into `#swap-output`. Keep the step shape and
  the rolled-port note. The launch handler also persists settings afterward
  (`app.js:6747-6758`).
- **Start stays disabled while the daemon is up.** `loadSwap` sets
  `#swap-launch.disabled = !!st.running` with text "Running on :port"
  (`app.js:6733-6739`) because every launch spawns a new (possibly port-rolled)
  daemon. Stop re-enables it.
- **Load goes through the real client path.** The Load handler pushes config,
  waits ~2.3s for the watch-config poll, then POSTs a minimal warmup to the
  `:8090` gateway (`/v1/chat/completions`, `/v1/embeddings`, or
  `/v1/systemone`) and polls `/api/swap/loaded` (`app.js:6930-6982`). Do not add
  a "server-side warmup imitation".
- **LB prewarm is sequential and backend-owned.** `POST /api/swap/load/{id}`
  detects `load_balance.replica_keys(...)` and warms each replica one at a time,
  returning `replicas[]` (`src/routes/swap.py:382-399`). Never fan out replica
  warmups in parallel from the UI.
- **Active models are page-scoped.** The launch nav click calls
  `loadActiveModels` (via `setTimeout` 300ms, `app.js:5440-5441`) and
  `loadLaunch`. There is no background active-model timer — do not add one that
  runs on other tabs.
- **Activity/Perf timers start and stop with the tab.** `smStart` (5s) and
  `perfStart` (user-selected interval) are called only from the tab handler,
  `else smStop`/`perfStop` (`app.js:439-443`). `smRefresh`/`perfRefresh` have
  `busy` guards.
- **Serve-group estimates are cached and best-effort.** `sgEstimateGb`
  (`app.js:3732-3742`) caches `/api/models/{id}/tune/estimate` for 5 min and
  swallows errors; `sgCachedStats` caches `/api/stats` 30s. The explainer must
  stay advisory — it never blocks saving.
- **One deployment = one serve group.** `renderServeGroupMembers` marks
  deployments already claimed by another group (`app.js:3685-3692`) because
  llama-swap allows one group per model. Don't let the UI hide that constraint.
- **Pin / swap-disable / evict are distinct.** Pin (`pinned`) is keep-warm;
  swap-disable hides a model from the generated config until re-enabled
  (`/api/models/{id}/swap-disable`); evict unloads one/all
  (`/api/swap/evict/{id}`, `/api/swap/evict-all`). `armed()` guards destructive
  buttons. Don't conflate them.
- **Charts are hand-built SVG.** `smLine` and `perfChart` compute their own
  viewBoxes/ticks; changing series shape without updating the hover logic
  (`perfShowAt` 12435-12456) breaks tooltips.

## Recipes
### Add a Launch All setting

1. Add the input to `#swap-card` (`index.html:991-1023`).
2. Include it in `swapPayload` (`app.js:6684-6692`) and populate it in
   `loadSwap` from `/api/swap/settings`.
3. Accept it in `swap.py` `/api/swap/settings` + `/api/swap/launch`.
4. Verify `tests/test_swap_manager.py`, `tests/test_swap_apply.py`.
### Add a per-model action

1. Backend route in `src/routes/swap.py` or `src/routes/models.py`.
2. Add the button in the `loadLaunch` card template (`app.js:6890-6900`).
3. Bind it after `grid.querySelectorAll(".launch-card")` wiring
   (`app.js:6932-7027`), updating `refreshLaunchCard` state if needed.
4. If destructive, wrap with `armed(btn, label)`.

### Add/edit a serve group

1. Wizard steps Behavior → Members → Review in `#sg-modal`
   (`index.html:1034-1108`); logic `app.js:3878-3948`.
2. Save posts `{name, description, members, swap, exclusive, persistent}` to
   `/api/swap-groups` (POST/PUT) then calls `pushSwapRoutes`
   (`app.js:4010-4045`). Preserve the push-before-restart contract.
3. Member chips come from `listDeployments` (base + variants) — not raw models.
4. Verify `tests/test_swap_manager.py` (groups) and `test_swap_helpers.py`.

### Add an Activity/Performance metric

1. Backend: extend `/api/swap/activity` or `/api/stats/history`.
2. Render via `smLine`/`perfChart`; add the tile/column and its hover note.
3. Keep `smStart`/`perfStart` lifecycle in the tab handler.

## Persistence / config / secrets

- Swap daemon settings: `config/swap.yaml` via `/api/swap/settings`; the
  generated `~/.config/llama-swap/config.yaml` on the host is overwritten on
  every push — never hand-edit it.
- Serve groups: `config/groups.yaml` (runtime CRUD).
- Model pin/swap-disable/load-balance live in each `config/models/*.yaml`.
- Usage data is derived from `usage_collector` rows, scoped per access key
  (`auth.py`); never expose other keys' usage. No secrets in this UI.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/swap.py src/routes/launch.py \
  src/routes/scanning.py src/routes/auth.py
.venv/bin/python -m pytest tests/test_swap_manager.py tests/test_swap_helpers.py \
  tests/test_swap_metrics.py tests/test_swap_captures.py tests/test_swap_apply.py
```

Manual: Launch All and watch the step output; Load/Evict a model; confirm a
load-balanced model's replicas warm one at a time; create a serve group and see
the route push; open Activity and Performance and confirm timers stop when
leaving; check User usage sub-tabs.
## Sync obligations

Serving changes are user-facing: update `docs/api.md`, `docs/cli.md`,
`docs/swap*`/architecture docs, `src/farmctl.py` when scriptable, and the
sibling `../llama-rpc-farm-site`. Restart `./restart.sh --ui` after Python edits.
