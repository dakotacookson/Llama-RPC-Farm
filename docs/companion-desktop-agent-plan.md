# Companion desktop agent: phased build plan

Status: planning. This document is the shared source of truth for the
desktop-agent work. Implement one phase at a time; do not merge a phase until
its acceptance checks pass.

## Goal

Turn the **desktop companion** into a real local coding-agent harness while
keeping the web Assistant chat-first and the Android companion unchanged.

All new agent features are gated by the existing companion/harness signal:

- desktop/Android client sets `farm_companion=1` for the farm origin
- the desktop harness poll is active
- server exposes `desktop_agent: true` only when both are true

If the harness is disabled or disconnected, the Assistant falls back to the
current Open Terminal/web behavior. Android never receives desktop-agent
features.

## Capability matrix

| Capability | Web / Android | Desktop + harness |
|---|---|---|
| Chat, memory, Skills, MCP tools, artifacts | yes | yes |
| Open Terminal sandbox | yes | fallback when harness off |
| Local terminal harness | no | yes |
| Workspace root + read/glob/grep/edit/patch | no | yes |
| Permission approvals | no (existing terminal/MCP gates only) | yes |
| Undo / snapshots / revert | no | yes |
| `AGENTS.md` project context | no | yes |
| Named agents / commands / session fork | no | yes |
| VCS / worktrees / plugins | no | yes |
| Progressive Skills + deep MCP + providers | feature-flagged, later | yes |

## Architecture

### Server

New modules (names provisional) under `src/`:

- `desktop_agent.py` — capability detection, workspace root, feature gates
- `workspace_tools.py` — read/glob/grep/list/edit/write/patch schemas + dispatch
- `permission_policy.py` — ordered allow/ask/deny rules and saved approvals
- `snapshots.py` — content-addressed file/session snapshots and revert
- `project_context.py` — `AGENTS.md` discovery/caching and instruction updates
- `agent_profiles.py` — named primary/subagent profiles
- `slash_commands.py` — command registry and expansion
- `session_store.py` — fork/export/import/archive/move (extend existing chats)
- `vcs_tools.py` — git status/diff/branch/worktree operations
- `plugin_host.py` — optional desktop plugin/hook registry
- `skills_loader.py` — progressive skill loading and supporting files
- `mcp_resources.py` — resources, prompts, elicitation, OAuth/instructions

The Assistant tool loop adds tools from these modules only when
`desktop_agent.available(request)` is true. Every tool schema is returned from
`/api/assistant/config` so the UI can hide/show controls without guessing.

### Companion

- Persist a **workspace root** in the desktop config; add a folder picker on the
  setup/connection screen and a "Change workspace" action.
- Extend the harness protocol with typed jobs for filesystem reads/writes/lists,
  glob/grep, snapshots, and VCS. Keep command jobs for the terminal.
- Stream large file/job results in chunks; honor cancellation and timeouts.
- Never expose workspace access when the harness is off.
- Android keeps the current WebView-only behavior.

### Storage

- Workspace metadata, permissions, snapshots, agent profiles, commands, and
  project context are owner-scoped and encrypted at rest.
- Snapshots store content hashes + blobs outside the workspace, never mutate
  git state.
- Approval records are durable, project-scoped allow patterns.

## Agent coordination (shared memory)

Use the existing shared run board (Phase 0 of the Assistant sub-agents) so
parallel agents do not collide.

For each phase, create one run board:

```text
runs/desktop-agent-<phase>/
  CONTRACT.md        frozen interfaces for this phase
  BOARD.md           human-readable status
  events.jsonl       append-only agent events
  board.py           locked helper
  file-locks.md      current file ownership
  decisions.md       accepted/rejected design choices
```

Protocol:

1. **Coordinator** writes `CONTRACT.md` before parallel work: endpoints, tool
   schemas, harness job shapes, data keys, and test commands.
2. Each agent posts `plan` (owned files + interfaces) to the board before
   editing.
3. One file has one owner at a time; claim it in `file-locks.md` and post
   `progress` / `blocked` / `done`.
4. Interface changes require a board `proposal`; the coordinator updates
   `CONTRACT.md` before anyone implements.
5. Agents never push directly to `main`. One branch and PR per phase; the
   coordinator integrates and runs the full checks.
6. If a phase changes another phase's contract, update this plan and the
   companion `AGENTS.md` in the same PR.
