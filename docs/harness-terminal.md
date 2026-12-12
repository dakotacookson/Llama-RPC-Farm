# Harness terminal client

`harness` is the farm-mode terminal UI; `harness-local` is the local/standalone
terminal UI; the **`lrf`** launcher follows the app's `mode.json` and opens the
matching one. It is a Go/Bubble Tea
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

Bare hosts and loopback HTTP default to HTTPS. Self-signed certificates use
trust-on-first-use, then stay pinned. From another machine use a web login;
shared auth from the companion app is reused automatically. If the farm answers `401`, the terminal
automatically opens a sign-in screen; successful login saves the session cookie
to the platform config directory (`llama-farm/harness.json`) and later launches
reconnect without prompting. Use `--save` to persist URL/key/model changes.

## Commands

Every install creates the short alias `lrf` (and `LRF` where the filesystem is case-sensitive). Type `/help` in the composer. The terminal exposes the same operations as the
GUI through commands and a chat-first interface:

- chats: `/new`, `/open`, `/delete`, `/fork`, `/archive`, `/import`, `/export`, `/search`
- models/settings: `/model` (provider picker first, then that provider's model list), `/decision`, `/settings` (includes **Assistant name**), `/config`
  - The provider picker shows **Local**, **Ollama Cloud**, every configured provider, and every **unconfigured provider preset** from the catalog. Selecting an unconfigured preset opens its setup form.
  - Cloud harness rows show available ACP harnesses; unavailable ones are listed with their install/login hint so it is clear what is missing rather than silently hiding them.
- providers: `/provider-catalog` (choose a preset, then configure it in a modal), `/provider-remove`
- tools: `/skills`, `/mcp`, `/prompts`, `/terminal`
- memory: `/collection`, `/memory status|extract|download|ensure|create|clear|delete`
- code: `/code [on|off]`, `/workspace [path]`, `/index [farm-host-git-path] [collection]`
- artifacts/agents: `/artifacts`, `/artifact-download`, `/artifact-delete`; sub-agents appear in the live side panel
- `/mode [farm|local]` switches app mode; both TUIs support it, and `lrf mode local|farm` does the same from a shell without a GUI.
- `/backend [id]` shows or sets this chat's external agent harness (Cloud Harnesses); the header shows a `⇄ <backend>` badge when non-farm.
- Kanban: `/board` opens a **board picker modal** (choose a board, create one,
  or delete one; an empty owner sees the no-boards modal). After choosing a
  board, arrows navigate cards/columns, `enter` opens the card action menu
  (details, comments, attachments, add comment, upload, workspace, model,
  status, dispatch, retry, split, land, activity, switch board, auto-dispatch,
  delete), and `esc` backs out. No ID/path arguments are required.
- automations/notifications: `/automations`, `/automation-run`, `/automation-toggle`, `/automation-delete`, `/notifications`
- stop: `/stop` or `esc`/`ctrl+x`
- recovery: `/retry` resends a message whose turn was interrupted
- `/reload` resynchronizes from the farm

`/settings` shows **System prompt (custom)**; an empty value means the generated
built-in prompt is used. Cloud-harness ACP `tool_call` / `tool_call_update`
events stream into the same tool cards as farm tools, and are saved with the
turn. Continue-mode turns use the ordered fallback chain and do not spawn
sub-agents during the handoff turn.

The TUI exposes memory maintenance but does not yet show provider balances or
the selected-provider usage strip; use the web Harness or Client config Usage
card for at-a-glance farm/provider usage.

Live sync reconnects automatically with capped backoff if the farm restarts or
the network drops. Transient reads retry (429/5xx/timeouts, honoring
`Retry-After`) and permanent TLS/config errors do not. A response that ends
without its terminal frame is reported as interrupted, not as a clean finish.
If it is cut off before any text arrives, the message is kept in a local outbox
and `/retry` works even after relaunching. The footer shows an actionable hint
for the last error (auth, rate limit, farm error, dropped connection).

## Keys

`enter` send · `ctrl+j` newline · `esc`/`ctrl+x` stop · `ctrl+n` new chat ·
`ctrl+b` toggle chat list · `ctrl+a` toggle the live agent side panel ·
`pgup`/`pgdown` scroll · `ctrl+r` reload · `ctrl+t` expand tool details.

Mouse capture is on by default: the wheel scrolls and clicking a tool, thinking,
or agent row expands it. Drag-motion events are ignored, so selection never
causes repaint lag. For fully terminal-native selection/copy, disable capture
with `LRF_MOUSE=0` (or hold Shift while dragging in most terminals):

```bash
# Linux / macOS
LRF_MOUSE=0 lrf
```

```powershell
# Windows PowerShell
$env:LRF_MOUSE=0; lrf
```

```bat
REM Windows cmd.exe
set LRF_MOUSE=0 && lrf
```

The agent side panel and live sync both reconnect automatically after a farm
restart.

If a connected desktop companion stops answering, the farm marks that machine
backend offline instead of blocking the turn. The selection is kept and the
companion stays listed as offline, so `/machine` still shows it and a saved
chat keeps its backend. A terminal/file call that needs it fails explicitly
("selected machine backend … is offline; no command was run") — the farm never
silently runs that command on Open Terminal or the farm host. The companion
reconnects and re-registers automatically; use `/machine` (or a per-call
`machine` argument on `run_terminal` and the file tools) to choose another
backend.

The header always shows the current machine (`Farm`, `Farm native`, or the
selected companion harness). While generating, the footer shows the stop keys.
Assistant text and tool cards render in their original interleaved order.

## Long chats

The farm compacts context server-side per model window. The terminal reuses that
same conversation and compaction path, so long chats behave identically in the
GUI and terminal. Use `/search` to jump to older chats and `pgup` to scroll.
