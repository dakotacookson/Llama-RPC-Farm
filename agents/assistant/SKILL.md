---
name: assistant
description: Farm Chat Assistant — per-identity encrypted history/settings, the streaming native tool loop (Skills/MCP/Terminal/memory), preflight warm, document ingest, and the assistant UI tab. Load when changing assistant routes, the tool loop/prompt, encrypted store, settings persistence, feature gating, or ui/static/app.js assistant code.
area: farm-addons
files:
  - src/routes/assistant.py
  - src/assistant_history.py
  - src/assistant_chat.py
  - src/assistant_context.py
  - src/assistant_ingest.py
  - src/assistant_memory.py
  - src/farm_addons/manager.py
  - src/farm_addons/skills.py
  - src/farm_addons/terminal.py
  - src/farm_addons/ingest.py
  - src/farm_addons/memory_brain.py
  - src/assistant_chief.py
  - src/assistant_budget.py
  - src/assistant_decisions.py
  - src/assistant_learning.py
  - src/memory_eval.py
  - src/farm_addons/rag.py
  - config/assistant/
  - ui/static/app.js
  - docs/assistant.md
  - tests/test_assistant.py
  - tests/test_audio_input_format.py
---

# Assistant — per-user chat with native tools

## What it is

Mental model: `routes/assistant.py` is one per-identity chat streaming via
the farm gateway; history/settings live AES-GCM encrypted in
`config/assistant/<owner>.json`. A single native tool loop feeds the model
only the caller's selected Skills/MCP/Terminal/memory, and the system prompt
is rebuilt per request. UI: the `#tab-assistant` section of `app.js`.

## Ownership map

**Split rule (2026-12-29).** Only helpers that depend on nothing else in
`routes/assistant.py` and that no test patches live in the `assistant_*`
modules above. Tests monkeypatch ~43 names on `routes.assistant`; a function
that calls one of them must stay in `routes/assistant.py`, or the patch would
no longer reach it. Before moving more code out, check that it calls none of
those names (grep `setattr(A, "` in tests). Line numbers below predate the split.

| File | Owns |
|---|---|
| `src/routes/assistant.py` | encrypted store, identity/collection, chat CRUD, settings, `/chat` SSE wrapper + tool loop, warm, ingest, memory mgmt, doc context, decision |
| `src/assistant_history.py` / `assistant_chat.py` / `assistant_context.py` / `assistant_ingest.py` / `assistant_memory.py` | leaf helpers split out of `routes/assistant.py` (2026-12-29): identity/history, chat/streaming, capability context, ingest, memory mgmt. They never import `routes.assistant`; it re-exports every name, so `routes.assistant.X` still resolves. |
| `src/farm_addons/manager.py` | MCP connections used by the `mcp__<ns>__<tool>` dispatch |
| `src/farm_addons/terminal.py` | `run_terminal` execution + artifacts |
| `src/farm_addons/ingest.py` | document embed/chunk/upsert (chunk caps, dim guard) |
| `config/assistant/<owner>.json` | encrypted per-user store (0600, git-ignored) |
| `ui/static/app.js` | `loadAssistant`, `_asst*` helpers, SSE reader, settings flush |

Single sources of truth: `_owner(request)` (store identity), `_read_store`/
`_write_store` (persistence), `_dynamic_system_prompt`, `_assistant_tool_specs`.

## Invariants & traps

- **Per-identity AES-GCM store.** `_owner` = `sha256("assistant:"+key)[:16]`
  (`assistant.py:85-91`). `_encryption_key` is HKDF-SHA256 over the caller's
  key + owner salt/info (`assistant.py:170-175`); `_write_store` writes a
  `{v,nonce,ct}` envelope at 0600 atomically (`assistant.py:272-289`);
  `_read_store` decrypts or migrates legacy plaintext in place
  (`assistant.py:243-267`). Never add an admin cross-read path or persist
  the key.
- **`settingsReady` must gate every flush.** `_asstDoSaveSettings` returns
  early until the initial GET is applied; otherwise a pagehide flush
  overwrites model/tool prefs (`ui/static/app.js:18015-18045`). Do not call
  the settings POST during boot before `settingsReady = true`.
