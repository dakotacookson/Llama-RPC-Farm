# SPEC-STANDALONE-ROUTE-PARITY-001

**Parent:** SPEC-COMPANION-STANDALONE-MODE-001
**Branch:** `feat/companion-standalone-mode`
**Purpose:** Every Harness button, route, and API path must either work locally
or be explicitly absent from standalone. Anything that works locally must sync
to the farm when paired, without making the user manage online/offline.

## Audit command

```
python scripts/audit_standalone_routes.py
python scripts/audit_standalone_routes.py --json
```

It extracts every `/api/...` path referenced by the GUI and classifies it
against `standalone.CAPABILITIES`.

## Policy

1. **Standalone-critical surfaces must have a local implementation.**
2. **Farm-only surfaces must be hidden in standalone**, not shown and then 404.
3. **A local surface writes to the same domain model that syncs to the farm.**
4. **A paired standalone profile is the offline copy of the farm user.** Local
   edits go into the outbox; farm changes pull down; newest timestamp wins with
   server tie-break. Vectors are rebuilt locally from synced source text.
5. **No button may call a farm-only route unguarded in standalone.**

## Local equivalents (must exist)

| Harness surface | Standalone route |
|---|---|
| auth / identity | `/api/auth/me`, local profile key |
| assistant chat | `/api/assistant/chat`, `/api/assistant/config` |
| chats / history | `/api/assistant/chats*` |
| todos | `/api/assistant/todos`, tools |
| board/cards | `/api/assistant/board*` / local board tools |
| agents | `/api/assistant/agents*` |
| automations | `/api/assistant/automations*` |
| memory brain | `/api/assistant/brain*` |
| memory collections | `/api/assistant/memory*` |
| skills/prompts/MCP | `/api/addons/skills*`, `/prompts*`, `/mcp*` |
| providers | `/api/assistant/providers*` |
| local settings | `/api/standalone/overview`, `/diagnostics`, `/catalogs` |
| local memory index | `/api/standalone/memory/index`, `/memory/reindex` |
| backups | `/api/standalone/backups*` |
| sync | `/api/standalone/sync*` |
| Qdrant | `/api/addons/qdrant*` |
| Obsidian | `/api/addons/graph/obsidian*` |
| model icons | `/api/models/icons` (explicit allow) |
| terminal/fs tools | assistant tool calls, not `/api/terminal` |

## Intentionally farm-only (must be hidden)

| Capability | Routes | Standalone replacement |
|---|---|---|
| cluster | `/api/machines`, `/api/discover`, `/api/readiness`, `/api/groups`, `/api/rpc*` | none; local machine is implicit |
| serving | `/api/swap*`, `/api/stats*`, `/api/usage*` | local provider usage only |
| models | `/api/models*`, `/api/downloads*`, `/api/hf*`, `/api/scan`, `/api/tune*` | OpenAI-compatible provider settings |
| engines | `/api/install-llama-*`, `/api/tools/*` | none |
| tests | `/api/chat`, `/api/decision`, vision/audio/embedding test tabs | hidden |
| access | `/api/users`, `/api/views*`, `/api/setup*`, `/api/onboarding*`, `/api/auth/sso*` | local profile; no login |
| code_terminals | `/api/terminal*` (Open Terminal addon) | local assistant terminal tool |

## Sync domains

| Domain | Local store | Farm sync |
|---|---|---|
| chats/messages/segments | assistant store | yes |
| boards/cards/comments/attachments | board SQLite + blobs | yes (attachments by hash) |
| todos | master todos | yes |
| agents/messages/steps | agent store | yes |
| automations/runs | automation SQLite | yes, idempotent run keys |
| memory brain | files + FTS5 | yes |
| Obsidian notes | vault `Memory/<owner>` | yes |
| Qdrant documents | `rag_docs` SQLite | source text only; re-embed locally |
| skills/prompts/agents/providers | settings/store | yes, credentials via vault |
| artifacts | files | yes |
| catalogs | signed cache | versioned bundles / farm source |

## Known gaps to close

- Audit result currently contains many farm-only paths used by hidden tabs.
  Add an explicit `_isStandalone()` guard or capability check at each call site
  so no hidden-tab code can fire in standalone.
- `/api/assistant/agents?model=` was used by Models → context budget; standalone
  now skips it.
- `portable` installer extraction is broken; use the setup installer until fixed.
- Installer should show component progress instead of one-click silent work.

## Acceptance

- No 404 from a visible standalone control.
- Offline local edits sync up on reconnect.
- Farm edits pull down while offline edits are preserved by the documented
  conflict rule.
- Disconnecting from the farm leaves only provider-dependent features missing.
