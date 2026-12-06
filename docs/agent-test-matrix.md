# Agent capability test matrix

Reusable checks for sub-agents, Kanban, automations, machines, skills, memory,
cloud harnesses, and the ask-user flow.

- API runner: `tests/agent_prompt_matrix.py`
- Prompt/config set: `tests/agent_prompts.json`
- Results: `/tmp/agent_prompt_matrix_results.json`

## Config matrix

Run every prompt against each config that supports chat. Use the machine
configs for file/terminal checks.

| Config | Kind | Backend / target |
|---|---|---|
| `ollama-cloud` | chat | `farm` backend, `ollama:deepseek-v4.1-flash` |
| `local-llama` | chat | `farm` backend, `qwen3-5-4b-q4-0--config-1` |
| `claude-code` | harness | `claude-code` backend |
| `llama-farm` | machine | Farm native host |
| `main-rig` | machine | MainRig companion |
| `open-terminal` | machine | Open Terminal sandbox |

Run order: **Ollama Cloud → local llama → Claude Code → Llama Farm → MainRig →
Open Terminal**.

## Prompt set

| ID | Covers |
|---|---|
| `subagent_web_search_pie` | Sub-agent spawn + web search + report |
| `kanban_board` | Board creation, card create/update, board read, cleanup |
| `terminal_automation_hello` | Open Terminal automation, run-only hello, cleanup |
| `desktop_list_files` | Selected companion Desktop listing |
| `farm_native_home_then_mainrig_desktop` | Farm native home, then MainRig Desktop |
| `skill_loading` | Farm skill list + SKILL.md read |
| `automation_creation` | Automation create/list/cleanup |
| `ask_user` | Ask-user card + answer/resume |
| `memory_explain` | Explains file brain, scopes, recall lanes, extraction |
| `memory_save_rank_cleanup` | Saves `PIE-<RANDOM>`, fake importance memories, rerank, cleanup |
| `router_main_chat_notes` | Main chat uses `search_memory` and finds a note-only token |
| `router_subagent_notes` | Sub-agent uses `search_memory` and finds a note-only token |
| `router_codebase_index` | Validates a git workspace, registers a Qdrant code collection, searches it |

## Run the API suite

```bash
cd /home/zazi/Llama-RPC-Farm
.venv/bin/python tests/agent_prompt_matrix.py
```

It uses `FARM_URL` (default `https://127.0.0.1:8199`) and `FARM_KEY` (falls back
to `/tmp/lrf_key.txt`). It exits non-zero if a deterministic check fails.

## Run the prompt set by hand (GUI / TUI)

For each config in `run_order`, select the backend/target, run every prompt, and
confirm its `expect` items.

- GUI: Harness → Settings → Models/Cloud Harnesses; use Board, Automations,
  Agents, and Desktop panes to verify state.
- TUI: `/backend <id> [model]`, then the prompt; `/board`, `/automations`, and
  `/agent-model` show the same state.
- `ask_user` is exercised by the API suite via the answer endpoint; GUI/TUI
  runs should additionally verify the visible question card.
- `memory_save_rank_cleanup` needs a fresh random token each run.

## TODO

### Prompt/config set

- [x] Add six configs to `tests/agent_prompts.json`.
- [x] Add the memory explanation prompt.
- [x] Add the random-token + fake-importance-memory prompt.
- [x] Document run order and cleanup.
- [ ] Add per-config GUI/TUI result columns to the prompt set.
- [ ] Add a machine-readable result summary per config.

### Deterministic API checks

- [x] Kanban board create → card create → card update → board delete.
- [x] Automation create → run → delete.
- [x] Skill list → skill read.
- [x] Sub-agent spawn → wait → report.
- [x] Ask-user round trip via the API answer endpoint.
- [x] Local memory token save → recall → importance ranking → cleanup.
- [x] Main chat calls `search_memory` and reads the Obsidian notes lane.
- [x] Sub-agent calls `search_memory` and reads the Obsidian notes lane.
- [ ] Add an explicit Open Terminal target check.
- [ ] Add a farm-native home listing check.
- [ ] Add a MainRig Desktop listing check when the companion is online.
- [ ] Add a pie-recipe sub-agent web-search assertion.
- [ ] Add a memory scorecard assertion using the eval metrics.

### Per-config runs

- [ ] Ollama Cloud: run all ten prompts.
- [ ] Local llama.cpp: run all ten prompts.
- [ ] Claude Code: run all ten prompts.
- [ ] Llama Farm: run the machine/file/terminal prompts.
- [ ] MainRig: run Desktop and filesystem prompts.
- [ ] Open Terminal: run the hello automation and terminal prompts.

### Cleanup after every run

- [ ] Delete every board created by the run.
- [ ] Delete every automation created by the run.
- [ ] Delete the temporary memory/eval owner.
- [ ] Delete Matrix router test notes and empty test folders.
- [ ] Remove any temporary code index or collection created by the run.
- [ ] Remove test files and jobs from Farm, MainRig, and Open Terminal.
- [ ] Confirm no test boards, cards, automations, or memories remain.