7. Tests are part of the phase, not a follow-up task.

Suggested roles:

- **Coordinator / Architect** — contract, gating, integration, PR
- **Server agent** — `src/`, tools, permissions, snapshots, tests
- **Companion agent** — `desktop/`, `android/`, harness, workspace picker
- **UI agent** — `ui/static/app.js`, `ui/static/style.css`, templates
- **QA agent** — Playwright/Android/desktop smoke tests, redaction checks

## Phase 0 — Foundations and gating

- [x] Add `desktop_agent` capability derived from `_is_companion` + active
      harness; expose it in `/api/assistant/config`.
- [x] Add a companion workspace-root config key and include it in harness
      status; no UI yet.
- [x] Hide/show an empty "Desktop agent" section only when available.
- [x] Add server tests for: web/Android never see desktop tools; desktop with
      harness sees them; harness off/expired hides them again.
- [x] Add the phase board template and update companion `AGENTS.md`.

Acceptance: no behavior change unless the flag is true; all existing tests pass.

## Phase 1 — Workspace and code tools

- [x] Companion: folder picker, persisted workspace root, change-workspace.
- [x] Harness: typed `fs_list`, `fs_read`, `fs_stat`, `fs_glob`, `fs_grep`,
      `fs_write`, `fs_edit`, `fs_patch` jobs; chunked results; path sandbox.
- [x] Assistant tools: `read`, `list_dir`, `glob`, `grep`, `edit`, `write`,
      `patch`; binary/size limits; diff output.
- [x] Workspace boundary enforcement and symlink/escape protection.
- [x] UI: show selected workspace, file tool traces/diffs, no controls when off.
- [x] Tests: traversal, symlinks, large files, binary, CRLF, patch apply,
      harness timeout/cancel.

Acceptance: model can inspect and change a local workspace without shell;
web/Android unchanged.

## Phase 2 — Permissions and approvals

- [x] Ordered `allow`/`ask`/`deny` policy per action/resource/agent.
- [x] Defaults: edits and shell ask; workspace reads allow; external paths ask.
- [x] Approval UI: allow once / always / reject, with saved pattern preview.
- [x] Per-tool and per-path rules; terminal command scanner for patterns.
- [x] Approval audit log; destructive MCP/terminal integrate with policy.
- [x] Tests: last-match ordering, saved approvals, deny overrides, expiry.

Acceptance: no edit/shell action can bypass an ask/deny rule.

## Phase 3 — Undo, snapshots, and session revert

- [x] Snapshot blobs before edit/write/patch and optionally before shell.
- [x] Diff view and restore one file / all files in a turn.
- [x] Session revert to a message boundary; clear later messages.
- [x] Retention policy and per-owner storage quota.
- [x] Tests: restore content/mode, deleted files, binary, concurrent edits.

Acceptance: every agent file change is reversible without git.

## Phase 4 — Project context (`AGENTS.md`)

- [x] Harness discovers `AGENTS.md` from workspace to root; nearest-first.
- [x] Cache by content hash; inject updates at the next model turn.
- [x] Per-chat project selection; show active instruction sources.
- [x] Configurable extra instruction files/URLs.
- [x] Tests: nested discovery, updates, missing files, workspace escape.

Acceptance: the desktop agent follows repo-specific instructions.

## Phase 5 — Named agents and commands

- [x] Agent profile schema: name, mode, model, system, permissions, steps,
      hidden, color; Markdown/JSON storage.
- [x] Built-in desktop profiles: Build, Plan, Explore, Reviewer.
- [x] Subagent selection by profile; per-agent permission evaluation.
- [x] Command registry: `$ARGUMENTS`, positional args, agent/model, shell blocks, background subagents.
- [x] UI: profile picker, command menu.
- [x] Tests: profile merge/precedence, command expansion, permission isolation.

Acceptance: users can switch and define agent behavior without editing code.

## Phase 6 — Sessions

- [x] Fork conversation at a message; branch history.
- [x] Export/import encrypted chat JSON; archive/unarchive.
- [x] Session stats: tokens/tool calls/cost where available.
- [x] Keep existing live sync, delete, clear, and compaction behavior.
- [x] Tests: fork/import coverage and live-sync cleanup.

Acceptance: chat history can be branched/ported without breaking live sync.

