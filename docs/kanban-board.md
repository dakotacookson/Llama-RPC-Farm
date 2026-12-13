# Kanban Board & Sub-Agent Coordination — Design and Build Plan

This is the contract every parallel implementation must follow. Do not invent
different names. All server code is platform-independent Python; the web UI must
work on desktop and mobile; the TUI must build on Linux/macOS/Windows.

## Goals

1. Durable, owner-global Kanban **boards** (multiple, switchable, persistent
   across chats) with cards, columns, claims/leases/heartbeats, dependencies,
   priorities, evidence, an append-only activity log, and contract versioning.
2. An optional Kanban modal in the Harness (web + companion/mobile) with glowing
   active cards, blocked styling, epic/subtask nesting, and dynamic model
   assignment per card.
3. Loop protection and epic decomposition: an oversized, stalled, or repeatedly
   failing task becomes an epic with smaller subtasks, and agents are assigned
   to the subtasks until the epic completes. It must work for small and large
   models (deterministic fallback when the model cannot plan).
4. Dynamic per-card model assignment that honours the existing sub-agent slot
   capacity math. The same model may serve several agents only when it has spare
   slots.
5. User-gated and auth-gated everywhere; respects `bypass_permissions` (which
   only skips tool permission prompts, never owner isolation).
6. The existing sub-agent system works in tandem: `spawn_agents` can mirror tasks
   as cards, and cards dispatch through `assistant_agents`.

## Non-goals (this milestone)

External notification channels, worktree/merge trains, evals, external agent
protocols. Keep hooks for them but do not implement them.

## Data model — SQLite `assistant_board.sqlite`

Store under `farm_addons.config.config_dir()`, file `assistant_board.sqlite`.
Use `sqlite3`, `check_same_thread=False` guarded by a module `threading.RLock`,
`WAL`, `busy_timeout=5000`. All timestamps are epoch floats. All writes append an
activity row in the same transaction.

### `cards`
| column | type | notes |
|---|---|---|
| id | TEXT PK | uuid hex |
| owner | TEXT | required, indexed |
| chat_id | TEXT | default `""` |
| run_id | TEXT | default `""` |
| parent_id | TEXT | `""` for root; children point at epic |
| title | TEXT | required, <=300 |
| body | TEXT | <=20000 |
| status | TEXT | `backlog`, `ready`, `in_progress`, `review`, `done`, `blocked`, `cancelled` |
| priority | INTEGER | 0 low, 1 normal, 2 high, 3 urgent |
| order_idx | REAL | stable ordering |
| assignee_agent_id | TEXT | `""` when unassigned |
| assignee_model | TEXT | `""` = inherit chat model |
| depends_on | TEXT | JSON list of card ids |
| files | TEXT | JSON list of strings |
| attempts | INTEGER | default 0 |
| max_attempts | INTEGER | default 3 |
| lease_until | REAL | 0 = none |
| heartbeat_at | REAL | 0 = none |
| evidence | TEXT | JSON (summary/files/tests/proof) |
| error | TEXT | last failure, <=2000 |
| created_by_type | TEXT | `user`, `agent`, `system` |
| created_by | TEXT | name or id |
| updated_by | TEXT | name or id |
| seq | INTEGER | per-owner monotonic |
| decomposition_depth | INTEGER | 0 root |
| created_at | REAL | |
| updated_at | REAL | |

Indexes: `(owner, chat_id, status)`, `(owner, lease_until)`, `(owner, parent_id)`.

### `activity`
`id INTEGER PK AUTOINCREMENT, owner TEXT, ts REAL, actor_type TEXT,
actor_id TEXT, agent_id TEXT, run_id TEXT, card_id TEXT, action TEXT,
details TEXT (JSON), seq INTEGER`. Append-only; never update/delete except owner
purge.

