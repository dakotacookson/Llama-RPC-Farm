---
name: realtime-streams
description: Live llama-swap log/flow WebSockets, sched-event parsing, log replay priming, swap HTTP helpers, and activity/capture reads. Load when editing src/routes/flow.py, swap_client.py, swap_captures.py, docs/visualizer.md/api.md, or debugging visualizer/log/WebSocket replay, attribution, or proxy reads.
area: backend/realtime
files:
  - src/routes/flow.py
  - src/swap_client.py
  - src/swap_captures.py
  - docs/visualizer.md
  - docs/api.md
  - tests/test_swap_metrics.py
---

# Realtime streams — visualizer, logs, swap helpers

llama-swap exposes `/logs/stream/{proxy,upstream}` HTTP log streams. The farm
tails those server-side and re-publishes them as WebSockets for the Flow
visualizer and Live Logs tabs. `routes/flow.py` owns parsing/normalisation;
`swap_client.py` is the low-level synchronous llama-swap HTTP helper shared by
routes/startup; `swap_captures.py` retains failed-request captures that
llama-swap drops after seconds. The visualizer's *attribution* (which model a
sched line belongs to) lives in `ui/static/app.js` and is policy, not parsing.

## Ownership map

| File | Owns |
|---|---|
| `src/routes/flow.py` | `/ws/flow`, `/ws/flow/upstream`, `/ws/flow/sched`, `/ws/logs/stream`, `/ws/swap/faults`; proxy/sched/fault parsers; peer rpc-log tailing. |
| `src/swap_client.py` | `_swap_api_url`, `_swap_api_get`, `_swap_host_unload`, proxy-unload. |
| `src/swap_captures.py` | Failed-request capture store, redaction, body limit, background poller. |
| `docs/visualizer.md` | Data sources, priming rationale, attribution policy, logs tab. |
| `docs/api.md` | Activity/metrics endpoint reference. |
| `tests/test_swap_metrics.py` | Activity row shaping, scoped-key filtering, speed math. |

Single sources of truth: **`routes/flow.py` regexes** (`_VIS_LOG_RE`,
`_UPSTREAM_CHUNK_RE`, `_SCHED_NODE_RE`, `_SCHED_SRC_RE`) for line parsing;
**`swap_client`** for llama-swap HTTP; **`app.js`** for sched attribution;
**`/api/rpc-map`** (`src/routes/models.py:172`) for RPC token numbering.

## Invariants & traps

- **llama-swap replays buffered history on every connect.** Every consumer must
  prime silently (~1.5 s) before forwarding. Implemented server-side in each
  WS: sched (`src/routes/flow.py:451-466`), upstream (`:404-418`), logs
  (`:581-607`), faults (`priming_until`, `:205,264`). Do not remove priming —
  otherwise opening the page flares hours-old activity.
- **Peer rpc-log tailing needs a silent seed.** The first poll returns the
  current tail; `tail_peer` seeds the dedup set and only emits new lines, with a
  bounded `seen` set that drops oldest lines (`src/routes/flow.py:484-510`).
  `seen.clear()` replayed the whole tail every second — never reintroduce it.
- **Sched lines carry NO model id.** Attribution is a UI policy:
  freshest-streaming model wins, else the single loaded model, else
  most-recently-loaded (`docs/visualizer.md:52-70`). Backend parsing must stay
  model-agnostic; do not invent attribution in `flow.py`.
- **RPC tokens resolve only through `/api/rpc-map`.** Unknown `RPC<N>` tokens
  light nothing — no modulo guessing (`AGENTS.md`; docs visualizer backend token
  handling). `/api/rpc-map` mirrors `rpc_manager.compute_rpc_map` and returns
  `{}` for local-mode deployments (`src/routes/models.py:172-219`).
- **Backend/cause fields keep trailing spaces.** The `%5.5s`/`%8.8s` sched
  formatting means the regexes tolerate spaces; do not "clean up" the
  tolerances (`docs/visualizer.md:40-46`).
- **Swap HTTP helper chooses loopback for the local host.** `_swap_api_url`
  uses `127.0.0.1` when the swap host is local, else `host_ip`
  (`src/swap_client.py:11-15`). One proxy body for unload so evict and
  launch-stop cannot drift (`:24-48`).
- **Captures are failed-only and redacted.** `swap_captures.poll_once` keeps
  status ≥ 400, up to 100, while swap runs (`src/swap_captures.py:85-100`);
  `SECRET_HEADERS` redacts before store/return (`:23-33`); bodies truncate to
  8000 chars (`:21,51`). Never return unredacted headers.
- **Activity is identity-scoped at the route.** Scoped keys see only granted
  models and `src=None`; unknown callers see nothing
  (`tests/test_swap_metrics.py:59-77`). Keep filtering in `_activity_row` /
  `/api/swap/activity`, not in the browser.
- **Keep page-scoped streams page-scoped.** Pause stats, Logs WS, Flow
  WS/pollers, memory activity, downloads polling, and perf/usage timers when the
  tab is inactive or the page is hidden (`AGENTS.md`). A new always-on WS is a
  regression.
- **WebSocket auth is default-deny.** `IpGateMiddleware` returns
  `websocket.close(1008)` without a credential; `/ws/*` is not public.

## Recipes

### Add a stream event type

1. Add the regex/parser next to the existing ones in `src/routes/flow.py` and
   keep the event dict minimal (`{type, ...}`).
2. Add a WS handler following the priming pattern; consume history silently,
   then forward only post-prime events.
3. Update `docs/visualizer.md` and `docs/api.md`; add a parser unit test.
4. If it needs a new field from llama-swap, confirm the upstream line shape
   before writing the regex; do not trust docs examples over a captured line.

### Add a llama-swap HTTP read

1. Put the URL/body helper in `src/swap_client.py` (loopback vs `host_ip`), and
   call it from the route with `run_in_threadpool`.
2. Handle swap-down as a normal result (`running: False`), not a 500.
3. Add a route test that stubs `swap_manager.status` and `_swap_api_get`
   (pattern in `tests/test_swap_metrics.py`).

### Change capture retention

1. Edit `KEEP` / `BODY_LIMIT` / `SECRET_HEADERS` in `src/swap_captures.py` and
   keep redaction before storage.
2. Adjust `tests/test_swap_captures.py`; document impact in `docs/visualizer.md`.

### Debug a "flares on load" report

1. Check the consumer primes (server-side and client-side).
2. Check peer tail seeding (`tail_peer` `seeded` flag) and that `seen` is bounded,
   not cleared.
3. Check the client ignores the first ~1.5 s after open.

## Persistence / config / secrets

Flow/log streams are stateless re-publishers. `swap_captures` keeps only an
in-memory OrderedDict (max 100). Usage/activity history lives in
`usage_collector` (encrypted), not here. Captured request headers are redacted;
never persist or log Authorization/X-Api-Key/Cookie. No config keys are owned by
this area beyond `swap_manager.status()`.

## Verify

```bash
.venv/bin/python -m py_compile src/routes/flow.py src/swap_client.py src/swap_captures.py
.venv/bin/python -m pytest tests/test_swap_metrics.py tests/test_swap_captures.py tests/test_swap_helpers.py
```

Manual: open Visualizer and Logs on a fresh page — no historical flare; connect
a second client and confirm new requests/tokens appear; confirm a scoped key sees
no client address in Activity.

## Sync obligations

Update `docs/visualizer.md`, `docs/api.md` (and `docs/access.md` for activity
scoping), `farmctl` if scriptable, and the sibling public site per `AGENTS.md`.
