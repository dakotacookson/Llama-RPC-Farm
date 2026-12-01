# Terminals addon: per-user Open Terminal sandbox

**Farm Addons → Terminals** manages a Docker container running
[Open Terminal](https://github.com/open-webui/open-terminal) in multi-user
mode. It gives each farm user a separate Linux account and home directory for
running commands, scripts, and code from the Assistant or the Terminals page.

- Backend: `src/farm_addons/terminal.py`
- Routes: `src/routes/addons_terminal.py`
- UI: `ui/templates/index.html` (`#tab-addons-terminal`), `ui/static/app.js`
- State: `config/farm_addons/addons.yaml` → `terminals.open_terminal`

## What it provides

| Operation | Path |
|-----------|------|
| Status | `GET /api/addons/terminal/status` |
| Install / start / stop / restart / uninstall | `POST /api/addons/terminal/{install,start,stop,restart,uninstall}` (admin) |
| Config (admin) | `GET/PATCH /api/addons/terminal/config` |
| Logs (admin) | `GET /api/addons/terminal/logs` |
| Run a command (per-user) | `POST /api/addons/terminal/exec` |
| Read/send the user's shell | `GET /api/addons/terminal/user/output`, `POST /api/addons/terminal/user/input` |
| Client config | `GET /api/addons/terminal/client-config` |

The Assistant uses the same sandbox with a native `run_terminal` tool. It
maps the farm identity to `X-User-Id` and the conversation to
`X-Session-Id`; Open Terminal provisions an OS user, a `0700` home, and a
session-scoped working directory. Files written under `artifacts/` are
exposed in the Assistant's **Artifacts** tab for download/delete. The
Artifacts tab and terminal tool are hidden unless the addon is installed.

## Install and lifecycle

The addon installs:

- image: `ghcr.io/open-webui/open-terminal:latest` (configurable)
- container: `farm-open-terminal`
- bind: `127.0.0.1:<port>:8000` (default `8100`)
- volume: `<data>/generated/terminal/open-terminal` mounted at `/home`
- env: generated API key, `OPEN_TERMINAL_MULTI_USER=true`,
  `OPEN_TERMINAL_BROWSER_NO_SANDBOX=true`
- limits: memory, CPUs, PID limit; loopback-only host bind

Uninstall removes the container; per-user home data is kept unless **Purge
data on uninstall** is checked. The Assistant auto-installs the container on
first terminal-tool use if it is missing.

## Security and best practices

Open Terminal's own guidance is the source of truth; the short version:

- **Docker only.** Bare-metal Open Terminal runs with your user's permissions.
- **Strong API key.** The addon generates one and stores it encrypted
  (`api_key_enc`); it never appears in YAML plaintext or API responses.
- **Loopback/private network.** The host port binds `127.0.0.1` by default.
  The container still has Docker-bridge egress unless restricted.
- **Resource limits.** Memory/CPU/PID limits stop a runaway script taking the
  host down.
- **No Docker socket.** Never mount `/var/run/docker.sock` unless everyone
  with terminal access is trusted with host Docker.
- **MULTI_USER is a workspace split, not isolation.** Users share the kernel,
  process list, network stack, and `/tmp`; root in the container is within
  reach. Use one container per user when users must be protected from each
  other.
- **Egress allowlist.** Set `terminals.open_terminal.allowed_domains` (for
  example `pypi.org,github.com`) to put Open Terminal behind its DNS/egress
  firewall; the container must be recreated to apply. Empty means
  unrestricted.

The Terminals page shows the isolation warning and whether egress is
restricted or unrestricted.

## Relationship to the Agents terminal

`docs/terminal.md` covers the admin-only **Agents** tab (xterm.js + local
PTY for OpenCode/Hermes on the farm host). **Terminals** is different: it is
the per-user Docker sandbox used by the Assistant and the Terminals page.
