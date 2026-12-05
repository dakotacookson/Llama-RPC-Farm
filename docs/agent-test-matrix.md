# Agent capability test matrix

Reusable checks for sub-agents, Kanban workers, automations, machines, skills,
cloud harnesses, and the ask-user flow.

## Run the API suite

```bash
cd /home/zazi/Llama-RPC-Farm
.venv/bin/python tests/agent_prompt_matrix.py
```

It uses `FARM_URL` (default `https://127.0.0.1:8199`) and `FARM_KEY` (falls back
to `/tmp/lrf_key.txt`). Results are written to
`/tmp/agent_prompt_matrix_results.json`; the process exits non-zero if a check
fails.

## Run the same prompts by hand (GUI / TUI)

The prompt list lives in `tests/agent_prompts.json`. For each backend in
`backends`, open the Harness (GUI) or TUI, run every prompt, and confirm the
`expect` items.

- GUI: Harness → Settings → Models/Cloud Harnesses to select the backend, then
  paste each prompt. Use Board, Automations, and Agents panes to verify.
- TUI: `/backend <id> [model]` then `<prompt>`; `/board`, `/automations`, and
  `/agent-model` show the same state.

`ask_user` needs an interactive client: the GUI shows the question card; the TUI
shows the question picker. A background-only API run cannot answer it.
