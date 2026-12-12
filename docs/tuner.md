# Model auto-tune (src/tuner.py)

For the exact stage-by-stage implementation see
[tuner-internals.md](tuner-internals.md).

## The flow

```
download → configure (hardware REQUIRED: servers + device_order chips)
  → safe defaults → Tune → winner saved into the model config
```

ctx-size is NEVER changed by the tuner — it is the user's decision.

## Phase 1 — math estimate (zero loads)

`estimate()` / `safe_defaults()` compute, purely from GGUF metadata +
hardware facts:

- weight bytes + mmproj + KV cache per token (per quant) + SSM state +
  MTP draft overhead vs usable VRAM (90% headroom kept: fragmentation +
  server overhead)
- max safe ctx, integer split weights per device, safe ubatch
- per-GPU bandwidth table predicts decode tok/s and identifies the
  pipeline straggler (decode is bandwidth-bound)

Mirrors Ollama fit-vram logic. Exposed at
`GET /api/safe-defaults` and the Tune estimate endpoints.

## Phase 2 — staged live search

`start_tune()` runs a background thread (one job per model id):

1. baseline trial at locked ctx (bench server on a dedicated port
   18399, health-checked up to 15 min)
2. MTP (draft) variants
3. KV ladder walk: current → q8 → f16 → q4 (ctx fixed)
4. forced split variants
5. ubatch/batch/margin neighbors
6. flash-attn / SWA fallbacks

Early exits as soon as target tok/s reached (`TARGET_TPS_RPC = 20` over
~1 GbE multi-box; `TARGET_TPS_LOCAL = 25` single box). Every trial's
placement is parsed from the bench log and the winner (highest tok/s
with SAFE headroom) is written back into the model config.

Slow-GPU derates (`SLOW_GPU_DERATE`: GTX 10-series 0.6, RTX 20/30 lower
tiers) weight split distribution by memory bandwidth, not just VRAM.

## Safety properties

- Trials run through the peer agent; no shell transport is used.
- `cancel_tune` kills the bench server (Windows: deliberately skipped —
  the bench process is killed by timeout instead; documented in code).
- Trials refuse to run from a Windows master (POSIX scripts required).
- VRAM headroom + measured temps (`_history_log` records max temp) feed
  the SAFE/UNSAFE verdict; unsafe winners are not saved.
- `tune/drift` compares historical best vs current hardware state
  (detects GPU swaps, thermal regressions).

## Bandwidth probe

`probe_link_mbps()` measures throughput between master and each peer
through the peer agent's `/speedtest` endpoint (7-day cached in
`config/net_speed_cache.json`). Used by estimates to model RPC hop
costs. A failed probe degrades gracefully to 0; there is no shell path.

## Cascade models

A model whose `llama_bin` is the Cascade server (`llama-cascade-server`, `.exe` on Windows) is tuned by Cascade's
own probe and planner instead of the staged search (`src/cascade_tune.py`); any other binary takes the flow above,
unchanged.

From the model form, Tune works on the form as it is on the page: nothing is saved or pushed first. When it
finishes, the result (machines, chips, split weights, split mode, flags and the plan) is put into the form, and the
user reviews it and presses Save. Save keeps the plan only while the binary, machines, chips, split and context still
match what it was made for; otherwise it drops the plan and the flags it added. A tune started without a form (a
script, the API, the models table) tunes the saved model and saves the result as in steps 3-4. Stock tuning is
unchanged: it saves the form first and saves its winner.

1. **Probe every selected machine at once**, each with only the cards ticked for it: the swap host locally with the
   command it serves the model with, every peer through its agent (a probe script started with `/custom/start` on
   the stage port, `as_user`, the report read back with `/files/read`). Each report is cached per machine under a
   key of its command, model file, binary and cards; a re-tune re-probes only what changed (`force_probe` re-probes
   all). The Cascade binary on a peer: the model's binary override for that box, the machine's `cascade_bin`, the
   model's own `llama_bin` path (Linux), `~/cascade-engine/build/bin`, then the machine's llama bin folder.
2. **Plan one layout over all the reports** (`cascade-plan.py --json --scripts`, found next to the binary, in the
   source tree it was built in, or at `CASCADE_PLAN`): which machine runs which layers on which card, which experts
   stay in RAM (only on machines whose RAM chip is ticked), the draft settings. The swap host is the main machine.
   Machines the plan does not need are dropped from the model.
3. **Save it into the model**: the main machine's flags (the plan's `--cascade-*` flags; the override-tensor rules a
   previous plan added are replaced), the chips in plan order with their layer counts (`device_order`,
   `tensor_split`, shown in the form), and `cascade_plan` with each peer's stage script. ctx-size is never changed.
   The flags it adds, as the model form shows them: `--cascade-split` (where each stage starts, in layers),
   `--cascade-remote` (which machine runs each middle stage, by stage number; the swap host runs the first and the
   last), `--cascade-gpu-layers` (the swap host's own layers per card), `--cascade-skip-tensors` and an `=CPU`
   override rule for the same layers (the layers the stages run: the swap host neither reads nor reserves memory for
   them). A real plan, flag by flag:
   [Cascade README, reading the plan's flags](https://github.com/dakotacookson/cascade-engine#2b-let-the-tuner-pick-the-layout).
   Edit them only by tuning again: the plan, the chips' order (which is the layer order) and these flags belong
   together, and Save drops the plan when the machines, chips, split or context change.
4. **Push the swap scripts.** A Cascade model's start script (`src/cascade_launch.py`) writes each peer's stage
   script to it, starts it through the agent, waits until every stage listens, then runs the main server here;
   when the main server exits or llama-swap stops the model, every stage is stopped by port (also in cmdStop).
   Peers run Cascade stages, never ggml-rpc-server.

**Stopping.** Cancel, per-model evict, Evict all, Stop all and the restart script stop what a model runs on other
machines through one cleanup (`swap_manager.stop_model_runtime`): Cascade stages and tune probes, each matched by its own
command line (`--cascade-stage-listen 0.0.0.0:PORT`, `--cascade-probe-out report.json.tmp`) with its whole process tree,
a stock model's per-model rpc-servers, a custom runtime's server. It runs after llama-swap's unload, so leftovers of a
crash or a hard kill go too. A Cascade model's swap script also has a `--stop` mode, which its cmdStop runs.

**A tune ends with the farm.** Every probe and trial server a tune starts (here or on a peer) is recorded in
`tune-procs.json` while it runs; a restart (UI-only or full) stops them all, and so does the app when it starts, for
anything left by a crash. A page reloaded mid-tune reopens its progress, and a form tune still fills the form.

**Failures.** One machine's probe failing fails the tune: the other machines stop probing at once, and the tune log
shows the failed probe's last output lines with the line that explains it. Peer probes write `probe.out` next to
their script; on Windows the engine writes it itself (`--log-file`), because a process an agent starts has no
console (the engine drops a console window made only for it, so no stray Ctrl+C can stop it). Windows stage
servers log to `stage-<port>.log` next to their script.

**Binary override per box** (model form, advanced): `llama_bins: {machine: path}` sets the server binary this
model runs on that box, for any engine: the llama-server a single-box model starts on a peer, and a Cascade stage. A
Windows box needs its own path when the model's binary is a Linux path. Empty boxes use the model's binary (Linux) or
the box's default.

Recommend placement stays the size-based estimate for every model; measuring and planning happen only in Tune.

## Where results land

Winning flags (ubatch, batch, cache types, flash, split) are merged into
the model's `flags` in `config/models/<id>.yaml`; the ctx-size the user
set is preserved. `_note_temp_c` / history go to the tune cache dir, not
the model config.