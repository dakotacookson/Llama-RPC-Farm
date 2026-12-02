# team/ — tailored AI agent team

A set of role agents for improving **this** codebase. Each role knows the repo's
seams, invariants, and verification gates, and defers to the area skills in
`agents/` for the details. They are plain opencode agent files (frontmatter +
prompt body).

## Roles

| Agent file | Mode | Use it for |
|---|---|---|
| `tech-lead.md` | primary | Default entry point: plan, route to specialists, integrate, verify, sync. |
| `architect.md` | subagent | System design, boundaries, topologies, migration plans (design, not code). |
| `backend-engineer.md` | subagent | Python in `src/`, serving/engines, addons, `peer_agent`. |
| `frontend-engineer.md` | subagent | `ui/` — `index.html`, `app.js`, `style.css`, tabs, themes. |
| `security-reviewer.md` | subagent | Read-only security audit (auth, secrets, injection, proxy, TLS, sandbox). |
| `qa-engineer.md` | subagent | Tests, fixtures, exact-string asserts, syntax gates. |
| `code-reviewer.md` | subagent | Read-only maintainability/abstraction review. |
| `devops-release.md` | subagent | Packaging, CI, Docker, deploy, restart semantics. |
| `docs-site-writer.md` | subagent | `docs/`, root README, `farmctl` docs, public site sync. |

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
Verify with the agent picker / `default_agent: tech-lead` in your config.

To make them global instead, copy to `~/.config/opencode/agent/`.

**Frontmatter note:** these files use the classic `description` / `mode` /
`temperature` / `permission:` fields (the format documented by the installed
opencode build). Newer opencode ("V2") expects an ordered `permissions:` list
and treats `permission`/`temperature` as legacy; if you upgrade, convert
`permission: { edit: deny }` to `permissions: [{ action: edit, resource: "*",
effect: deny }]`. The `mode` and `description` fields are unchanged.

If you don't want `.opencode/` in git, add it to `.gitignore` (it is project
config, so decide per your workflow).

## Suggested workflows

- **Feature / change:** `tech-lead` → (design) `architect` → `backend-engineer`
  and/or `frontend-engineer` → `qa-engineer` → `security-reviewer` /
  `code-reviewer` → `docs-site-writer`.
- **Bug fix:** `tech-lead` → owning engineer (read the area skill) →
  `qa-engineer` adds a regression test.
- **Security pass:** `security-reviewer` over the diff + `secrets-vault`,
  `access-auth`, `swap-gateway`, `peer-agent` skills.
- **Release:** `devops-release` + `docs-site-writer`, honoring restart semantics.
- **Refactor:** `code-reviewer` (optionally the thermo-nuclear skill) → plan →
  owning engineer → `qa-engineer`.

## House rules baked into every role

- The app does not hot-reload; state the required restart.
- Secrets live only in the Fernet vault; never in YAML/scripts/URLs/logs.
- No commits/pushes/PRs unless the user explicitly asks.
- Don't kill peer `ggml-rpc-server`/`llama-server` blindly.
- User-facing changes must sync docs + `farmctl` + the sibling site.
