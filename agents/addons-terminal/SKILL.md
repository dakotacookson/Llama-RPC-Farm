---
name: addons-terminal
description: Farm Addons Terminals — the Docker-managed Open Terminal multi-user sandbox and the admin-only POSIX agent PTY (xterm/WebSocket). Load when changing terminal container config, per-user exec/artifacts, the egress allowlist, PTY spawn/cwd confinement, or the WS lifecycle.
area: farm-addons
files:
  - src/farm_addons/terminal.py
  - src/routes/addons_terminal.py
  - src/routes/terminal.py
  - docs/terminals.md
  - tests/test_open_terminal.py
  - tests/test_terminal.py
---

# Addons Terminals — Docker sandbox + agent PTY

## What it is

Mental model: there are two separate terminal surfaces. (1) **Open Terminal
addon** — one Docker container in MULTI_USER mode, loopback-bound, giving each
farm user a Linux account + 0700 home. That is workspace separation, NOT hard
isolation. (2) **Agent PTY** — an admin-only POSIX PTY spawned for a fixed
agent allowlist and streamed over a WebSocket to xterm.js. Never conflate
them; Windows supports only the Docker addon.

## Ownership map

| File | Owns |
|---|---|
| `src/farm_addons/terminal.py` | container config/lifecycle, per-user API client (`exec_command`, output/input), artifacts, `client_config` |
| `src/routes/addons_terminal.py` | `/api/addons/terminal/*` (status/config/install/exec/user/artifacts) |
| `src/routes/terminal.py` | agent PTY: `/api/terminal/status`, `/ws/terminal`, sessions, installers, cwd/env confinement |
| `docs/terminals.md` | user-facing guide for both surfaces |

Single sources of truth: `terminal.settings()` for the addon;
`routes/terminal._config()` for the PTY (agents/roots/installers);
`_resolve_cwd()` for confinement; `_safe_artifact_path()` for artifact paths.

## Invariants & traps

- **Workspace separation, not hard isolation.** `MULTI_USER=true` gives each
  user a Linux account + 0700 home but shares kernel, process list, network,
  and `/tmp` (`terminal.py:1-7`). Do not describe it as a security boundary;
  one container per user if users must be isolated.
- **Loopback by default.** `bind_host` defaults `127.0.0.1`, port 8100
  (`terminal.py:50-65`); the container still has Docker-bridge egress.
- **Per-user identity comes from the request.** `_user_id()` uses the login
  name or key record name, else `console` (`addons_terminal.py:19-28`), and
  is mapped to a safe `X-User-Id` via `username()` (`terminal.py:258-261`).
  `X-Session-Id` is truncated to 128 chars (`terminal.py:274`).
- **API key is encrypted and never returned.** Stored as `api_key_enc` via
  `config.encrypt_secret` (`terminal.py:87-89`); config responses expose only
  `api_key_set` (`addons_terminal.py:51-56`).
- **Resource limits and no Docker socket.** Install adds
  `--memory/--cpus/--pids-limit`, `--init`, and no socket mount
  (`terminal.py:211-225`). Keep it that way.
- **Egress allowlist needs a recreate.** `allowed_domains` adds
  `--cap-add NET_ADMIN` + `OPEN_TERMINAL_ALLOWED_DOMAINS` at `docker run`
  (`terminal.py:220-223`); changing it requires recreating the container.
  Empty = unrestricted.
- **Artifact paths are confined and size-capped.** `_safe_artifact_path`
  strips leading `/`, drops `.`, rejects `..` (`terminal.py:322-328`);
  downloads are limited to 25 MiB (`terminal.py:319`, `:366-383`) and list
  results to 500 (`terminal.py:363`). Keep `shlex.quote` on shell-built
  artifact commands (`terminal.py:374`, `:389`).
- **PTY is admin-only and a fixed allowlist.** `terminal_ws` requires admin
  or first-run and closes 1008 otherwise (`routes/terminal.py:425-430`);
  only `cfg["agents"]` argv is spawned — no free-form shell
  (`routes/terminal.py:186-212`).
- **cwd is confined to configured roots.** `_resolve_cwd` realpaths and
  requires the path to equal or be under a root (`routes/terminal.py:214-224`);
  default root `~`, overridable by `FARM_TERMINAL_ROOTS`.
- **Farm secrets are stripped from the PTY env.** `_spawn_env` drops
  `_SECRET_KEYS` and `MACHINE_*_ENC` (`routes/terminal.py:119-123`,
  `:226-233`), then sets `TERM=xterm-256color`, `COLORTERM=truecolor`.
- **POSIX only.** `_PTY_OK` is False without `pty`; Windows reports disabled
  with a pointer to Open Terminal (`routes/terminal.py:19-28`,
  `:390-410`). `FARM_TERMINAL_DISABLE=1` disables the feature.
- **Session lifecycle.** Sessions persist across refreshes with a bounded
  ~256 KiB ring buffer (`routes/terminal.py:117`, `:270-278`); detach keeps
  the process, `kill` ends it, and `_sweep` reaps idle detached sessions
  (`routes/terminal.py:360-366`).

## Recipes

### Change the Open Terminal container
1. Edit `terminal.settings()` defaults (`terminal.py:33-65`) and the
   `docker run` args in `install()` (`terminal.py:188-227`).
2. Keep loopback binding, limits, `--init`, and MULTI_USER.
3. Saving `allowed_domains` should prompt the user to recreate; add UI/tests.
4. Test in `tests/test_open_terminal.py` (`test_install_builds_locked_down_
   multiuser_container`).

### Add a per-user terminal endpoint
1. Add to `routes/addons_terminal.py`; resolve `_user_id(request)` and run
   blocking calls via `run_in_threadpool`.
2. Admin-only mutations use `_require_admin()`; per-user exec/artifacts do
   not.
3. If it touches artifacts, go through `_safe_artifact_path`.

### Add an agent / installer to the PTY
1. Add to `DEFAULT_AGENTS` (and `DEFAULT_LABELS`) in `routes/terminal.py`;
   add to `DEFAULT_INSTALL` only if it has a trusted server-side installer
   argv (connect-only entries have no `command`).
2. Roots/agents can be overridden in `settings.yaml` under `terminal:`.
3. Test in `tests/test_terminal.py` (status, env strip, WS stream).

### Change artifact handling
1. Edit `_safe_artifact_path`, `artifacts_list`, `artifact_download`,
   `artifact_delete` in `terminal.py`.
2. Keep path traversal rejection, the size cap, and `shlex.quote`.
3. Test in `tests/test_open_terminal.py` (`test_artifact_path_rejects_
   traversal`).

## Persistence / config / secrets

- Addon state: `config/farm_addons/addons.yaml` → `terminals.open_terminal`
  (git-ignored, 0600). API key stored as `api_key_enc` (Fernet).
- Container home volume: `<data>/generated/terminal/open-terminal` mounted at
  `/home`; uninstall keeps it unless `purge=true`.
- Agent PTY config: `config/settings.yaml` → `terminal:` (enabled, roots,
  agents, install, idle_seconds). The PTY runs as the farm app's OS user.

## Verify

```bash
.venv/bin/python -m py_compile src/farm_addons/terminal.py \
  src/routes/addons_terminal.py src/routes/terminal.py
.venv/bin/python -m pytest tests/test_open_terminal.py tests/test_terminal.py
```

## Sync obligations

Update `docs/terminals.md` and `docs/addons-compatibility.md`; update
`farmctl terminal` if scriptable; update the sibling
`../llama-rpc-farm-site`. See `AGENTS.md`.