### `boards`
`id TEXT PK, owner TEXT, name TEXT, created REAL, updated REAL`, indexed by
owner. A `default` / `Main` board is auto-created per owner. Card `chat_id`
stores the **board id** (no extra card column / migration). Deleting a board
deletes its cards, activity and meta; the default board cannot be deleted.
`meta(owner, chat_id='', key='current_board')` records the selected board.

### `meta`
`owner TEXT, chat_id TEXT, key TEXT, value TEXT, updated_at REAL`,
PK `(owner, chat_id, key)`. `chat_id` is the board id for board-scoped values.
Used for `contract`, `contract_version`, settings, and `current_board`
(stored with an empty `chat_id`).

## Status machine

- New card: `backlog` (or `ready` when explicitly created ready).
- `ready` = claimable. `backlog` must be moved to `ready` (UI/orchestrator) or
  auto-promoted when dependencies are satisfied if `auto_ready`.
- `claim`: atomic `UPDATE ... SET status='in_progress', assignee_agent_id=?,
  lease_until=now+TTL, heartbeat_at=now WHERE id=? AND owner=? AND status IN
  ('backlog','ready','blocked') AND (assignee_agent_id='' OR lease_until<now)`.
  If 0 rows → `BoardError("busy")`.
- `heartbeat`: update lease/heartbeat only if assignee matches (or empty).
- `release`: clear assignee/lease, status `ready` (or `backlog`), activity.
- `complete`: status `done` (or `review` when `review_required`), evidence JSON,
  clear assignee; then dependency propagation and epic completion.
- `fail`: increment attempts, set error, clear assignee; if attempts >=
  max_attempts or decomposition triggers → `blocked` and decompose; else `ready`.
- Dependency propagation: after any card becomes `done`, cards whose
  `depends_on` are all `done` and status is `backlog` become `ready`.
- Epic completion: when every child of a parent is `done` → parent `done`
  (activity `epic_done`). If any child is `blocked` past attempts → parent
  `blocked` (activity `epic_blocked`).
- `reclaim_stale(owner)`: `in_progress` with `lease_until < now` → release +
  activity `lease_expired`; optionally requeue.

## Claims / leases

- Default lease TTL 300s, heartbeat window 120s. New boards start with
  `auto_dispatch=true` (Auto On) by default. Config via `meta` settings:
  `lease_ttl`, `heartbeat_window`, `max_attempts`, `max_depth`, `max_children`,
  `max_tool_rounds`, `max_identical_steps`.
- A card may be re-claimed after lease expiry. Only the current assignee may
  heartbeat/complete/fail; the service enforces owner + assignee.

## Decomposition and loop protection

### Triggers (`should_decompose`)
Return a reason string or `None`:
- attempts >= max_attempts;
- `loop_detected` (see below);
- tool rounds >= max_tool_rounds;
- repeated identical tool steps >= max_identical_steps;
- body/title size >= `size_threshold` (default 6000 chars) and depth < max_depth;
- explicit `agent_requested` / user request.

### Behaviour
- Default mode converts the original card into an **epic**: keep id/title/body,
  set `status='in_progress'` (or `blocked` if a child is blocked), clear
  assignee/lease, `decomposition_depth += 1`, append activity `decomposed`.
  Optional `delete_original=true` deletes the original after creating children
  (not default).
- Children: `parent_id = epic.id`, status `ready`, `decomposition_depth =
  epic.depth + 1`, `depends_on` either `[]` (parallel, default) or chained
  sequentially when `mode='sequential'`.
- Enforce `max_depth` (default 3) and `max_children` (default 12); on breach,
  fail the card with `decomposition_limit` and do not create children.
- Never decompose an epic that already has children; instead fail/block it.
- LLM-assisted planning is optional. `decompose_card(..., subtasks=[...])`
  accepts planner output. When absent or invalid, use deterministic fallback:
  split the body by markdown headings / numbered bullets / paragraphs into
  2–8 chunks; title each `Part N: <first line>`; if the body is empty, create
  tasks from the title. The fallback must work with no model.
