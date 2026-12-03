---
name: docs-site-sync
description: The mandatory process for keeping documentation, the CLI reference, the root README, AGENTS.md, and the sibling public site in sync with user-facing code changes. Load when behavior, commands, endpoints, compatibility, install steps, or configuration change — i.e. almost any feature PR.
area: infra
files:
  - docs/
  - docs/README.md
  - docs/api.md
  - docs/cli.md
  - README.md
  - CONTRIBUTING.md
  - AGENTS.md
---

# Docs & site sync
## What it is

This skill documents the **sync process itself**, not one runtime module. The
project rule is explicit: a feature is not complete while only the dashboard
or backend changed. Every user-facing change must leave the CLI, docs, root
README, and sibling public site consistent (`AGENTS.md:63-81`).

## Ownership map

| File | Owns |
|---|---|
| `docs/README.md` | Curated documentation index and reading order. **Start here when adding a doc.** |
| `docs/api.md` | HTTP + WebSocket endpoint reference, grouped by feature. |
| `docs/cli.md` | `farmctl` command/auth/exit-code reference. |
| `docs/*.md` | Topic guides (setup, architecture, peer-agent, release, distribution, secure-rpc, testing, etc.). |
| `README.md` | Public project front page: what it does, quick start, hardware, docs table. |
| `CONTRIBUTING.md` | Contributor workflow, project promises, syntax gates. |
| `AGENTS.md` | The AI/general map + traps; kept current as the highest-signal source. |
| Sibling repo `../llama-rpc-farm-site` | Static marketing site + live docs viewer (separate repo, GitHub Pages). |

Single sources of truth: `docs/README.md` is the index; `docs/api.md` is the
route reference; `docs/cli.md` is the CLI reference; `README.md` has a
duplicated *subset* docs table that must be updated too.

## Invariants & traps

- **Documentation is a required deliverable, not an afterthought.**
  `AGENTS.md:63-81` lists the four obligations: farmctl, docs, public site,
  verify.
- **`docs/README.md` is the index.** Add a table row for any new doc
  (`docs/README.md:8-49`); the public docs viewer also auto-discovers docs
  from it (see `public-site` skill), but an unlisted doc is effectively
  hidden.
- **The root `README.md` docs table is a separate curated subset**
  (`README.md:311-338`). Updating `docs/README.md` alone leaves the front
  page stale. Update both when a new/high-value doc appears.
- **`docs/api.md` must match the real router prefixes.** It currently covers
  machines, discovery, groups, models, access, load balance, tuning, launch,
  llama-swap, serve groups, downloads, UI state, installer, onboarding, RPC
  security, misc, WebSockets, addons, assistant, and auth (`docs/api.md:6-290`).
  Adding/renaming a route without updating this file is a docs bug.
- **`docs/cli.md` must match the parser.** The command list and exit codes
  mirror `src/farmctl.py` (`docs/cli.md:39-155`; parser
  `src/farmctl.py:909-1061`). See the `farmctl-cli` skill.
- **`CONTRIBUTING.md` repeats the verification gates and project promises.**
  If you change the test/verify workflow, update `CONTRIBUTING.md:43-55` and
  `docs/development.md:31-68` too.
- **`AGENTS.md` is the traps file.** When you discover a non-obvious,
  verified fact during a change, add a concise entry rather than a new
  sprawling doc.
- **The public site is a separate repository and deploy.** `AGENTS.md:74-77`
  requires updating it for user-facing changes, committing, and pushing
  separately; it deploys via GitHub Pages. See the `public-site` skill.
- **The site's theme studio is unrelated to the app theme system.** Do not
  cross-reference or "sync" them (`agents/themes/SKILL.md` scope note).
- **Never invent endpoints or commands in docs.** Verify against
  `src/routes/`, `src/app.py`, and `src/farmctl.py` first.
- **User-facing compatibility changes** (glibc, agent protocol, release
  asset names, ports) must land in `docs/cross-platform.md`,
  `docs/peer-agent.md`, `docs/secure-rpc.md`, `docs/release.md`, or
  `docs/distribution.md` as appropriate.

## Recipes

### Document a new feature

1. Decide the owning doc from `docs/README.md`.
2. Update that doc, `docs/api.md` (if a route), `docs/cli.md` (if a command),
   and the root `README.md` if it is front-page worthy.
3. If a new doc file was created, add it to `docs/README.md` and the root
   README table.
4. Update the sibling site (`index.html` feature/CLI blocks, `docs.html`
   nav if a new doc page, `README.md`) and push it separately.

### Change a command or endpoint

1. Update `docs/cli.md` / `docs/api.md` from the real parser/router.
2. Update `docs/README.md` row text if the summary changed.
3. Update the root README examples and site CLI/API showcase.
4. Run the matching tests (see `farmctl-cli`, `http-api-contract` skills).

### Add a trap learned while coding

1. Add one bullet to `AGENTS.md` under the right section.
2. Keep it short, verified, and cite the module/behavior.
3. Prefer updating an existing bullet over creating a new section.

### Add a new doc page

1. Create `docs/<topic>.md` with a short intro and links out.
2. Add it to `docs/README.md` (reading order) and `README.md` docs table.
3. Add it to the sibling site's `docs.html` sidebar (manual nav).
4. Check the site's live renderer link rewrite (`docs.js`) for relative
   links/images.

## Persistence / config / secrets

- Docs are tracked source; no secrets in docs. Use generic
  `10.0.0.x`/`100.100.x.x` examples, fake MACs, and `sk-farm-XXXX`
  placeholders (`AGENTS.md` pre-publication checklist).
- Do not paste maintainer machine names, mount names, real keys, or vault
  contents into docs or the public site.
- Docs images live in `docs/img/`; the site's own assets live in
  `../llama-rpc-farm-site/assets/`.

## Verify

```bash
# Link/route sanity: spot-check every new path against the code
grep -n "api/" docs/api.md | head
grep -n "add_parser\|add_argument" src/farmctl.py
.venv/bin/python -m pytest tests/test_farmctl.py -q   # if CLI docs changed
```

Public site syntax check (in the sibling repo):

```bash
cd ../llama-rpc-farm-site && node --check main.js && node --check docs.js
```
## Sync obligations

This skill *is* the sync obligation: (1) `farmctl` command + test when
scriptable; (2) `docs/*.md`, `docs/README.md`, `docs/api.md`/`docs/cli.md`,
root `README.md`; (3) sibling site `index.html`/`docs.html`/`README.md`,
committed/pushed separately; (4) verification gates (`AGENTS.md:63-81`).
