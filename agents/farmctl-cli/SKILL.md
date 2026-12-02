---
name: farmctl-cli
description: The API-only farmctl command-line client. Load when editing src/farmctl.py (commands, parser, output, auth, snapshot redaction), docs/cli.md, tests/test_farmctl.py, or tests/live/test_live_farmctl.py, or when adding a scriptable feature that should get a CLI command.
area: infra
files:
  - src/farmctl.py
  - docs/cli.md
  - tests/test_farmctl.py
  - tests/live/test_live_farmctl.py
---

# farmctl CLI
## What it is

`src/farmctl.py` is part of the main app but is **API-only**: it talks to the
running app on :8199 over HTTP and never reads `config/`, the vault, or a
peer agent directly (`src/farmctl.py:4-7`, `docs/cli.md:3-6`). This keeps one
auth/policy boundary and means the CLI always sees the app's in-memory state.

## Ownership map

| File | Owns |
|---|---|
| `src/farmctl.py` | Parser, `Client` HTTP layer, every `cmd_*`, formatting, snapshot redaction, exit codes. |
| `docs/cli.md` | User-facing command/auth/exit-code reference. |
| `tests/test_farmctl.py` | Wire contracts (paths + payloads) and output-string assertions; fully stubbed. |
| `tests/live/test_live_farmctl.py` | Opt-in live contracts against a real app. |
| `farmctl` / `farmctl.bat` (repo root) | Thin launcher wrappers (deploy/install concern). |

Single sources of truth: the parser in `build_parser()`
(`src/farmctl.py:909`), the endpoint mapping inside each `cmd_*`, and
`main()` for exit codes (`src/farmctl.py:1065-1079`).

## Invariants & traps

- **API-only.** Do not add direct `config_loader`, vault, or agent-client
  access. If the app has no route for it, add the route first (then a
  wire-contract test here).
- **Loopback still needs a key.** The control plane is default-deny, so
  `--key` or `FARMCTL_KEY`/`FARM_API_KEY`/`FARM_ACCESS_KEY` is required once
  keys exist (`src/farmctl.py:57-59`, `112-113`; `docs/cli.md:16-20`).
  Only the fresh-install bootstrap window is exempt.
- **`start` ≠ `launch`.** `start` POSTs `/api/swap/launch` and starts the
  llama-swap daemon without loading models (`src/farmctl.py:442-474`);
  `launch` requires `--model` and POSTs `/api/swap/load/<id>`
  (`src/farmctl.py:425-439`, parser `940-946`). A bare `launch` is a usage
  error on purpose (`tests/test_farmctl.py:208-213`).
- **`unload ID` evicts exactly one model** via `/api/swap/evict/<id>`
  (`src/farmctl.py:542-554`).
- **Snapshot redaction is mandatory.** `_redact()` drops any field whose
  name `secret_fields.is_secret_key()` matches, recursively
  (`src/farmctl.py:55`, `557-564`). Snapshot files are written 0600
  (`src/farmctl.py:609-615`); `--fast` removes the readiness section
  (`src/farmctl.py:579-580`). Never add a new snapshot section that bypasses
  `_redact`.
- **Output strings are part of the contract.** Tests assert literal text
  such as `start: OK`, `start: FAILED`, `llama-swap: UP`, `RESULT: OK`,
  `unloaded <id>` (`tests/test_farmctl.py:177-205`, `58-72`, `90-110`,
  `258-263`). A wording change means updating the test.
- **Wire paths are pinned.** Tests substitute `Client.request` and assert
  exact paths/payloads (`tests/test_farmctl.py:15-32`). Changing an app route
  requires touching both the command and these expectations.
- **Start handles an HTTP 500 step report.** A failed daemon start returns
  the step report in the error body and `cmd_start` still prints it
  (`src/farmctl.py:448-454`).
- **Fresh opener per request** — no shared mutable urllib opener across
  threads (`src/farmctl.py:62-64`, test `test_client_builds_fresh_opener_per_request`).
- **Exit codes:** 0 success; 1 request/command failure; 2 usage; 130
  Ctrl-C (`src/farmctl.py:1065-1079`, `docs/cli.md:148-155`).
- **`--json` is accepted before or after the subcommand** via the shared
  `_common_parser` (`src/farmctl.py:891-906`, `docs/cli.md:157-159`).

## Recipes

### Add a command

1. Add a `cmd_<name>(args, client)` using `Client.get/post/delete` or
   `.stream()`; keep HTTP calls in the command.
2. Register it in `build_parser()` with `parents=[common]`
   (`src/farmctl.py:909-1061`).
3. Support `--json` and print a stable human string.
4. Add wire-contract tests in `tests/test_farmctl.py` using `_fake(...)`.
5. Add the command + API path to `docs/cli.md` and ensure `docs/api.md`
   documents the route.

### Change an existing command's route/shape

1. Update the `cmd_*` path/payload.
2. Update the matching `test_farmctl.py` request map and any literal output
   assertion.
3. Update `docs/cli.md` and `docs/api.md` if user-visible.

### Add a snapshot field

1. Add the section to `cmd_snapshot` (`src/farmctl.py:568-587`).
2. Let `_redact` run on it; do not special-case secret keys.
3. Update `docs/cli.md` snapshot API list and the test that asserts
   requested sections (`tests/test_farmctl.py:130-175`).

### Remove a command

1. Delete the parser entry and `cmd_*`.
2. Remove/adjust its tests and the `docs/cli.md` section.
3. Check `AGENTS.md` and the sibling site for mentions.

## Persistence / config / secrets

- No local state beyond the optional snapshot file (`--out`, 0600).
- Auth key is supplied by flag/env, never persisted by farmctl.
- Snapshot content is redacted before serialization; treat token/password
  field names as the security boundary.
- The CLI is stateless: it never caches app responses or config.

## Verify

```bash
.venv/bin/python -m py_compile src/farmctl.py
.venv/bin/python -m pytest tests/test_farmctl.py -q
# opt-in live contracts (needs a running app + key):
FARM_LIVE_TESTS=1 FARM_LIVE_APP=http://127.0.0.1:8199 FARM_LIVE_KEY='<key>' \
  .venv/bin/python -m pytest -q tests/live/test_live_farmctl.py
```
## Sync obligations

Every CLI change is user-facing: update `docs/cli.md` (and `docs/api.md` when
a route is new), the root `README.md` command examples, and the sibling
site's `farmctl` showcase. If the feature is new and scriptable, this skill
is the default home. See `AGENTS.md` ("CLI, docs, and public-site sync").