- Activity actions: `decomposed`, `epic_created`, `child_created`,
  `epic_done`, `epic_blocked`, `loop_detected`, `decomposition_limit`.

### Loop detection (runner side)
Track consecutive identical `(tool_name, sha1(json.dumps(args, sort_keys=True)))`
pairs. If the same pair repeats more than `max_identical_steps` (default 6) or
tool rounds exceed `max_tool_rounds` (default 40), abort the agent turn with
`loop_detected` / `tool_round_limit` and call `fail_card`.

## Model assignment and capacity

- `assignee_model` per card; `""` means inherit the chat model.
- `available_models(owner)` returns each model with:
  `capacity = assistant_agents.subagent_capacity(model)`,
  `active = assistant_agents.active_count_for_model(owner, model)` (add this
  helper if missing), `spare = max(0, capacity - active)`.
- Dispatch only when `spare > 0`; the same model may serve multiple cards only
  while `spare > 0`. One slot is already reserved for chat by the existing math.
- If no slot: card stays `ready`, activity `waiting_for_slot`, and the UI shows
  capacity. A later dispatch/auto loop retries.

## Auth and gating

- Every endpoint uses the existing farm auth (default-deny middleware) and is
  owner-scoped via the same `_owner(request)` logic. Never trust a client-supplied
  owner. No cross-owner reads/writes.
- `bypass_permissions` only suppresses interactive tool permission prompts for the
  owner; it does not change board ownership, model grants, or auth. Board actions
  by agents validate that the agent belongs to the owner and holds the card.
- Redact secrets in board text/evidence/activity using the repo's existing
  redaction helper if available; otherwise mask `sk-...`, `hf_...`, `Bearer ...`,
  and `password=`/`token=` values.

## Module contract — `src/assistant_board.py`

Pure service, no FastAPI imports. Public API (exact names):

```python
class BoardError(Exception):
    def __init__(self, code: str, message: str = ""): ...

def init_db() -> None: ...
def create_card(owner, chat_id, title, body="", *, priority=1, model="",
                depends_on=None, parent_id="", files=None, status="backlog",
                created_by_type="user", created_by="", run_id="") -> dict
def get_card(owner, card_id) -> dict
def get_board(owner, chat_id="", include_activity=50) -> dict
    # -> {"cards":[...], "activity":[...], "meta":{...}, "settings":{...}}
def update_card(owner, card_id, *, title=None, body=None, status=None,
                priority=None, model=None, depends_on=None, parent_id=None,
                order_idx=None, updated_by="") -> dict
def delete_card(owner, card_id, *, updated_by="") -> bool
def claim_card(owner, card_id, agent_id="", ttl=None) -> dict
def heartbeat(owner, card_id, agent_id="") -> dict
def release_card(owner, card_id, agent_id="", reason="") -> dict
def complete_card(owner, card_id, agent_id="", summary="", evidence=None,
                  files=None, review_required=False) -> dict
def fail_card(owner, card_id, agent_id="", error="",
              decompose=True) -> dict
def retry_card(owner, card_id, updated_by="") -> dict
def dispatch_card(owner, card_id, model="", agent_id="") -> dict
def decompose_card(owner, card_id, subtasks=None, mode="parallel",
                   model="", delete_original=False) -> dict
def list_activity(owner, chat_id="", since=0, limit=100) -> list
def set_contract(owner, chat_id, text) -> dict
def get_contract(owner, chat_id) -> dict
def set_setting(owner, chat_id, key, value) -> None
def reclaim_stale(owner) -> list
def stats(owner, card_id) -> dict
def redact(text) -> str
def children(owner, parent_id) -> list
def set_dispatcher(fn) -> None
def set_capacity_fn(fn) -> None
```

`dispatch_card` must: enforce deps (all `depends_on` done), enforce spare
capacity via the capacity function, call the registered dispatcher
`fn(card, model, owner, chat_id)` which returns an agent id (or raises
`BoardError("no_capacity")`), then mark the card claimed by that agent. The
dispatcher is registered by `routes/assistant.py`; the module must not import
routes.