- **Feature flag gates the whole router.** `router` depends on
  `_require_enabled()` → `features.assistant_enabled()`; off returns 404
  (`assistant.py:43-50`, `features.py` `assistant_enabled`). Code default is
  on; settings `features.assistant` / `FARM_ASSISTANT_ENABLED` can disable.
- **One native tool loop, streaming.** `_assistant_tool_chat` runs at most 6
  rounds, forwards content deltas live, accumulates tool calls separately,
  then executes and continues (`assistant.py:1278-1490`). Do not buffer
  content or add a second loop.
- **Emit `: connected` and keepalives before slow work.** Both the outer
  `/chat` wrapper and the tool stream yield `: connected` then
  `: keepalive` every 10s while preparing (`assistant.py:1650-1665`,
  `:2062-2095`). Buffering the preamble caused browser `NetworkError`.
  Flush the final SSE buffer after `reader.read()` ends.
- **Dynamic prompt rebuilt per request.** `_dynamic_system_prompt` is built
  from `_context(request)` + the selected arrays; never cache it across
  selection changes (`assistant.py:1059-1099`, `:1516-1529`). Only selected
  Skills/MCP and available tools are described.
- **Tool scope is enforced before dispatch.** `_assistant_tool_specs` skips
  unselected MCP namespaces, disconnected connections, and tools denied by
  `scoping.tool_allowed`; terminal/memory tools only when enabled
  (`assistant.py:1204-1250`).
- **Warm before work, with 7200s cold-load timeouts.** The UI calls
  `POST /api/assistant/warm` for every needed model before
  audio/ingest/recall/chat (`app.js:17503`); warm and the tool loop use
  `read=7200.0` (`assistant.py:926`, `:1291`, `:881-965`); embed read
  defaults 7200s (`ingest.py:104-115`). Do not lower these.
- **Reasoning is persisted, display-only.** `_clean_messages` keeps
  `reasoning` (capped) (`assistant.py:177-190`); it is never re-sent as
  assistant context. UI renders it collapsed.
- **Doc context is injected once** as a hidden `[farm-doc-context]` system
  message; later turns reuse it (`assistant.py:686-711`). Memory is
  tool-driven: `search_memory`/`save_memory` only when a collection +
  embedding model are selected, no auto-recall (`assistant.py:1148-1170`).
- **Ingest limits & content-free log.** 8 MiB/doc, 2M chars, 2000 chunks
  (`assistant.py:78-80`, `ingest.py:299-306`); extraction prefers MarkItDown
  with fallbacks (`assistant.py:1994-2048`). `config/assistant/assistant.log`
  (0600, 2 MB × 2) records events, never prompt/reply text
  (`assistant.py:50-74`).
- **Terminal auto-installs** on first tool use via `_ensure_terminal_sync`
  (`assistant.py:1171-1183`); keyless console uses a 0600 install-local
  `.secret` (`assistant.py:150-168`).
- **Memory brain (file-first, gated).** `src/farm_addons/memory_brain.py` is
  the system of record: curated `core/*.md` blocks (hard char limits,
  pre-image history), append-only `episodes/*.jsonl`, a derived rebuildable
  SQLite FTS index. Structural promotion gate: only `origin in {owner,agent}`
  **and** `session == interactive` may promote `fact`/`preference`/`decision`;
  `run`/`cron`/`heartbeat` and `untrusted`/`system` are episode-only. The main
  chat searches `private+org`; sub-agents search `org+team` and never get
  `save_memory`. Redaction is at the write boundary. See `docs/memory-brain.md`.
