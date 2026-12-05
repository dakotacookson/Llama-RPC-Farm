---
name: addons-agents
description: Private custom sub-agent roles in Farm Addons and the Harness. Use when changing agent store/ownership, agent_create/update/delete/import, the /agents host, per-key agent gating, or the Agents addon UI.
area: src/farm_addons/agents.py, src/routes/addons_agents.py, src/routes/agents_host.py, src/assistant_team.py
files:
  - src/farm_addons/agents.py
  - src/routes/addons_agents.py
  - src/routes/agents_host.py
  - src/assistant_team.py
  - src/access.py
  - src/routes/assistant.py
  - ui/templates/index.html
  - ui/static/app.js
---

# Addons — Agents (private custom roles)

## What this area is
Built-in team roles are read-only Markdown in `agents/team/`. Users may create
private custom roles ("custom agents") through the Harness or Farm Addons.
Custom agents live under `config/farm_addons/agents/<id>.md` and are owned by
the access key that created them. No catalog, no sharing unless an admin creates
an unowned/shared role.

## Ownership map
- `src/farm_addons/agents.py` — store, frontmatter validation, ownership YAML,
  import, profile parsing.
- `src/routes/addons_agents.py` — `/api/addons/agents` CRUD + export; admin vs
  key scoping.
- `src/routes/agents_host.py` — external `/agents`, `/agents/k/<derived>`,
  `/agents/export.zip`, `/.well-known/agents`.
- `src/assistant_team.py` — static team loader + aliases + pipeline list.
- `src/access.py` — `agents` addon ID, path routing, per-key `agents`
  allowlist.
- `src/routes/assistant.py` — `agent_create/update/delete/import` tools,
  `spawn_agents` role resolution, board card profile/model wiring.
- `ui/templates/index.html` + `ui/static/app.js` — Farm Addons → Agents tab,
  Access → Edit key → Tools → Agents allowlist.

## Invariants / traps
- Built-in ids (`agents/team/*.md` stems) are reserved; custom create/save/
  delete must reject them.
- Custom roles are private to the creating key; admins may see all. A key
  always retains its own custom roles even when the allowlist is restricted.
- The `agents` addon grant and the `agents` allowlist are different gates:
  addon = surface/tools; allowlist = which roles.
- `bash` in frontmatter maps to the runtime `shell` permission.
- `model: inherit` / empty means the current chat model; never invent model ids.
- The scoped URL is an HMAC derived token, never the raw access key.
- Role files are plain opencode-style Markdown (frontmatter + body); keep the
  frontmatter parser compatible.
- Custom agents are loaded dynamically; deleting the file must not leave a
  persisted profile or an in-flight board card with a dead role.
- The built-in `code-reviewer` role is used by the **final review agent**:
  when a board card changed files, `_spawn_review_agent` binds a reviewer
  (`review_card_id`) that calls `board_verdict`; PASS lands the card, FAIL
  blocks it. The reviewer gets only the verdict tool (not the interactive
  board tools) and is never routed through `_run_board_card_agent`.
- Sub-agents share an in-process **message bus** (`message_agents`/
  `read_agent_messages`); it grants coordination, never spawn.
- **This store is the canonical role catalog.** `GET /api/assistant/agent-roles`
  returns team + custom roles and feeds the Harness Tools → Agents list and the
  roles `spawn_agents`/board cards use. `/api/assistant/agent-profiles`
  (builtins Build/Plan/Explore/Review) is a *separate* chat/desktop-agent
  concept. Do not merge them; mutate roles here and `_syncAgentRoles()` refreshes
  the Harness list.

## Recipes
- **Add a built-in role:** add `agents/team/<id>.md`, add aliases/pipeline if it
  participates in `software_team`, update `agents/team/README.md` and tests.
- **Add a custom-agent tool:** add to `_AGENT_WRITE_TOOLS`, dispatch kind
  `agent_write`, permission action/resource mapping, handler, tests.
- **Expose agents to a client:** extend `agents_host.py` and the manifest/zip;
  keep header auth and key-in-path parity with Skills.
- **Change per-key gating:** update `access.py` record parsing/group merge,
  `_agents_allow`, Agents host scope, and the Access Tools grid.

## Verify
- `.venv/bin/python -m pytest tests/test_farm_agents.py tests/test_addons_agents.py tests/test_agents_host.py tests/test_access_groups.py -q`
- `node --check ui/static/app.js`
- Live: Farm Addons → Agents create/view/delete; Access → Tools allowlist;
  `/agents` manifest + `/agents/k/<token>/index.json` + export zip.