## Module contract — `src/assistant_board_decompose.py`

Pure helpers, no DB imports:

```python
@dataclass
class DecomposeConfig:
    max_attempts: int = 3
    max_depth: int = 3
    max_children: int = 12
    max_tool_rounds: int = 40
    max_identical_steps: int = 6
    size_threshold: int = 6000

def should_decompose(card: dict, stats: dict, cfg: DecomposeConfig) -> str | None
def fallback_subtasks(card: dict, n: int = 0) -> list[dict]
    # each {"title": str, "body": str, "model": "", "depends_on": []}
def validate_subtasks(subtasks, cfg) -> list[dict]
def detect_loop(steps: list[tuple[str, str]], cfg) -> str | None
def chain_sequential(subtasks) -> list[dict]
```

## API — `src/routes/assistant_board.py`

`APIRouter(dependencies=[Depends(_require_enabled)])` with the same owner
helpers. Prefix `/api/assistant/board`.

| Method | Path | Body/query |
|---|---|---|
| GET | `/` | `chat_id` |
| POST | `/cards` | `{chat_id,title,body,priority,model,depends_on,parent_id,files,status,run_id}` |
| PATCH | `/cards/{id}` | any of title/body/status/priority/model/depends_on/parent_id/order_idx |
| DELETE | `/cards/{id}` | |
| POST | `/cards/{id}/claim` | `{agent_id}` |
| POST | `/cards/{id}/heartbeat` | `{agent_id}` |
| POST | `/cards/{id}/release` | `{agent_id,reason}` |
| POST | `/cards/{id}/complete` | `{agent_id,summary,evidence,files}` |
| POST | `/cards/{id}/fail` | `{agent_id,error}` |
| POST | `/cards/{id}/retry` | |
| POST | `/cards/{id}/dispatch` | `{model,agent_id}` |
| POST | `/cards/{id}/decompose` | `{subtasks,mode,delete_original}` |
| GET | `/activity` | `chat_id,since,limit` |
| GET | `/models` | `chat_id` |
| GET | `/contract` | `chat_id` |
| POST | `/contract` | `{chat_id,text}` |
| GET | `/stream` | `chat_id` (SSE; emits `board` events; optional) |

Responses: `{ok: true, ...}` or `{ok:false, error:{code,message}}` with proper
HTTP status (400/404/409). Publish `assistant_events.publish(owner,
{"type":"board","chat_id":chat_id,"card_id":...})` after every mutation so web and
TUI can refresh. Do not import `routes.assistant` at module import time; use a
lazy import inside functions if needed.

## Integration — `src/routes/assistant.py`

One agent owns this file. Add:

1. `assistant_board.set_dispatcher(_board_dispatch_card)` at import/startup,
   after `set_persister`.
2. `_board_dispatch_card(card, model, owner, chat_id)`:
   - Build a synthetic `ChatIn` with one user message containing the card title,
     body, and "You are completing board card <id>. Return a concise report.";
     inherit system prompt, skills, MCP, terminal, collection from settings.
   - Create an agent via `assistant_agents.create(..., parent_chat=chat_id)` with
     `board_card_id`; spawn a runner `_run_board_card_agent` that:
       - enforces loop/round limits,
       - heartbeats the card while running,
       - on success calls `assistant_board.complete_card(... summary=report)`,
       - on exception calls `assistant_board.fail_card(...)`,
       - returns the agent id immediately.
3. `spawn_agents` gains `track_on_board` (default false): when true, mirror each
   task as a card (status `ready`, per-task model) in addition to the existing
   spawn, and include card ids in the tool result. Existing behaviour must not
   change when the flag is absent.
4. Orchestrator tools (add only if they do not break existing tests):
   `board_list`, `board_create`, `board_dispatch_ready`. Keep prompts accurate.
5. Publish board SSE events (see API).

