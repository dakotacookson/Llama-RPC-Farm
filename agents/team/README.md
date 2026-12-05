# team/ — tailored AI agent team

A set of role agents for improving **this** codebase. Each role knows the repo's
seams, invariants, and verification gates, and defers to the area skills in
`agents/` for the details. They are plain opencode agent files (frontmatter +
prompt body).

## Three apps

- **Farm** (this repo): FastAPI backend, vanilla web UI, Go TUI, Harness, board,
  agents/addons, config/state.
- **Companion** (`../llama-farm-chat-companion`): Electron desktop + Android
  WebView; thin Harness shell, framing, native terminal harness, LSP, updates.
- **Site** (`../llama-rpc-farm-site`): static marketing/docs; docs sourced from
  Farm Markdown, downloads from latest releases.

Every role checks the three-app impact. A contract change must update the
affected app docs/AGENTS.md and be committed per repo.

## Roles

| Agent file | Mode | Use it for |
|---|---|---|
| `project-manager.md` | subagent | Board contract, acceptance criteria, staged delivery, final acceptance. |
| `chief-of-staff.md` | subagent | Operating picture, oversight/escalation, principal directives; delegates to the board, no code edits. |
| `developer.md` | subagent | End-to-end scoped implementation across Python/UI with tests and evidence. |
| `qe.md` | subagent | Quality engineering: acceptance-to-test mapping, regression coverage, release gates. |
| `secops.md` | subagent | Security operations: exposure, secrets, TLS/auth boundaries, incident readiness. |
| `devops.md` | subagent | CI/CD, containers, packaging, deploy/rollback, restart semantics. |
| `docs-site-writer.md` | subagent | `docs/`, root README, `farmctl` docs, public site sync. |
| `web-designer.md` | subagent | Layout, visual hierarchy, responsive states, themes, accessibility. |
| `code-reviewer.md` | subagent | Read-only maintainability/abstraction review. |

Every role is told to read `AGENTS.md`, `agents/README.md`, and the relevant
`agents/<area>/SKILL.md` before acting — the area skills are the shared source of
truth.

## Activate in opencode

opencode loads project agents from `.opencode/agent/*.md` (or `.opencode/agents/`),
and global agents from `~/.config/opencode/agent(s)/`. The team lives in
`agents/team/`, so link or copy it into place:

```bash
# from the repo root — symlink (keeps one source of truth)
mkdir -p .opencode/agent
ln -sfn ../../agents/team/*.md .opencode/agent/

# or copy instead of link
# cp agents/team/*.md .opencode/agent/
```

Then **quit and restart opencode** — agent files load at startup, not live.
Verify with the agent picker / `default_agent: project-manager` in your config.

To make them global instead, copy to `~/.config/opencode/agent/`.

**Frontmatter note:** these files use the classic `description` / `mode` /
`temperature` / `permission:` fields (the format documented by the installed
opencode build). Newer opencode ("V2") expects an ordered `permissions:` list
and treats `permission`/`temperature` as legacy; if you upgrade, convert
`permission: { edit: deny }` to `permissions: [{ action: edit, resource: "*",
effect: deny }]`. The `mode` and `description` fields are unchanged.

If you don't want `.opencode/` in git, add it to `.gitignore` (it is project
config, so decide per your workflow).

## Custom private agents

Users can create their own sub-agent roles from the Harness with `agent_create`
(name, description, prompt body, optional model, edit/terminal policy). Custom
agents are **gated to the creating access key** (admins see all) and stored as
`config/farm_addons/agents/<id>.md`; built-in team files are read-only. There is
no catalog. `agent_update`, `agent_delete`, and `agent_import` manage them, and
`spawn_agents` accepts the custom id with `agent`. Farm Addons → Agents lists
and manages them, and Access → Edit key → Tools can restrict a key to selected
agent roles (`agents` allowlist; key-owned customs are always included). Other
tools can fetch the same roles from `/agents` (or the key-in-path
`/agents/k/<derived-token>`) and `/agents/export.zip`.

## Runtime software team (Harness)

`src/assistant_team.py` loads these same files as runtime sub-agent profiles.
The roles are exposed only to the project developer/control identity (the
`software_team` board pipeline and the `agent` argument on `spawn_agents`).

- **Pipeline:** `project-manager` (plan/acceptance contract) -> `developer`
  -> `qe` -> `secops` -> `project-manager` (final acceptance). Cards are
  dependency-ordered so a stage cannot start before the previous one is done.
- **One delegation path:** `spawn_agents` with an `agent` role creates a
  mirrored board card with that role; the card and the sub-agent share the same
  work item (Agents tab shows role + card id, Board shows role badge). For a
  3+ stage project, the main chat should call `software_team` instead of
  manually fanning out one or two agents.
- **Aliases:** `pm`/`project_manager`, `engineer`/`software_engineer`/
  `software-engineer` -> `developer`, `tester`/`qa` -> `qe`,
  `security`/`security_expert` -> `secops`, `docs`/`writer` ->
  `docs-site-writer`, `web_designer` -> `web-designer`, `reviewer` ->
  `code-reviewer`.
- **Models:** each role may set `model:` in frontmatter. Empty or `inherit`
  uses the current chat model; an explicit model id pins that role. Sub-agent
  concurrency still follows the inference-slot capacity math.
- The project manager never edits code or commits; the security expert and
  code reviewer are read-only. All agents stop before commits/pushes/landing
  unless the parent explicitly asks.

## Suggested workflows

- **Feature / change:** `project-manager` → `developer` → `qe` → `secops`
  → `project-manager` acceptance; add `web-designer` for UI-heavy work and
  `docs-site-writer` for user-facing changes.
- **Bug fix:** `project-manager` → `developer` → `qe` adds a regression test.
- **Security pass:** `secops` over the diff + `secrets-vault`, `access-auth`,
  `swap-gateway`, `peer-agent` skills.
- **Release:** `devops` + `docs-site-writer`, honoring restart semantics.
- **Refactor:** `code-reviewer` (optionally the thermo-nuclear skill) → plan →
  `developer` → `qe`.

## Research influences

The role prompts were reviewed against public sub-agent collections and then
rewritten for this repo (synthesized, not copied): [contains-studio/agents](https://github.com/contains-studio/agents)
(UI designer, devops automator, test-writer-fixer, frontend developer) and
[wshobson/agents](https://github.com/wshobson/agents) (security auditor, test
automator, docs architect). Useful patterns adopted: explicit state/checklists,
severity rubrics, definition-of-done/evidence contracts, risk-based testing, and
handoff formats.

## House rules baked into every role

- The app does not hot-reload; state the required restart.
- Secrets live only in the Fernet vault; never in YAML/scripts/URLs/logs.
- No commits/pushes/PRs unless the user explicitly asks.
- Don't kill peer `ggml-rpc-server`/`llama-server` blindly.
- User-facing changes must sync docs + `farmctl` + the sibling site.
