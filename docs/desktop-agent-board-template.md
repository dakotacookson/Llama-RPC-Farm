# Desktop-agent phase board template

Copy this into `runs/desktop-agent-<phase>/` when starting a phase.

- `CONTRACT.md` — frozen endpoints, tool schemas, harness job shapes, data keys,
  and test commands.
- `BOARD.md` — coordinator status, tasks, blockers, decisions.
- `events.jsonl` — append-only `plan`/`progress`/`blocked`/`done` events.
- `file-locks.md` — owner per file; one owner at a time.
- `decisions.md` — accepted/rejected interface or design changes.

Rules: claim files before editing, propose contract changes before coding,
never push `main`, and hand off at phase boundaries with tests green.