## Web UI — `ui/static/board.js` + appended CSS + one script tag

- Load `board.js` after `app.js` in `index.html` with `?v={{ asset_v }}`.
- Inject a **Board** button into the Harness header (and/or side panel) without
  editing `app.js`; open a modal overlay.
- Columns: Backlog, Ready, In Progress, Review, Done, Blocked. Cards show title,
  priority, model chip, assignee agent, attempts, epic/subtask badge, dependency
  count, and age.
- Glowing active cards (in-progress with recent heartbeat) via CSS keyframes;
  blocked cards dashed/amber; review purple; done muted with a check.
- Card menu: dispatch/claim, assign model (dropdown showing spare capacity),
  move status, retry, decompose, delete, details (activity/evidence/dependencies).
- Epic view: expandable children, progress bar, decompose button.
- Activity feed panel.
- Poll every 2.5s while the modal is open; refresh after every action; handle
  `board` SSE if present. Escape closes; focus trap; ARIA labels.
- Responsive: horizontal column scroll on phones, full-screen modal, 44px touch
  targets, theme variables only. No inline event handlers that break CSP.
- Respect `bypass_permissions` display only; never bypass auth.

## TUI — `tui/internal/api/board.go`, `tui/internal/ui/board.go`

- API client methods for the board endpoints.
- `/board` opens a compact Kanban modal (columns as sections or a grid), with:
  assign model (picker showing spare capacity), dispatch, retry, decompose,
  move status, delete, refresh. `/board close`.
- Handle `board` events from the existing settings stream to refresh when open.
- Keep changes additive; `go test ./...` must pass; cross-platform.

## File ownership for parallel work

| Owner | Files |
|---|---|
| Backend core | `src/assistant_board.py`, `tests/test_assistant_board.py` |
| API | `src/routes/assistant_board.py`, `src/app.py` (router include only), `tests/test_assistant_board_api.py` |
| Decompose | `src/assistant_board_decompose.py`, `tests/test_assistant_board_decompose.py` |
| Web | `ui/static/board.js`, `ui/static/style.css` (append), `ui/templates/index.html` (script tag only) |
| TUI | `tui/internal/api/board.go`, `tui/internal/ui/board.go`, minimal edits to `model.go`/`main.go`, tests |
| Integration | `src/routes/assistant.py` only, `tests/test_assistant_board_integration.py` |

No agent edits another agent's files. Do not commit; the integrator commits.

## Tests required

- Core: CRUD, owner isolation, claim atomicity/busy, lease expiry/reclaim,
  heartbeat, dependency propagation, epic completion, decomposition limits,
  activity append, redaction, retry/fail.
- Decompose: triggers, fallback tasks, sequential chaining, loop detection.
- API: auth/owner isolation, happy paths, conflict codes, SSE publish.
- Integration: dispatcher registration, card completion updates card, loop abort.
- Web: `node --check ui/static/board.js`; no undefined globals.
- TUI: `go test ./...`.

## Cross-platform

- Server: Python/SQLite, OS-independent.
- Web: vanilla JS/CSS, desktop + mobile.
- TUI: pure Go, builds on linux/darwin/windows.
- Companion/mobile inherit the web modal; no native changes.


## Implementation notes (shipped)

- **Cards and contracts are authored by the Harness, not the user.** The web
  Board modal has no "new card" or contract editor; a user who tries
  `POST /api/assistant/board/cards` or `/contract` gets 405. The main chat owns
  the create/set tools:
  `board_list_boards`, `board_new`, `board_create` (optional `contract`),
  `board_contract`, `board_list`, `board_update`, `board_dispatch`,
  `board_decompose`, `board_retry`, `board_land`. The main chat lists boards
  and creates one when no existing board fits; sub-agents do not get these
  tools unless their agent file grants them. Board tools are opt-in for
  sub-agents: add `capabilities: [kanban]` (or `capabilities:` with
  `kanban: true` on an indented line) to the agent file's frontmatter, or
  turn on the agent's **Kanban (sub-agent)** chip in Farm Addons. Order:
  defaults, then the agent file, then groups, then per-agent overrides.
