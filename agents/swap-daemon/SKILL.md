---
name: swap-daemon
description: The llama-swap daemon side — launch_plan/generate, push_scripts + sidecar, service start/stop per OS, deployment_launch_mode, and the background apply/reload cascade. Load before editing swap_manager, swap_apply, swap_client, routes/swap or routes/launch, or the swap configs.
area: cluster/swap
files:
  - src/swap_manager.py
  - src/swap_apply.py
  - src/swap_client.py
  - src/steps.py
  - src/routes/swap.py
  - src/routes/launch.py
  - config/swap.yaml
  - config/swap_groups.yaml
  - docs/model-loading.md
  - docs/topologies.md
  - tests/test_swap_manager.py
  - tests/test_swap_apply.py
  - tests/test_launch_strict_gate.py
---

# Swap daemon — llama-swap lifecycle

`swap_manager` turns model configs into one llama-swap `config.yaml` plus
per-model wrapper scripts, pushes them to the host, and starts/validates the
daemon. llama-swap then loads models on demand behind :8080.

## Ownership map

| File | Owns |
|---|---|
| `src/swap_manager.py` | `load_settings`/`save_settings` (swap.yaml), `get_host`, `launch_plan` (= `generate`), `push_scripts`, `launch`, `stop`, `reload_daemon(_async)`, `sync_service_unit`, per-OS service start, `_resolve_launch_mode`/`deployment_launch_mode`, sidecar secret generation, serve-group emission. |
| `src/swap_apply.py` | `apply_swap_config` — background push + async reload after config mutations. |
| `src/swap_client.py` | Low-level swap HTTP: `_swap_api_url`, `_swap_api_get`, `_swap_host_unload`, `_proxy_swap_unload`. |
| `src/steps.py` | `run_steps` report scaffold. |
| `src/routes/swap.py` | `/api/swap/*` settings/preview/push/launch/stop/status/loaded/activity/load/evict, pin/swap-disable. |
| `src/routes/launch.py` | Single-model launch/stop/active, engine-dispatched. |
| `config/swap.yaml` | Saved daemon settings (binary, port, config path, host). |
| `config/swap_groups.yaml` | Co-serve/swap groups (YAML CRUD). |

**Single sources of truth:** the plan = `launch_plan`/`generate` (a push never
re-derives paths); host = the machine running llama-swap (`get_host`); launch
mode verdict = `deployment_launch_mode`.

## Invariants & traps

- **Generated host config is overwritten every push.** `~/.config/llama-swap/`
  (or the configured per-engine path) is regenerated — never hand-edit the
  pushed copy (`src/swap_manager.py:1920-1980`; `docs/architecture.md`).
- **Validate-before-overwrite + backups.** `push_scripts` parses the generated
  YAML first and backs up existing files (`.bak-<stamp>`); a bad plan aborts with
  `{"error"}` and writes nothing (`src/swap_manager.py:1920-1970`).
- **Per-engine paths.** Config file is engine-qualified
  (`engine_swap_config_path`) and scripts live under `swap/<engine>/`
  (`:76`, `:1877`); a per-machine `swap_config_path` override wins over the
  global.
- **Secrets only via sidecar.** `SIDECAR_NAME = "swap-secrets.env"` is pushed
  0600 next to scripts and sourced by generated commands; tokens are written
  from the vault at push time — never baked into YAML/scripts
  (`src/swap_manager.py:26-33,1920+`).
- **Per-OS service paths.** Linux = systemd user unit
  `~/.config/systemd/user/llama-swap.service` with `Restart=on-failure`
  (`:1806-1868`); macOS has no systemctl/setsid → `nohup` fallback; Windows uses
  PowerShell/`Win32_Process`. Remote uses the agent's typed service endpoints
  (`:1826-1868`).
- **`deployment_launch_mode` is hardware-decided.** Explicit `local|rpc` wins;
  `auto` picks local only for a single non-Windows box with no host chips;
  Windows remotes always stay RPC (`:187-272`). Callers must honour the same
  verdict.
- **Launch never saves a rolled port.** A busy listen port rolls for that launch
  only; the saved port stays the operator's choice (`:2098-2140`).
- **Report shape is consumed by UI and farmctl.** `launch()` returns
  `{host, port, port_rolled, failed, steps, warnings}` via `run_steps`; farmctl
  `start` prints steps and exits nonzero on failure (`tests/test_farmctl.py:177-206`).
- **Reload is non-blocking + deduped.** `reload_daemon_async` skips when a reload
  is already in progress; boot reconcile only reloads an already-running daemon
  (`src/app.py:425-453`).
- **Strict gate on launch/stop.** Restricted keys may only launch/stop exact
  granted tokens; variant grant doesn't widen to base; private models 404
  (`src/routes/launch.py:45-114`; `tests/test_launch_strict_gate.py`).

## Recipes

### Add a swap setting

1. Add field to `SwapIn` in `src/routes/swap.py` and to `save_settings` /
   `load_settings` in `src/swap_manager.py`.
2. Persist in `config/swap.yaml`; keep engine-qualified path resolution intact.
3. Update `docs/model-loading.md`/`docs/api.md`.

### Change launch orchestration

1. Edit `launch()`'s step list only; keep `run_steps` names and report keys
   (`generate`, backup, write, validate, start, health).
2. Update `tests/test_swap_manager.py` and any farmctl step assertions.

### Add a serve-group behavior

1. Edit the serve-group emission block (`src/swap_manager.py:~1470-1556`);
   preserve one-group-per-member claiming and `swap:true` forced off for
   load-balanced replicas.
2. Keep `config/swap_groups.yaml` as the CRUD store.

## Persistence / config / secrets

- `config/swap.yaml` (daemon settings) and `config/swap_groups.yaml` (groups) are
  runtime YAML stores.
- Host-side `config.yaml` + scripts are generated output; secrets ride only in
  `swap-secrets.env` (0600).
- Backup files `.bak-<timestamp>` are best-effort copies; the vault `.env` is
  0600.

## Verify

```bash
.venv/bin/python -m py_compile src/swap_manager.py src/swap_apply.py src/swap_client.py src/steps.py src/routes/swap.py src/routes/launch.py
.venv/bin/python -m pytest tests/test_swap_manager.py tests/test_swap_apply.py tests/test_launch_strict_gate.py
.venv/bin/python -m pytest tests/test_port_roll.py tests/test_build_command.py
```

## Sync obligations

User-facing: update `docs/model-loading.md`, `docs/topologies.md`,
`docs/api.md`, `docs/cli.md` (start/stop/launch), `farmctl` if scriptable, and the
sibling `../llama-rpc-farm-site` per AGENTS.md.
