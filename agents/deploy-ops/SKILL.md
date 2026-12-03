---
name: deploy-ops
description: Local start/restart scripts, the nginx/public-443 setup, idempotent remote installers, stop helpers, runtime env, and Docker ops. Load when editing restart.sh/run.sh/restart-llama-swap.sh, deploy/nginx, scripts/setup-public-nginx.sh, scripts/install-remote*, scripts/install-peer-agent.sh, scripts/stop_all.sh, docker/, or docs/reverse-proxy.md / public-api.md.
area: infra
files:
  - restart.sh
  - run.sh
  - restart-llama-swap.sh
  - deploy/nginx/llama-rpc-farm.conf
  - scripts/setup-public-nginx.sh
  - scripts/install-remote.sh
  - scripts/install-remote.ps1
  - scripts/install-remote-agent.sh
  - scripts/install-remote-agent.ps1
  - scripts/install-peer-agent.sh
  - scripts/stop_all.sh
  - docker/
  - docker-compose.yml
  - config/runtime.env.example
  - docs/reverse-proxy.md
  - docs/public-api.md
---

# Deploy & ops
## What it is

Operator-facing lifecycle: how the farm starts, stops, restarts, installs
remotely, and gets exposed safely. The dangerous distinction is **UI-only vs
full restart**, and the second is network-wide.

## Ownership map

| File | Owns |
|---|---|
| `restart.sh` | Full restart (default/`--full`) and `--ui` mode; local swap stop; fleet llama stop; UI lifecycle. |
| `run.sh` | Start UI only if not already running; free stale :8199; detach. |
| `restart-llama-swap.sh` | Backwards-compatible alias for `restart.sh --full` (not swap-only). |
| `deploy/nginx/llama-rpc-farm.conf` | Sample TLS vhosts for UI (:8199) and gateway (:8090). |
| `scripts/setup-public-nginx.sh` | Public 443 → gateway-only vhost, certbot, runtime-env flags. |
| `scripts/install-remote.sh` / `.ps1` | One-line source clone/reuse + `install.sh`/`install.bat`. |
| `scripts/install-remote-agent.sh` / `.ps1` | One-line peer-agent install (uv/python bootstrap, service, token). |
| `scripts/install-peer-agent.sh` | Local Linux peer-agent install with systemd user unit. |
| `scripts/stop_all.sh` | Stop one worker's local llama-server + remote RPC via agent. |
| `docker/`, `docker-compose.yml` | Container entrypoint and profiles (shared with packaging). |
| `config/runtime.env.example` | Documented runtime env keys. |
| `docs/reverse-proxy.md`, `docs/public-api.md` | Operator-facing exposure rules. |

Single sources of truth: `restart.sh` mode dispatch (`restart.sh:33-39`),
and the runtime-env key set (`config/runtime.env.example:1-20`).

## Invariants & traps

- **`./restart.sh --ui` must NOT stop models or llama-swap.** The `ui`
  branch frees only :8199 and returns before any swap/fleet stop
  (`restart.sh:138-145`). Reordering that branch above the full path would
  kill every loaded model.
- **The default/full restart is network-wide.** It stops local llama-swap +
  llama-server (`restart.sh:85-100`) and then calls `stop_rpc` for every
  configured machine plus custom runtimes (`restart.sh:102-127`,
  `147-154`). Only use it when you intend to stop the whole fleet.
- **`restart-llama-swap.sh` is not swap-only**; it execs `restart.sh --full`
  (`restart-llama-swap.sh:1-4`).
- **`run.sh` is start-if-not-running** (`run.sh:25-29`) and frees :8199 first
  (`run.sh:41-43`).
- **Port ownership is freed by port, not loose names.** `free_ui_port` uses
  `fuser -k 8199/tcp` and `pkill -f "src/app.py"`, which cannot match
  `restart.sh` (`restart.sh:49-63`); keep that anchor.
- **Detach across platforms:** `setsid -f` with `nohup` fallback for macOS
  (`restart.sh:67-72`, `run.sh:46-52`).