- **Automatic dispatcher.** A farm-process scheduler ticks every 5 s. When a
  board has `auto_dispatch` on and the owner has a recently authenticated board
  dispatcher (registered by any board API call, 1 h TTL), it reclaims stale
  leases and scans all ready cards. It starts as many as each model's spare
  sub-agent slots allow (e.g. 2 sub-agent slots => at most 2 in-progress cards
  for that model; the main chat slot is never used). There is no fixed
  four-card cap. Dependency-gated cards stay `backlog`/`ready` until every
  prerequisite is `done`; the scheduler, claim, update, retry, and lease-reclaim
  paths all re-check dependencies. No auth is stored on disk; cards wait when no
  recent client has authenticated. **Startup recovery:** the scheduler resets
  cards left `in_progress` by the previous process back to `ready` (no old agent
  can still hold a lease) and rebuilds each owner's dispatcher from the stored
  access keys, so Auto On boards resume without anyone opening the UI. The
  automation scheduler starts in the same app startup and runs due jobs.
- **Built-in alerts.** Card completion/failure is written to the farm's
  notification inbox (`assistant_notifications`) and published on the settings
  stream, so it appears in the Harness bell and the companion apps. No external
  webhook configuration is exposed yet. Alerts are best-effort and never block
  the run.
- **Review + landing.** With `review_required`, completion moves a card to
  `review`; `board_land` (Harness tool) approves it to `done`. `worktree_isolation`
  tells the card agent to use a dedicated worktree and report its branch/files.
  A full git merge-train is still a follow-up (the desktop companion owns
  worktree/git execution).
- **Final review agent (verdict final).** When a completed card changed files
  (explicit `write`/`edit`/`patch`/commit/worktree tool use, or card-declared
  `files`), the farm moves it to `review` and spawns a **code-reviewer** agent
  bound to that card. The reviewer inspects the actual change
  (`git_status`/`git_diff` or the changed files), then calls `board_verdict`
  exactly once: **pass** lands the card (`done`, dependencies propagate) with
  no human click; **fail** moves it to `blocked` with findings, and
  `board_retry` clears the review and re-queues it. Read-only/planning cards
  skip review. The verdict, findings, reviewer id, and any captured diff are
  stored on the card and shown in the board detail.
- **Multiple boards, persistent.** Boards survive chat switches and restarts.
  The Board header opens a picker to choose/create/rename boards and to
  **Close board**: closing any board (including Main/default) fully deletes the
  board and all of its cards, activity, contract and settings. When the last
  board is closed the owner enters an explicit **no-board state** (the picker
  offers Create board; nothing is auto-recreated). The selection persists
  (`/boards/{id}/select`, UI `lrf-board-id`). Settings, auto-dispatch, and the
  contract are scoped **per board**. Cards belong to one board; the board
  API/UI/tools default to the selected board, and `board_list` can pass
  `board_id:"all"` for a cross-board view. Access is owner/auth-gated exactly
  like the rest of the Harness.
- **Boards.** Users create/rename/delete boards in the UI; the main chat can
  list/create boards through `board_list_boards`/`board_new` when no suitable
  board exists. Cards and contracts are still authored only by the Harness. The
  API exposes boards
  (`GET/POST /boards`, `PATCH/DELETE /boards/{id}`,
  `POST /boards/{id}/select`, `POST /boards/{id}/close` where close fully
  deletes the board); card-creation endpoints remain 405.
- **Integrated location.** The board is not a toolbar button: open **Harness →
  Agents → Board** (a segmented Agents/Board switch inside the Agents side tab).
  The board fills the main Harness area; Close returns to chat.
