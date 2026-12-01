# Agent terminal (OpenCode / Hermes)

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

PTY support uses the POSIX `pty` module (Linux/macOS). Windows needs a ConPTY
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