- **`config/runtime.env` is read by shell scripts AND the app**, so add a key
  in both the source block (`run.sh:14-19`, `restart.sh:20-25`) and the app's
  `runtime_paths.load_runtime_env` path.
- **nginx trusts forwarded headers only from a trusted proxy.**
  `FARM_TRUSTED_PROXIES=127.0.0.1`, `X-Real-IP`/`X-Forwarded-For`/
  `X-Forwarded-Proto`, and SSE-safe buffering are set in the sample
  (`deploy/nginx/llama-rpc-farm.conf:4-8`, `34-44`, `60-71`).
- **The public installer exposes only :8090**, never UI/agent/RPC
  (`scripts/setup-public-nginx.sh:13-15`, `178-196`); it writes
  `FARM_TRUSTED_PROXIES`/`FARM_REQUIRE_AUTH`/`FARM_GATEWAY_REQUIRE_KEYS`
  (`:87-98`, `71-81`) and deliberately not `FARM_COOKIE_SECURE`
  (`docs/public-api.md:113-114`).
- **Remote installers must be idempotent**: `git pull --ff-only` on an
  existing checkout (`install-remote.sh:14-16`, `.ps1:14-16`), error on an
  occupied non-empty destination (`:18-21`), and reuse the venv
  (`install-remote-agent.sh:71-87`).
- **Old-glibc agent hosts need musl uv + `uv venv --seed`** so
  `/agent/update`'s `python -m pip` works (`install-remote-agent.sh:46-54`,
  `127-129`; `install-peer-agent.sh:52-55`, `116-118`).
- **Agent token files are 0600** (`umask 077`/`chmod 600`):
  `install-remote-agent.sh:137-143`, `install-peer-agent.sh:132-134`.
- **Linux agent service enables linger** (`install-peer-agent.sh:152-154`,
  `install-remote-agent.sh:147-152`).
- **`stop_all.sh` stops the remote worker through the agent**, never SSH:
  `agent.rpc_stop` (`scripts/stop_all.sh:88-90`).

## Recipes

### Edit restart behaviour

1. Change only the intended branch in `restart.sh` (`--ui` vs full).
2. Keep the runtime-env source block near the top (`restart.sh:20-25`).
3. Run `bash -n restart.sh` and `pytest tests/test_restart_script.py`.

### Change public exposure

Edit `scripts/setup-public-nginx.sh` and/or `deploy/nginx/llama-rpc-farm.conf`,
keeping the gateway-only upstream and SSE-safe settings; update
`docs/reverse-proxy.md` + `docs/public-api.md` together and run `bash -n`.

### Change an agent installer

Edit both POSIX and PowerShell variants, preserve musl uv, `--seed`, the 0600
token file, and service registration; run `bash -n` on the POSIX scripts.

### Add a runtime env key

Document it in `config/runtime.env.example`; confirm the app imports it after
`load_runtime_env`; mention it in `docs/reverse-proxy.md` if security related.

## Persistence / config / secrets

- Runtime env: `config/runtime.env` (git-ignored), example in
  `config/runtime.env.example`; packaged builds use their data dir.
- UI log: `/tmp/llama-web.log` (POSIX) (`run.sh:21`, `restart.sh:27`).
- Agent token: `<config>/llama-peer-agent/agent.env`, 0600 (digest written
  by the agent on pairing).
- nginx config: `/etc/nginx/sites-available/llama-rpc-farm-public.conf`
  (`scripts/setup-public-nginx.sh:100-101`).

## Verify

```bash
bash -n restart.sh run.sh restart-llama-swap.sh scripts/setup-public-nginx.sh scripts/install-remote.sh scripts/install-remote-agent.sh scripts/install-peer-agent.sh scripts/stop_all.sh
.venv/bin/python -m pytest tests/test_restart_script.py tests/test_runtime_env.py tests/test_proxy_trust.py -q
docker compose config >/dev/null   # if docker is available
```
## Sync obligations

Exposure/lifecycle changes are user-facing: sync `docs/reverse-proxy.md`,
`docs/public-api.md`, `docs/setup.md`, root `README.md`, and the sibling site.