- **Audit viewer.** Web Board → Activity shows the selected board's activity
  feed; each card's Details shows its activity, evidence, subtasks. TUI:
  `A` toggles the activity feed, `a` toggles auto-dispatch, `m` opens the model
  picker with spare capacity, `L` lands a card in review.
- **Evals/tests.** `tests/test_assistant_board.py` (store/claims/decompose),
  `tests/test_assistant_board_api.py` (HTTP), and
  `tests/test_assistant_board_tools.py` (main-chat tools, scheduler, notifier)
  cover the lifecycle.

## Loop detection (models and agents)

- Limits come from settings: `max_tool_rounds` (default 40, clamped 1–500) and
  `max_identical_steps` (default 6, clamped 1–50). Card agents inherit both from
  the board settings for their chat.
- **Main chat:** a repeated identical tool call (four consecutively, or more
  than `max_identical_steps` in the turn, including alternating loops) or the
  round budget pauses the run and asks the user what to do, instead of looping
  forever.
- **Sub-agents / card agents:** the same repetition or round budget raises
  `loop_detected` / `tool_round_limit`; the card runner marks the card failed,
  which triggers decomposition into smaller subtasks (subject to depth limits).
- The decompose helper also exposes `detect_loop()` for tests and future
  callers, and every card records attempts/error so repeated failures become
  visible in the board instead of silent retries.


## Unified with the existing sub-agent system

- **One role catalog.** `Farm Addons → Agents` is the canonical list of agent
  roles (built-in team roles + custom roles). It drives both the Harness
  **Tools → Agents** list (`GET /api/assistant/agent-roles`) and the roles a
  Kanban card or `spawn_agents` can use. Adding, editing, or deleting a role in
  Farm Addons changes exactly that set; the Harness refreshes the list after a
  mutation. Agent *profiles* (`/api/assistant/agent-profiles`, including
  Build/Plan/Explore/Review) are a separate concept for the chat/desktop agent
  and are not the sub-agent role catalog.
- `spawn_agents` now mirrors every task to a board card by default (set
  `track_on_board:false` to opt out). Pass `agent` to use a developer team role:
  the same role is stored on the card (`agent_profile`), the Agents tab shows
  the role + card, and the Board shows the role badge. The agent runs through
  the same runner as card dispatch, so the Agents panel and the Board show the
  same work. Board agents are visible in the Agents tab even while you are in a
  different chat (they are not hidden by the chat/model filter), and their card
  shows role + short card id; agent cards expose
  `board_card_id`/`agent_profile`/`backend`.
- **Decision policy:** the main chat inspects scope/evidence and uses
  `spawn_agents` for 1-2 self-contained subtasks; for 3+ dependent steps,
  multiple areas, tests + security, or long-running work it uses `software_team`
  to stage the board. Ambiguous scope/priority is asked with `ask_user`;
  otherwise the assistant decides and proceeds.
- Card workers inherit the selected machine backend exactly like chat:
  `terminal_target` (`sandbox` | `farm` | `companion`) and the selected desktop
  harness determine whether terminal tools run in Open Terminal, Farm native, or
  the companion. `backend` is recorded on the agent.

## Automated lifecycle and self-healing

- The board UI no longer offers manual **Dispatch / Retry / Split / Land**.
  Those actions belong to the Harness tools, the auto-dispatch watcher, and
  user-made automations. The UI still allows **Details**, **Delete**, **Model**
  assignment (modal with spare capacity), and **drag-to-move** for organization.
- Card/sub-agent round budgets are **dynamic**: sized from the model's per-slot
  context and the task length (clamped 12–160), not a fixed 40-round default.
- On `tool_round_limit` or `loop_detected`, the card is **self-healed**: the chat
  model is asked to split it into 2–6 self-contained subtasks (choosing models
  with spare capacity), the original card becomes an epic, and the children are
  dispatched automatically within the decomposition depth limit. If the planner
  model is unavailable, a deterministic split is used. Bounded depth/children
  prevent infinite re-splitting; the failure is surfaced in the notification
  inbox when the limit is reached.
