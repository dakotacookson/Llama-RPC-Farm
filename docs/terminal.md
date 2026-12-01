# Agent terminal (OpenCode / Hermes)

> **Different feature:** this page covers the admin-only **Agents** terminal on the farm host. For the per-user Docker sandbox used by the Assistant and the Terminals addon, see [terminals-addons.md](terminals-addons.md).

The **Agents** tab runs a real terminal TUI on the farm box in the browser,
using [xterm.js](https://xtermjs.org/) on the frontend and a real PTY on the
backend. It is meant for the local/machine owner to run agent CLIs such as
[OpenCode](https://opencode.ai) and Hermes without a separate terminal app.

- Endpoint: `GET /ws/terminal?agent=<id>&cwd=<path>&session=<id>&cols=&rows=`
- Frontend assets: `ui/static/vendor/xterm/` (vendored, no build step)
- Route: `src/routes/terminal.py`

## Security model

A PTY can run arbitrary code, so this is deliberately conservative:

- **Admin only.** The default-deny WebSocket gate (`IpGateMiddleware`) runs
  first, and the handler also requires an admin identity.
- **No arbitrary commands.** Only the configured agent allowlist is spawned;
  there is no free-form shell.
- **cwd confinement.** The working directory must resolve inside the
  configured roots (default `$HOME`).
- **No farm secrets.** The child environment strips `FARM_SECRET_KEY`,
  `FARM_SALT`, `HF_TOKEN_ENC`, `AGENT_TOKEN_ENC`, and `MACHINE_*_ENC`.
- Keep the UI on a trusted LAN/VPN, like the rest of the control plane.

Disable the whole feature with `FARM_TERMINAL_DISABLE=1`.

## Multiple panes

The tab is a grid of independent terminals. **New terminal** adds a pane; each
pane has its own agent picker, working directory, session, and xterm instance,
so you can run e.g. OpenCode in one project and Hermes in another side by side.
Use the 📁 button next to a pane's cwd to pick a folder with the built-in file
browser (same modal as Settings). Closing a pane disconnects it but leaves the
session running (it shows under **Running sessions**); **Kill** ends it.

## Optional agents & installation

Agents are **optional** — the tab shows each one's status. If an agent is not
installed, the **Install** button runs its official installer in the terminal
pane (server-side allowlist, never a user-supplied command):

| Agent | Official installer |
|-------|--------------------|
| OpenCode | `curl -fsSL https://opencode.ai/install \| bash` |
| Hermes Agent | `curl -fsSL https://hermes-agent.nousresearch.com/install.sh \| bash` |

After it finishes, click **Refresh** and then **Connect**. Existing running
sessions are listed under **Running sessions** with **Attach** (reattach to a
live TUI instead of spawning another) and **Kill**.

Other popular agent CLIs are exposed as **connect-only** options — they appear
in the picker with a docs link but **no Install button** (the farm never
installs them for you). Install whichever you want yourself, then Refresh:

| Agent | Command | Docs |
|-------|---------|------|
| OpenClaw | `openclaw` | https://docs.openclaw.ai/install |
| Pi | `pi` | https://pi.dev/docs/latest/usage |
| Claude Code | `claude` | https://docs.anthropic.com/en/docs/claude-code/setup |
| Codex CLI | `codex` | https://github.com/openai/codex |
| Gemini CLI | `gemini` | https://github.com/google-gemini/gemini-cli |
| Aider | `aider` | https://aider.chat/docs/install.html |
| Goose | `goose session` | https://block.github.io/goose/docs/getting-started/installation |
| Crush | `crush` | https://github.com/charmbracelet/crush |
| Amp | `amp` | https://ampcode.com |
| Qwen Code | `qwen` | https://github.com/QwenLM/qwen-code |
| Cursor Agent | `cursor-agent` | https://cursor.com/cli |

Override any command under `terminal.agents`.

Override an installer or add one for a custom agent in
`config/settings.yaml` (each command is an argv list; keep it a trusted,
server-side value):

```yaml
terminal:
  install:
    opencode:
      command: ["bash", "-lc", "curl -fsSL https://opencode.ai/install | bash"]
    myagent:
      label: My Agent
      url: https://example.com/install
      command: ["bash", "-lc", "curl -fsSL https://example.com/install.sh | bash"]
```

## Configuration (`config/settings.yaml`)

```yaml
terminal:
  enabled: true
  roots:
    - ~/projects
    - ~/src
  agents:
    opencode: ["opencode"]
    hermes: ["hermes", "chat"]   # bare `hermes` opens the web dashboard
  idle_seconds: 3600
```

- `agents` maps a UI id to the argv spawned. Defaults: `opencode → opencode`,
  `hermes → hermes chat`.
- `roots` are the only directories a terminal may start in (blank UI cwd =
  the first root).
- Idle sessions (no connected browser) are reaped after `idle_seconds`.
- Environment overrides: `FARM_TERMINAL_DISABLE`, `FARM_TERMINAL_ROOTS`
  (`:`-separated).

## Sessions

Sessions are keyed by an id that the browser stores in `sessionStorage`, so a
page refresh reattaches to the still-running agent and replays a bounded ring
buffer (~256 KiB) of recent output. **Kill session** ends the process; closing
the tab only disconnects. The server reaps idle, disconnected sessions.

## Protocol

- Browser → server: **binary** frames are raw keyboard input; **text** frames
  are JSON control messages:
  - `{"type":"resize","cols":N,"rows":M}`
  - `{"type":"kill"}`
- Server → browser: first a JSON `{"type":"hello",session,agent,cwd,reused,exited}`
  frame, then raw PTY **bytes**.

`TERM=xterm-256color` and `COLORTERM=truecolor` are set so the TUIs render
full color.

## Platform

PTY support uses the POSIX `pty` module (Linux/macOS). **Windows is not
supported**; use the Docker-backed Open Terminal addon instead. A ConPTY
binding (`pywinpty`) and is not enabled yet — the endpoint reports
"disabled or unavailable" there.

## Troubleshooting

- **closed (auth/disabled)**: you are not an admin, no key/session, or the
  feature is disabled.
- **`'<cmd>' is not installed / not on PATH`**: the agent binary is not
  installed for the user running the farm app.
- **error: cwd is outside the allowed terminal roots**: add the directory to
  `terminal.roots`.
- **Session process has exited**: the TUI quit; click **Kill session** to
  reset the stored session id and reconnect.
