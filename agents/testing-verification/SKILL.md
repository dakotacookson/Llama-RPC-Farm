---
name: testing-verification
description: The pytest suite, fixtures, exact-string assertions, e2e/live/installer test layers, and the de-facto syntax gates. Load when adding/changing tests, fixtures, pytest.ini, tests/e2e/single_node.py, tests/live/, tests/installer/, or when a behavior change breaks a literal string assertion.
area: infra
files:
  - tests/
  - pytest.ini
  - tests/conftest.py
  - tests/e2e/single_node.py
  - tests/live/
  - tests/installer/
  - docs/testing.md
  - docs/development.md
---

# Testing & verification
## What it is

The default suite is fast, fully stubbed, and contacts no real hosts
(`docs/testing.md:30-34`). Its main hazard is the opposite of flaky: many
tests assert **exact rendered script/CLI strings**, so a correct behavior
change often requires updating an expected string in the same commit.

## Ownership map

| File / dir | Owns |
|---|---|
| `pytest.ini` | `testpaths = tests`, `-q -m "not slow"`, the `slow` marker. |
| `tests/conftest.py` | `src/` import path, env isolation, `stub_cfg`, autouse engine/settings/access isolation. |
| `tests/test_*.py` | Unit tests (pure logic, generated scripts, CLI, routes). |
| `tests/installer/` | Hermetic installer tests with injected `FS`/`RunCmd`/downloader stubs. |
| `tests/e2e/single_node.py` | Post-install end-to-end on a release runner (real binaries, real gateway). |
| `tests/live/` | Opt-in tests against a running app/gateway; skipped by default. |
| `docs/testing.md`, `docs/development.md` | How to run tests and the syntax gates. |

Single sources of truth: `pytest.ini` for collection/markers;
`tests/conftest.py` for isolation and the `stub_cfg` fixture.

## Invariants & traps

- **Default run is `-q -m "not slow"`.** `slow` tests are real-network
  integration and deselected unless `-m slow` is passed (`pytest.ini`).
- **Tests never contact real hosts.** `tests/conftest.py` replaces
  `rpc_manager.cfg` with an in-memory map via `stub_cfg`
  (`tests/conftest.py:42-51`); peer calls are faked. Do not add live hosts
  to the default suite.
- **Three autouse fixtures isolate the developer's machine.**
  `FARM_SKIP_RUNTIME_ENV`, `FARM_ROTATE_SHARED_AGENT_TOKENS=0`, and
  `FARM_IP_REPUSH_DISABLE=1` are forced (`tests/conftest.py:17-23`); engine,
  settings-store, and access settings are redirected to tmp files
  (`tests/conftest.py:54-94`). A test that reads live `config/` is wrong.
- **Exact-string assertions are load-bearing.** Script-generation and CLI
  tests assert literal bash/PowerShell text, e.g.
  `"rpc_port_of() {"`, `"AGENT_TOKEN_NODE2"`, `"--cacert"`, and
  `"CUDA_DEVICE_ORDER"` in `tests/test_render_rpc.py:42-259`; CLI output
  like `start: OK` / `start: FAILED` in `tests/test_farmctl.py:177-205`.
  Change behavior → update the expected string.
- **Port-anchored kill strings are enforced.** Tests pin the exact padded
  form (trailing-space anchor) so `5109` cannot match `51096`
  (`docs/development.md:76-79`, `tests/test_port_roll.py`).
- **Injection tests are a feature, not friction.** Any unquoted
  user-controlled value fails `tests/test_shell_injection.py` and
  `tests/test_script_injection.py` (`CONTRIBUTING.md:22-27`). Keep quoting.
- **Installer tests are hermetic by construction.** `src/installer/env.py`
  defines `RunCmd`/`FS` protocols and real impls (`env.py:43-99`);
  `tests/installer/` injects stubs, fake downloaders, and recording runners
  (`tests/installer/test_installer_execute.py:30-90`). Never let a plan test
  hit the network.
- **There is no lint/typecheck.** The real gates are
  `python -m compileall -q src`/`py_compile`, `node --check ui/static/app.js`,
  and `bash -n` on touched scripts (`docs/testing.md:36-42`,
  `docs/development.md:53-59`). CI uses `compileall` + `pytest`
  (`.github/workflows/ci.yml:25-29`).
- **The release pipeline additionally runs `tests/e2e/single_node.py`**,
  which installs the packaged app/agent, downloads a tiny CPU model, starts
  llama-swap through the app, and asserts a real `:8090` chat completion
  (`tests/e2e/single_node.py:1-18`; ports `38-41`).
- **Live tests are opt-in.** They require `FARM_LIVE_TESTS=1` plus
  `FARM_LIVE_APP`/`FARM_LIVE_KEY`/`FARM_LIVE_GATEWAY`/`FARM_LIVE_SMALL_MODEL`
  (`docs/testing.md:52-68`, `tests/live/README.md:1-24`); a real tune is
  separately gated with `FARM_LIVE_TUNE=1`.
- **Some tests deliberately pin cross-cutting contracts** that the docs
  repeat: e.g. `test_restart_script.py`, `test_runtime_env.py`,
  `test_proxy_trust.py`, `test_theme_contrast.py`. Read the failing test
  before "fixing" the asserted string — it may be documenting a real rule.

## Recipes

### Add a unit test

1. Put it in the matching `tests/test_<module>.py`; import modules from
   `src/` (conftest already adds it).
2. Use `stub_cfg` for machine maps (`tests/conftest.py:42-51`) and fake the
   peer/agent boundary; do not touch the network.
3. If the code renders a script or CLI output, assert the literal text that
   matters (and keep it stable).

### Update an exact-string assertion after a behavior change

1. Confirm the behavior change is intentional and verified against the code.
2. Update only the expected literal(s) in the relevant test
   (`test_render_rpc.py`, `test_port_roll.py`, `test_swap_manager.py`, etc.).
3. Re-run the whole suite, not just that file, because shared fixtures and
   script helpers are used across tests.

### Add an installer or live/e2e test

Follow the existing `StubFS`/recording `RunCmd`/`StubDownloader` stubs
(`tests/installer/test_installer_execute.py:30-90`); assert plan steps in
`test_installer_probe.py` and effects in the execute/windows-extract files.
Live checks go under `tests/live/`, gated with `FARM_LIVE_TESTS=1`
(`tests/live/test_live_farmctl.py:12-14`); installed-package checks go in
`tests/e2e/single_node.py` or the release workflow, not the default suite.

## Persistence / config / secrets

- Tests assert on tmp dirs and in-memory maps; no persistent state.
- `tests/conftest.py` blocks live config/vault/runtime-env reads — never
  weaken those fixtures to make a test pass.
- Live tests take keys from env (`FARM_LIVE_KEY`); never commit real keys.

## Verify

```bash
.venv/bin/python -m pytest tests                       # full default suite (~3s)
.venv/bin/python -m pytest tests/test_swap_manager.py  # one file
.venv/bin/python -m pytest tests/installer -q
python -m compileall -q src
node --check ui/static/app.js
bash -n run.sh restart.sh install.sh
# opt-in only:
FARM_LIVE_TESTS=1 FARM_LIVE_APP=http://127.0.0.1:8199 FARM_LIVE_KEY='<key>' \
  .venv/bin/python -m pytest -q tests/live
```
## Sync obligations

If you change the workflow, markers, or verification gates, update
`docs/testing.md`, `docs/development.md`, and `CONTRIBUTING.md:43-55`, and
keep CI's gate list (`.github/workflows/ci.yml`, `rolling-main.yml`) consistent.