- **Chief of Staff.** `src/assistant_chief.py` is deterministic oversight: `status`/`render` across all boards, private `directive` (decision + bounded `standing_orders`), and a tick that reclaims stale leases, raises deduped notifications, and consolidates memory. Main-chat tools only. No model call on the tick path. See `docs/chief-of-staff.md`.
- **Memory scopes.** `access_keys.<key>.memory_scopes` (exact or `prefix:*`) rides into `_assistant_tool_specs` as `allowed_scopes`; `_scope_allowed` filters retrieval and gates `save_memory`. Default-deny.
- **Budget + decisions + learning.** `assistant_budget` is a per-owner/day token ledger; `assistant_agents._run` refuses over-budget spawns and `_finish` records usage (0 cap = unlimited). `assistant_decisions` is the async decision queue (TTL/default; defaults are owner-authorised). `assistant_learning` stages skills from successful episodes and promotes only through a structural gate. Deep recall scans raw episodes when the index misses. See `docs/memory-brain.md` and `docs/chief-of-staff.md`.
- **Context compaction is two-tier.** `_compaction_split`/`_assemble_compacted`
  keep the newest turns; `_compact_with_summary` summarizes the dropped prefix
  with the active model into a rolling summary persisted on the chat
  (`summary`, `summary_upto`, `summary_anchor`). Settings `context_compaction`
  = `summarize` (default) or `truncate`; any summarizer error/timeout/empty
  reply falls back to the deterministic `[context compacted]` marker. Never
  mutate stored messages; the summary is context-only. `_normalize_store` must
  preserve the summary fields or they vanish on read.
- **Inter-agent bus.** `assistant_agents.send_message`/`drain_messages`/
  `drain_orchestrator` back `message_agents`/`read_agent_messages` (kind
  `agent_bus`). Scope = run id / parent chat; delivered at round boundaries,
  never mid-stream, no self-echo; cross-run targets rejected. Sub-agents get
  messaging but never `spawn_agents`.
- **Final review agent.** A completed board card that changed files
  (`_agent_changed_files`: write/edit/patch/commit/worktree steps or card
  `files`) gets a `code-reviewer` agent bound via `review_card_id`; its
  `board_verdict` (kind `board_verdict`) applies `assistant_board.apply_verdict`
  — PASS lands (`done`), FAIL blocks. Reviewer gets only the verdict tool plus
  normal tools; never route it through `_run_board_card_agent` (would recurse).
  `_run_review_agent` fails closed if the reviewer returns no verdict.

## Recipes

### Add a native tool
1. Define the JSON spec near `_TERMINAL_TOOL`/`_MEMORY_TOOL`
   (`assistant.py:1102-1170`).
2. Add it to `_assistant_tool_specs` with a `dispatch` entry
   (`assistant.py:1204-1250`).
3. Handle the `kind` in the tool loop (`assistant.py:~1400-1460`), emit a
   `tool_result` event, append a `role: tool` message.
4. Update `_dynamic_system_prompt` so the model knows when to use it, and
   gate it in `_context`/config.

### Change a setting, the stream, or per-user memory
1. Settings: add to `_SETTINGS_KEYS` + `_save_settings`
   (`assistant.py:126-133`, `:330-357`), then apply/collect in `app.js` with
   `settingsReady` gating.
2. Stream: edit both the inner tool stream and the outer `/chat` wrapper
   (keep `: connected`, 10s keepalives, `[DONE]`,
   `X-Accel-Buffering: no`) and the `app.js` SSE reader.
3. Memory: edit `_user_collection`/`memory_ensure`/`_granted`
   (`assistant.py:110-114`, `:2189-2290`); keep `_granted`.

## Persistence / config / secrets

- Store: `config/assistant/<owner>.json` (0600, AES-GCM envelope, git-ignored); keyless fallback at `config/assistant/.secret`.
- Settings keys: models, `collection`, `system_prompt`, `temperature`, `max_tokens`, `skills`, `mcp_servers`, `terminal`, `context_compact_percent` (`assistant.py:126-133`).
- History capped (400 messages / 100 chats, `assistant.py:80-81`); never write a key or plaintext conversation to disk, logs, or API output.

## Verify

```bash
.venv/bin/python -m py_compile src/routes/assistant.py \
  src/farm_addons/manager.py src/farm_addons/ingest.py
node --check ui/static/app.js
.venv/bin/python -m pytest tests/test_assistant.py \
  tests/test_audio_input_format.py
```

## Sync obligations

Update `docs/assistant.md` and `docs/api.md`; update `farmctl assistant` for
scriptable behavior; update the sibling `../llama-rpc-farm-site`. See
`AGENTS.md`.
