---
name: ui-visualizer-logs
description: Flow Visualizer (GGML sched + upstream attribution, backdrops, SVG diagram) and Live Logs (WS tail, filters, buffer). Load when editing `initFlowVisualizer`, `buildFlowModelMaps`, `handleSchedEvent`, `handleUpstreamEvent`, `initLogsTab`, `/ws/flow*` or `/ws/logs/stream`, or when machines light on the wrong model.
area: frontend
files:
  - ui/static/app.js (model maps 9718-9839, stopFlowVisualizer 9820-9843, initFlowVisualizer 9844-10000, connectUpstreamWs 10001-10032, handleUpstreamEvent 10033-10102, handleSchedEvent 10103-10196, requestFlowRender 10197-10217, waves/backdrops 10218-11241, flowMorphSvg 11242-11322, renderFlowDiagram 11323-11611, logs 11697-11864)
  - ui/templates/index.html (#tab-visualizer 427-455, #tab-logs 506-529)
  - ui/static/style.css (flow visualizer 2537-2771, live logs 2771-2823, global backdrop translucency 2945-2963)
  - src/routes/flow.py
  - src/app.py (flow WS regexes / registration)
  - docs/visualizer.md
---

# Flow Visualizer & Live Logs

## What it is

Both tabs consume llama-swap's buffered log streams: the visualizer parses
structured sched/upstream events into an SVG diagram, the Logs tab shows raw
lines. Attribution and replay-priming are the entire difficulty; the drawing is
just the payoff.

## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Model/file maps | `buildFlowModelMaps` 9718-9752, `flowFileToId`/`flowModelMachines`/`flowModelIdServers`/`flowModelExposes` module state | — | — | `models.py` `/api/models` |
| Freshest-stream attribution | `flowFreshestModelId` 9753-9762, `flowTrackLoadedModels` 9800-9810, `flowNewestLoadedId` 9811-9819, `flowMarkActivity` 9779-9799 | — | — | `swap.py` `/api/swap/loaded` |
| Visualizer init/WS | `initFlowVisualizer` 9844-10000, `stopFlowVisualizer` 9820-9843, `connectUpstreamWs` 10001-10032 | `#tab-visualizer` 427-455 | flow visualizer 2537-2771 | `flow.py` `/ws/flow/sched`, `/ws/flow/upstream`; `models.py` `/api/rpc-map` |
| Event handlers | `handleUpstreamEvent` 10033-10102, `handleSchedEvent` 10103-10196 | — | — | — |
| Rendering | `requestFlowRender` 10197-10217, `renderFlowDiagram` 11323-11611, `flowMorphSvg` 11242-11322 | `#flow-canvas` 432 | flow nodes/edges 2537-2771 | — |
| Backdrops | `startFlowWaves`/`startWaveRenderer` 10258-10432, `currentRibbonMode`/`paintRibbonMode` 10433-10448, `stopBackground` 10449-10457, particle backdrops 10458-11219, `applyRibbons` 11220-11241 | `#flow-waves` 431, `#bg-waves` 18 | global ribbon backdrop 527-542 | — |
| Live Logs | `logsStatus` 11697-11701, `logsLineMatches` 11702-11711, `logsRenderAppend` 11712-11727, `logsRefilter` 11728-11744, `handleLogLine` 11753-11770, `logsDisconnect` 11771-11779, `logsConnect` 11780-11803, `initLogsTab` 11804-11864 | `#tab-logs` 506-529 | live logs 2771-2823 | `flow.py` `/ws/logs/stream` |

## Invariants & traps

- **Sched lines are anonymous; attribution is a policy.** `handleSchedEvent`
  (`app.js:10103-10196`): (1) a still-streaming model owns the sched; (2) one
  loaded model owns it when nothing streams (load-time events must light); (3)
  multiple loaded → most-recently-loaded. `FLOW_SERVING_WINDOW` defines "still
  streaming". Do not invent a per-event model id — none exists.
- **RPC tokens resolve ONLY through `/api/rpc-map`.** `flowRpcMaps` is fetched
  on init (`app.js:9863`); `RPC<N>` → `{machine, resource}` exact lookup, and an
  unknown token lights **nothing** (no modulo guessing, no fallback)
  (`app.js:10151-10166`). `/api/rpc-map` is the single numbering source
  (`compute_rpc_map`); never add a second scheme.
- **Variants must not overwrite base-model keys.** `buildFlowModelMaps` guards
  with `vfIsBase` (`app.js:9732-9742`) because variants share the base GGUF
  filename; writing variant metadata to the base `fname` key once lit the wrong
  machine. Variant keys are `id--label`; the file→servers map keeps the base.
- **Logs must be primed.** llama-swap replays buffered history on every connect.
  Both `logsConnect` (`app.js:11790`, ignore first 1500ms) and
  `connectUpstreamWs` (`app.js:10005-10009`, ignore first 1000ms) drop early
  events; the backend also primes (`src/routes/flow.py`). Any new consumer must
  do the same or the page flares with hours-old activity (`docs/visualizer.md`).
- **Persistent DOM + page-scoped WS.** The visualizer WS/timers are started only
  on tab enter and torn down by `stopFlowVisualizer` (`app.js:9820-9843`);
  `handleLogLine` drops events when the Logs tab is hidden and `logsDisconnect`
  closes the WS on leaving (`app.js:11753-11779`; tab handler `app.js:431-435`).
  Do not leave a flow sched WS alive on other tabs — it is the heaviest stream.
- **RAF-coalesce renders.** `requestFlowRender` (`app.js:10197-10217`) batches
  thousands of sched events into at most one draw per frame and skips identical
  SVG. Never call `renderFlowDiagram` directly from an event handler.
- **HOST-ONLY models get a synthetic light.** A single-server master barely
  emits upstream chunks, so a 400ms timer keeps its cells lit 2.5s after each
  token (`app.js:10077-10100`). Preserve its self-cancel when the tab hides.
- **Logs buffer caps.** 2000 lines in `logsBuffer`, 600 rows in the DOM
  (`LOGS_BUFFER_MAX`/`LOGS_DOM_MAX`); append prunes from the top, filter rebuilds
  from the tail. Hitting `/regex/` syntax opts into regex mode
  (`app.js:11830-11840`).

## Recipes

### Add a visualizer event field

1. Backend: parse it in `src/routes/flow.py` and emit it on the relevant WS.
2. Consume it in `handleUpstreamEvent`/`handleSchedEvent` (`app.js:10033`/`10103`).
3. Mark activity via `flowMarkActivity` and finish with `requestFlowRender()`.
4. Never block the handler — sched floods are rate-capped at 250ms.

### Change attribution behavior

1. Edit `flowFreshestModelId` / the policy block in `handleSchedEvent`,
   keeping the three documented cases.
2. Verify `/api/rpc-map` shape in `src/routes/models.py:172`; unknown tokens
   must remain no-ops.
3. Cross-check `buildFlowModelMaps` variant guard.

### Add a backend/backdrop

1. Add the mode to the ribbon registry and `applyRibbons`/`paintRibbonMode`
   (`app.js:10433-10448`, 11220). Theme skill owns theme palettes, not this.
2. Start/stop its RAF in the visualizer lifecycle (`stopFlowVisualizer`).
3. Add its canvas styles under `style.css:~527` or `2945`.

### Add a Logs control

1. Add the button to `#tab-logs` (`index.html:506-529`).
2. Wire it in the `initLogsTab` one-time block (`app.js:11804-11860`), or the
   per-connect path if it must resume.
3. Keep the buffer/DOM caps and auto-scroll semantics.

## Persistence / config / secrets

- Node positions persist in `config/flow_layout.json` via
  `/api/flow/layout` (`routes/ui_state.py:157-169`); accordion open state in
  `config/accordion_state.json` (`/api/accordion`). Both are git-ignored local
  state.
- The visualizer reads live `/api/models`, `/api/machines`, `/api/swap/loaded`,
  `/api/rpc-map` — no separate store. WS auth is the normal session/key gate
  (close 1008 → no retry loop).
- No secrets here; log lines may contain request paths/clients — keep the
  proxy/upstream source filters working.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/flow.py
.venv/bin/python -m pytest tests/test_web_server.py tests/test_b16_rpc_endpoint_gates.py
```

Manual: open the visualizer with a model streaming — the serving machine lights;
reload and confirm no old activity flares; unknown RPC tokens light nothing;
open Logs, pause/filter (literal + `/regex/`), clear/copy; leave both tabs and
confirm their WS stop.

## Sync obligations

User-facing visualizer/log changes need `docs/visualizer.md`, `docs/api.md`,
and the sibling `../llama-rpc-farm-site`. Restart `./restart.sh --ui` after
Python edits (no hot reload). See `AGENTS.md` "CLI, docs, and public-site sync".