Known non-goal: move-chat-to-workspace — the desktop harness has one workspace
per device, so per-chat movement would make tool routing ambiguous.

## Phase 7 — VCS and worktrees

- [x] Harness VCS jobs: status, diff, branches, current branch.
- [x] Tools: `git_status`, `git_diff`, `git_branch_list`; read-only by default.
- [x] Worktree create/remove/list with owner and cleanup rules.
- [x] UI: changed-files panel and diff viewer.
- [x] Tests: dirty tree, detached HEAD, worktree cleanup, no auto-push.

Acceptance: desktop agent can review changes and isolate work without unsafe git.

## Phase 8 — Plugins and hooks (desktop only)

- [x] Plugin package format and manifest; allowlisted locations only.
- [x] Prompt, model-request, permission, and tool pre/post hooks.
- [x] Session-event plugin hooks.
- [x] Custom tools/commands/agents registration.
- [x] Plugin-provided providers.
- [x] Timeout/error isolation; disable switch.
- ~~Sandboxing~~ — cancelled: plugins remain trusted local Node code.
- [x] Tests: hook order, failure isolation, no access when feature disabled.

Acceptance: hooks cannot silently bypass permissions or escape the workspace.

## Phase 9 — Progressive Skills, deep MCP, providers

- [x] `skill` tool: load `SKILL.md`, references/scripts on demand; supporting
      file list; per-skill permissions; autoinvoke flag.
- [x] HTTP skill catalogs (existing farm catalog endpoint).
- [x] MCP resources (`list/read`), prompts as commands, server instructions, per-tool permissions.
- ~~MCP elicitation/OAuth UI/timeouts~~ — cancelled: client manager lacks request context.
- [x] Provider transforms/models: custom/plugin OpenAI-compatible providers and model transforms.
- [x] Gate new desktop surfaces behind the companion/harness flag.
- [x] Tests: skill body loading, support files, MCP resource reads, OAuth
      failure, provider/model selection.

Acceptance: skills/MCP/providers are usable without loading everything into
every prompt.

## Phase 10 — Companion UI and polish

- [x] Diff viewer (desktop).
- [x] Permission approvals via the shared modal.
- [x] File/project browser.
- [x] Open-in-editor actions.
- [x] Open workspace folder action.
- [x] Long-running task notifications.
- [x] Offline queue (text messages).
- [x] Android share sheet and download notifications.
- ~~Background task status~~ — cancelled: notifications cover completion.
- [x] Deep-link pairing and connection diagnostics.
- [x] QR image generation and deep-link pairing.
- [x] Basic accessibility labels; themes/reduced motion already supported by the farm UI.
- ~~Full Playwright smoke suite~~ — cancelled: CI + tools/smoke.sh cover the build.

Acceptance: desktop/mobile clients feel native and never expose desktop-only
controls when the flag is off.

## Definition of done (every phase)

- Feature is gated by `desktop_agent` and covered by a negative test.
- Tool/harness contracts are documented in `CONTRACT.md` and this file.
- No path outside the workspace; no secret in logs, UI, or snapshots.
- Farm, companion, and site README/docs updated if user-facing.
- Full tests: `python -m pytest tests`, `npm test`, Android
  `testReleaseUnitTest`, plus phase-specific Playwright checks.
- One branch, one PR, coordinator integration, no direct `main` pushes.

## Risks / decisions to settle during Phase 0

- Workspace root storage: desktop-only config vs farm-side encrypted metadata.
- Snapshot location: companion disk vs farm owner storage.
- Approval state: per user vs per workspace; how to revoke.
- Harness result size limits and streaming format.
- Plugin sandbox: local process vs restricted JS runtime.

## Status update — 2026-12-02

Implemented beyond the original phases:

- WebSocket harness channel with HTTP fallback and event push.
- Per-chat harness/workspace save and restore.
- Companion workspace defaulting to home, plus connected-state workspace menu.
- Farm-managed OpenCode-style plugins with local npm install, SDK/plugin shims,
  commands, session IDs, core events, toasts, tool hooks, and worktree events.
- Per-key plugin grants and plugin catalog compatibility filters.
- Companion workspace artifacts in the Artifacts tab with batch delete/ZIP.
- Android resume refresh and safer first-message persistence.
- Ollama Cloud keys/models/context scoped per access-key identity.
- Assistant formatting/ask-user/tool-loop/streaming and chat/artifact selection
  UX updates.
