# Harness terminal client

`harness` (alias **`lrf`**) is the terminal UI for the farm Harness. It is a Go/Bubble Tea
single binary for Linux, macOS, and Windows, and talks to the same API as the
web GUI. Chats, settings, tools, memory, artifacts, agents, automations, and
notifications therefore stay synchronized with the GUI.

The GUI remains the source of truth. `harness` never keeps a second history:
it opens the same chat IDs, saves messages back to the farm, and follows the
farm's settings event stream.

## Install

Farm platform installers (`.deb`, `.pkg`, Windows `setup.exe`) bundle the
matching `harness` binary and install the `lrf` alias alongside the app. To
install the TUI separately from a farm release:

```bash
curl -fsSL https://raw.githubusercontent.com/dakotacookson/Llama-RPC-Farm/main/scripts/install-harness.sh | bash
```

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/dakotacookson/Llama-RPC-Farm/main/scripts/install-harness.ps1 | iex
```

Release assets are `harness-linux-amd64`, `harness-linux-arm64`,
`harness-darwin-amd64`, `harness-darwin-arm64`, and
`harness-windows-amd64.exe`, each with a `.sha256`.

## Connect

```bash
lrf --url http://127.0.0.1:8199 --key sk-farm-...
lrf --url https://farm.example --user zazi
```

Loopback connections may be trusted. From another machine pass `--key`, or use
`--user`/`--password` for a web login. If the farm answers `401`, the terminal
automatically opens a sign-in screen; successful login saves the session cookie
to the platform config directory (`llama-farm/harness.json`) and later launches
reconnect without prompting. Use `--save` to persist URL/key/model changes.

## Commands

Every install creates the short alias `lrf` (and `LRF` where the filesystem is case-sensitive). Type `/help` in the composer. The terminal exposes the same operations as the
GUI through commands and a chat-first interface:

- chats: `/new`, `/open`, `/delete`, `/fork`, `/archive`, `/import`, `/export`, `/search`
- models/settings: `/model`, `/decision`, `/settings`, `/config`
- tools: `/skills`, `/mcp`, `/prompts`, `/terminal`
- memory: `/collection`, `/memory ensure|create|clear|delete`
- artifacts/agents: `/artifacts`, `/artifact-download`, `/artifact-delete`, `/agents`, `/agent-cancel`
- automations/notifications: `/automations`, `/automation-run`, `/automation-toggle`, `/automation-delete`, `/notifications`
- `/reload` resynchronizes from the farm

## Keys

`enter` send · `ctrl+j` newline · `esc` stop · `ctrl+n` new chat ·
`ctrl+b` toggle chat list · `pgup`/`pgdown` scroll · `ctrl+r` reload.

## Long chats

The farm compacts context server-side per model window. The terminal reuses that
same conversation and compaction path, so long chats behave identically in the
GUI and terminal. Use `/search` to jump to older chats and `pgup` to scroll.
