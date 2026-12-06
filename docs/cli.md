# farmctl — command-line client

`farmctl` is part of the main app. It is **API-only**: it talks to the
running app on `:8199` over HTTP and never reads `config/`, the vault, or
peers directly. That means it sees the same in-memory state as the UI and
can report on every machine the farm manages.

```
./farmctl <command> [options]
```

Windows: `farmctl.bat`. From a source checkout you can also run
`.venv/bin/python src/farmctl.py`.

## Auth and target

Every request needs a key — the control plane is default-deny, so even on
the master loopback is not trusted. Pass `--key` (or set `FARMCTL_KEY` /
`FARM_API_KEY` / `FARM_ACCESS_KEY`; on a fresh install before any key exists
the bootstrap window is open):

```bash
./farmctl --url http://10.0.0.10:8199 --key sk-farm-... status
# or
export FARMCTL_URL=http://10.0.0.10:8199
export FARMCTL_KEY=sk-farm-...
./farmctl status
```

Global options:

| Option | Meaning |
|---|---|
| `--url URL` | Farm base URL (default `http://127.0.0.1:8199`, env `FARMCTL_URL`/`FARM_URL`) |
| `--key KEY` | Access key (env `FARMCTL_KEY`/`FARM_API_KEY`/`FARM_ACCESS_KEY`) |
| `--json` | Machine-readable output |
| `--timeout SEC` | Per-request timeout (default 120s) |

## Commands

### `status`

One row per configured machine: role, OS, online/offline, RPC running,
GPU count, VRAM, max temp, RAM, CPU — plus the llama-swap daemon state and
currently loaded models. Per-GPU detail follows the table.

```bash
./farmctl status
./farmctl --json status | jq '.stats.totals'
```

APIs: `/api/machines`, `/api/stats`, `/api/swap/status`,
`/api/swap/loaded`.

### `models`

Lists configured models and their variants (effective servers, context,
split mode). Scoped keys only see the models they are granted.

```bash
./farmctl models
./farmctl --json models | jq '.[].model_id'
```

API: `/api/models`.

### `start`

Generates/pushes the llama-swap config and starts the **daemon only**.
llama-swap loads models on demand, so this does **not** load every
configured model. It is the CLI equivalent of the dashboard's
"Launch All" button.

```bash
./farmctl start
```

API: `POST /api/swap/launch`. Prints the launch step report and exits
nonzero if any step fails.

### `stop`

Stops the llama-swap daemon and any farm-managed `llama-server` / RPC
processes, so nothing is left orphaned.

```bash
./farmctl stop
```

API: `POST /api/swap/stop`.

### `launch --model ID`

Loads and warms **one** model through llama-swap, waiting for the load.
Use `model_id--variant-label` for a variant.

```bash
./farmctl launch --model qwen3-8-27b-uncensored-q4-k-m-128k
./farmctl launch --model my-model--small --load-timeout 1800
```

API: `POST /api/swap/load/{model_id}`.

### `unload ID`

Unloads one model from llama-swap, freeing its VRAM/RAM.

```bash
./farmctl unload qwen3-8-27b-uncensored-q4-k-m-128k
```

API: `POST /api/swap/evict/{model_id}`.

### `doctor`

Per-machine readiness checklist (peer agent, `llama-server`,
`ggml-rpc-server`, llama-swap on the swap host) plus daemon state.
Exits nonzero if anything is missing or the daemon is down.

A failing readiness probe does **not** abort the command: the readiness
error is reported and the daemon section is still printed. With `--json`,
the payload includes `readiness_error` (empty string when the probe
succeeded).

```bash
./farmctl doctor
./farmctl --json doctor | jq '.readiness.machines'
./farmctl --json doctor | jq '.readiness_error'
```

APIs: `/api/readiness`, `/api/swap/status`, `/api/machines`.

### `snapshot`

