---
name: tui-shell
description: Harness terminal client (Go/Bubble Tea) — navigation, modals/pickers, slash commands, board overlay, rendering order, mouse/selection, and install. Load before editing tui/.
area: tui/
files:
  - tui/main.go
  - tui/internal/ui/model.go
  - tui/internal/ui/board.go
  - tui/internal/ui/themes.go
  - tui/internal/api/*.go
---

# TUI shell — Harness terminal client

## What this area is

`tui/` is the Go/Bubble Tea `harness`/`lrf` client. It talks to the same farm
API as the web Harness. It is **not** a second backend and keeps no second
history: chats/settings/agents/board stay server-owned.

## Ownership map

| File | Owns |
|---|---|
| `tui/main.go` | flags, login bootstrap, program start |
| `tui/internal/ui/model.go` | Model/Update/View, slash commands, modal state, pickers, input, SSE |
| `tui/internal/ui/board.go` | board view, board navigation, board action menu, board API commands |
| `tui/internal/ui/themes.go` | theme tokens and helpers |
| `tui/internal/api/*.go` | HTTP client and typed payloads |

## House rules (do not violate)

1. **Slash commands open modals/pickers by default.** No required arguments for
   normal use. Arguments are optional power-user fast paths only.
2. **Modals are king.** New work opens a picker/form/file-picker, not a new page.
   Reuse `listPicker`, `settingsEdit`, `filePicker`, `automationForm` where they
   fit.
3. **Board is a modal overlay**, not a full page. `View()` must render the
   underlying chat/welcome screen, then `m.boardOverlay(...)`.
4. **`/board` opens a board picker modal first** (view/create/delete; empty =
   no-boards modal), then the board overlay. Board navigation uses arrows +
   Enter, not single-letter actions:
   `↑/↓` card, `←/→` column, `Enter` card-actions menu, `Esc` close.
5. **Modal keys beat board keys.** In `Update`, a board key handler must not run
   while `listPicker`, `settingsEdit`, `filePicker`, `automationForm`, or
   `providerForm` is open.
6. **Command categories are grouped.** Add the command to `localCommands` and
   `commandCategory()`; keep the palette category order stable (Sessions,
   Models, Tools, Addons, Automation, App). Avoid interleaving categories or
   headers repeat.
7. **No hot reload.** Rebuild and reinstall after changes.

## Traps we have already hit

- Returning the board view before `welcomeMode()` made `/board` look broken
  when no chat was active. Overlay the board on both welcome and chat views.
- Opening a picker while the board was open without rendering `m.modal()` made
  the UI look frozen. `boardOverlay()` must paint both board and modal.
- Giving board actions single-letter shortcuts violates the house style; use
  the Enter action menu and modal sub-actions.
- Typing required IDs/paths into slash commands is not acceptable UX.

## Recipes

### Add a slash command
1. Add a `commandSpec` to `localCommands` with `Arg: false` (modal-first).
2. Add the category in `commandCategory()`.
3. Handle it in `runCommand`; with no arg open a picker/form.
4. Add a test expectation in `commands_test.go` when category/navigation
   changes.

### Add a board action
1. Add a row to `openBoardCardMenu`.
2. Handle the action in `applyListPicker` (`case "board-card"`).
3. For input, open `settingsEdit` with a `board_*:` field and handle it in the
   settingsEdit Enter switch.
4. For files, use `openFilePicker("board-attachment:<card-id>")` and handle the
   purpose in `filePickerEnter`.
5. Refresh via `boardActCmd`/`loadBoardCmd` so the board reflects the change.

### Add a board context field
1. Extend the Go `BoardCard` struct and the web API payload.
2. Show it in `boardDetailLines`, not as a new page.
3. If editable, use a modal (`settingsEdit`/file picker), never a typed slash
   argument.

## Verification

```bash
cd tui && gofmt -w internal/ui internal/api && go test ./...
go build -trimpath -o /tmp/harness-new .
install -m 755 /tmp/harness-new ~/.local/bin/harness
ln -sfn harness ~/.local/bin/lrf
```

Smoke test with tmux (headless), not only unit tests:

```bash
tmux new-session -d -s lrftest -x 120 -y 40
tmux send-keys -t lrftest 'lrf --url https://127.0.0.1:8199 --key <key>' Enter
tmux send-keys -t lrftest -l '/board'; tmux send-keys -t lrftest Enter
tmux capture-pane -pt lrftest
```

Verify: board appears as a modal over chat/welcome, arrows navigate, Enter opens
the action menu, Esc closes, no keys freeze, and `/` categories do not repeat.

## 2026-12-05 cloud harness parity

The TUI shares `/api/assistant/*` with the web Harness, so it must keep up with
the cloud-harness features:

- **Body:** `POST /api/assistant/chat` sends `backend` (harness id or empty ->
  server uses the chat pin / saved setting) and `harness_model` (ACP config
  option value, e.g. `default`/`opus`/`sonnet`).
- **SSE events handled in `handleStreamEvent`:** `model_info` (sets
  `m.usedModel` for the header), `tool_call`/`tool_call_delta`/`tool_result`
  (matched by `id` when present, else name), and the new **`tool_update`**
  (`applyToolUpdate`) which updates a tool row in place (name/args/status/
  output). `api.Tool`/`api.Segment` carry `ID` and `Status`; `toolRunning`
  treats an explicit `status` as authoritative.
- **`/model`** now includes a **Cloud harnesses** entry: it lists each
  available harness's ACP models (e.g. `Claude Code · Opus 5.5`, `Auto`); choosing
  one sets `backend` + `harness_model` and persists them, while choosing a farm
  model switches back to `farm`. `/backend [id] [model]` remains the direct form.
- **`/backend [id] [model]`:** sets the harness and optional model, persists via
  `/api/assistant/settings` (`harness_backend`, `harness_model`). Without args
  it opens a picker (`backend_picker.go`): the granted backends (unavailable
  ones show their reason and are refused), then a model picker when the
  backend offers more than one model.
- **`/mode [farm|local]`:** the Llama Farm Harness desktop app has a farm mode
  (this TUI) and a local mode (its own TUI `harness-local`, installed beside
  this one). Only in the app's install: `main.go` passes `Mode`/`SetMode` only
  when `harness-local` sits beside the binary, so the farm's own terminal has
  no `/mode` (hidden from the palette and /help). Without args it opens a picker; `local` saves `mode.json`
  (`<config>/Llama Farm Harness/`, read by `lrf` every start) and quits so
  `main.go` hands the terminal to `harness-local`. Refused when
  `harness-local` is not installed (`mode.go`). `m.backend`/`m.harnessModel` also load from settings; the header
  shows `⇄ <backend> · <usedModel|harnessModel>`.
- **Reasoning:** `delta.reasoning_content`/`reasoning` already stream into the
  thinking block (Claude emits summarized thoughts when the farm sets
  `CLAUDE_CODE_THINKING_DISPLAY=summarized`).
- **Farm tools** (`farm_spawn_agent`, `farm_board_*`, `farm_automation_*`,
  `farm_machine_*`, `farm_companion_*`) are server-side MCP; the TUI only needs
  `tool_update` rendering. `ask_user` permission prompts already route through
  the question modal.
