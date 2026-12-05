# Chief of Staff — deterministic oversight for the Harness swarm

The Chief of Staff is the principal's single point of contact for the agent
swarm. It keeps an operating picture across every board, raises escalations,
records standing directives, and consolidates memory. The board scheduler still
owns capacity-aware dispatch; the chief owns oversight and continuity.

There is **no language model on the tick path** — the chief reads the board,
agents, notifications, and memory with fixed rules, so it stays cheap and
predictable. The main chat remains the surface where a model turns the picture
into a plan.

## Surfaces

| Surface | What |
|---|---|
| Tool `chief_status` (main chat only) | Operating picture: cards by status, blocked/failed/stalled items, running agents, memory health, standing orders. |
| Tool `chief_directive` (main chat only) | Record a principal directive as a private decision + standing order. |
| `GET /api/assistant/chief` | The same picture as JSON. |
| `POST /api/assistant/chief/directive` | `{text,title}` → private directive + standing order. |
| Agents toolbar → Chief button | Renders the picture and lets the principal record a directive. |
| Background tick (`assistant_chief.start()`) | Every 60 s: reclaim stale leases, escalate, consolidate. |

Sub-agents never receive the chief tools.

## Operating picture

`status(owner)` is a pure read across all of the owner's boards:

- `counts` — cards by status.
- `attention` — `blocked`/`failed` cards, and `in_progress` cards whose
  heartbeat is older than `FARM_CHIEF_STALE_SECONDS` (default 900 s).
- `agents` — sub-agent statuses, with running/failed counts.
- `memory` — `memory_brain.stats()` (active, episodes, superseded).
- `core` — the private core blocks (charter, human, open loops, watchlist,
  standing orders).
- `notifications` — unread/通知 count for the owner.

`render(owner)` turns it into a compact text brief for the chat/model.

## Directives and privacy

`directive(owner, text, title)`:

1. Writes a `decision` at scope `private:<owner>` (`origin=owner`,
   `session=interactive`, importance 9) — durable and promotable.
2. Appends a bounded line to the `standing_orders` core block (hard limit;
   oldest lines are dropped to make room, never a silent memory drop).
3. Returns an acknowledgement with the record id.

Directives are **never** written into `board:` or `run:` scopes, so workers do
not inherit the principal's private standing guidance.

## Tick and escalation

Every tick, for each owner with auto-dispatch enabled (plus
`FARM_CHIEF_OWNERS`):

1. `assistant_board.reclaim_stale(owner)`.
2. For each attention item, add one notification
   (`name="chief"`, `status="attention"`, `outcome=<status>`, `job_id=<card>`)
   at most once per `FARM_CHIEF_NOTIFY_COOLDOWN` (default 6 h). Dedupe state is
   a small JSON file under the owner's private memory dir.
3. Consolidate memory at most once per `FARM_CHIEF_CONSOLIDATE_SECONDS`
   (default 1 h).

The tick is synchronous board/file work run in a worker thread; a failing tick
never stops the loop.

## Configuration

| Env | Default | Meaning |
|---|---|---|
| `FARM_CHIEF_ENABLED` | `1` | Start the background tick. |
| `FARM_CHIEF_TICK_SECONDS` | `60` | Loop interval. |
| `FARM_CHIEF_STALE_SECONDS` | `900` | Heartbeat age that counts as stalled. |
| `FARM_CHIEF_NOTIFY_COOLDOWN` | `21600` | Re-notify window per card+status. |
| `FARM_CHIEF_CONSOLIDATE_SECONDS` | `3600` | Memory consolidation cadence. |
| `FARM_CHIEF_OWNERS` | — | Extra owners to watch (comma-separated). |

## Role

`agents/team/chief-of-staff.md` is the prompt for running the chief as a
Harness role. It has `edit: deny` and delegates execution to the board. The
runtime tools above work without choosing that role — the chief layer is
always available to the main chat.

## Now implemented

- **LLM review lane.** `review(owner)` runs a budgeted model call on a cadence
  (`FARM_CHIEF_REVIEW_SECONDS`, default 6 h) or on demand when there is
  attention or a pending decision. Its plan goes to the notification inbox and
  the private memory. No-op when there is nothing to review or no key.
- **Token ledger + gate.** `assistant_budget` records chat, agent, and review
  tokens per owner/day. `assistant_agents._run` refuses a spawn when the daily
  cap is exceeded; `brain_budget` / `POST /api/assistant/budget` set it.
- **Auto-retry.** A blocked card with attempts remaining is requeued once per
  cooldown, so the swarm keeps moving without the principal.
- **Automatic learning scan.** The tick (and an hourly background sweep over
  Assistant owners) stages skill candidates from successful episodes; the
  principal only reviews/promotes them.
- **Decision queue.** `assistant_decisions` stores async questions with options,
  a TTL, and an optional default. The Chief panel and
  `/api/assistant/decisions` list/answer them; `tick` expires them and applies
  the owner-authorised default (or records a hold).

## Remaining

- Behavioural evaluation of learned skills (the learning gate is structural).
- Per-model budget refinement; the current ledger is per owner/day.

## See also

- `docs/memory-brain.md` — memory tiers, provenance, scopes
- `docs/kanban-board.md` — the board and auto-dispatch
- `docs/assistant.md` — the chat surface and sub-agents