Writes a redacted JSON support snapshot: machines, models, RPC map, swap
settings/status/loaded, stats, settings, and readiness. Password and
token fields are stripped. `--fast` skips the readiness probe; `--out -`
writes to stdout.

```bash
./farmctl snapshot
./farmctl snapshot --fast --out /tmp/farm.json
```

APIs: `/api/machines`, `/api/models?full=1`, `/api/rpc-map`,
`/api/swap/*`, `/api/stats`, `/api/settings`, `/api/readiness`.

### `deps [--install ID] [--dry-run]`

Host dependency status for the **main machine** (the app host): Python, Docker,
Node, uv, pipx, git, resolved for the host OS/distro/arch. `--install ID`
runs the OS-aware installer and streams its log; `--dry-run` prints the command
without running it. Exit `1` if the installed dependency is still not usable.

```bash
./farmctl deps
./farmctl deps --json
./farmctl deps --install docker
./farmctl deps --install node --dry-run
```

APIs: `/api/host-deps`, `/api/host-deps/{id}`, `/api/host-deps/{id}/install`.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success |
| `1` | Request failed, command reported failure, or app unreachable |
| `2` | Usage error (bad/missing arguments) |
| `130` | Interrupted (Ctrl-C) |

## Notes

- `--json` is accepted before or after the subcommand.
- The CLI never talks to a peer agent directly; every operation goes
  through the app's API, so peer and auth policy live in one place.
- `farmctl` does not hot-reload anything. After editing `src/*.py`, restart
  the app (`./restart.sh --ui`) before expecting new CLI-facing routes to
  exist.


## Tuning

```bash
./farmctl tune <model>                    # status
./farmctl tune <model> --estimate         # math-only estimate
./farmctl tune <model> --defaults         # apply safe defaults
./farmctl tune <model> --start --wait     # live tune, poll until done
./farmctl tune <model> --cancel
./farmctl tune <model> --seed
./farmctl tune <model> --drift
```

API: `/api/models/{id}/tune/{estimate,defaults,start,status,cancel,seed,drift}`.

## Harness

```bash
./farmctl assistant --config
./farmctl assistant --chats
./farmctl assistant --show-chat <id>
./farmctl assistant --new-chat "Title"
./farmctl assistant --history
./farmctl assistant --settings
./farmctl assistant --warm <model> --warm <model2>
./farmctl assistant --memory ensure
./farmctl assistant --memory create --name <collection> --model <embedding-model>
./farmctl assistant --memory clear --name <collection>
./farmctl assistant --memory delete --name <collection>
./farmctl ask "Summarize this" --model <model> [--collection <name> --embedding-model <model>]
```

`ask` streams content deltas and prints reasoning to stderr.

## Terminal and addons

```bash
./farmctl terminal
./farmctl terminal --install
./farmctl terminal --exec "pwd && ls" --cwd /tmp
./farmctl terminal --artifacts
./farmctl terminal --download artifacts/report.pdf --out report.pdf
./farmctl terminal --delete artifacts/old.txt
./farmctl terminal --logs --tail 200

./farmctl addons
./farmctl addons --compatibility
./farmctl addons --mcp-start <server-id>
./farmctl addons --mcp-stop <server-id>
```

## Machines and groups

```bash
./farmctl machine list
./farmctl machine detect --name <machine>
./farmctl machine delete --name <machine>
./farmctl groups list
./farmctl groups delete --name <group>
```

Deleting a machine also removes its name/id from every machine group.

## Single sign-on

```bash
./farmctl sso status                       # on/off + providers (admin key)
./farmctl sso test --provider google       # discovery + signing keys + redirect URI
./farmctl sso enable  [--provider google]  # whole feature, or one provider
./farmctl sso disable [--provider google]
```

Provider settings and client secrets are edited in Access → Single sign-on;
the CLI never sends or prints secrets. Password logins are unaffected by
these toggles. See [sso.md](sso.md).
