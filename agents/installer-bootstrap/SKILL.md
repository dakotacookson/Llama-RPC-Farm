---
name: installer-bootstrap
description: The app installer stack — shell entry scripts, the probe/plan/execute installer engine, self-service login services, quickstart wrappers, and the demo seed. Load when editing install.sh/install.bat, src/bootstrap.py, src/installer/*, src/selfservice.py, scripts/quickstart.*, docker/demo-entrypoint.sh, docs/setup.md, or tests/installer/.
area: infra
files:
  - src/bootstrap.py
  - src/installer/env.py
  - src/installer/probe.py
  - src/installer/execute.py
  - src/installer/tools.py
  - src/selfservice.py
  - install.sh
  - install.bat
  - scripts/quickstart.sh
  - scripts/quickstart.ps1
  - docker/demo-entrypoint.sh
  - docs/setup.md
  - tests/installer/
---

# Installer & bootstrap
## What it is

Two distinct layers. The **shell entries** (`install.sh`, `install.bat`) only
provision a Python 3.11+ interpreter, a `.venv`, `requirements.txt`, and the
`farmctl` shim. The **installer engine** (`src/bootstrap.py` +
`src/installer/`) is a separate probe → plan → execute pipeline for
llama.cpp/llama-swap. Know which layer you are changing before editing.

> Verified trap: no shipped shell entry currently invokes `bootstrap.py`.
> `install.sh`/`install.bat` never reference it (grep confirms); only
> `tests/installer/` and direct `python src/bootstrap.py` exercise it. Treat
> the engine as its own surface and do not assume editing it changes
> `./install.sh`.

## Ownership map

| File | Owns |
|---|---|
| `src/bootstrap.py` | CLI entry, role dispatch, latest-release resolution, install.log tee, redacted `report-setup`, manifest write. |
| `src/installer/env.py` | Injected environment: `SystemInfo`, `RunCmd`/`FS` protocols, real `RealRunCmd`/`RealFS`, `detect_system_info()`. |
| `src/installer/probe.py` | **Pure** decision logic: `probe()` returns typed plan steps. No subprocess/disk writes. |
| `src/installer/execute.py` | Dumb runner: applies plan, downloader, failure envelopes, settings merge re-check, manifest persistence. |
| `src/installer/tools.py` | Per-tool executors + asset maps (llama.cpp/llama-swap), extraction, verification, uv gate. |
| `src/selfservice.py` | App login service: systemd user unit / launchd / Windows task + firewall. |
| `install.sh`, `install.bat` | OS shell bootstrap of Python, venv, requirements, `farmctl` wrapper. |
| `scripts/quickstart.sh`, `.ps1` | Clone/reuse checkout → install → start UI → run `src/quickstart.py`. |
| `docker/demo-entrypoint.sh` | Demo container seed + app start + quickstart recipe. |
| `docs/setup.md` | Human install/setup narrative (must match the above). |

Single sources of truth: `probe()` (`src/installer/probe.py:211`) decides
WHAT; `install_tool()` (`src/installer/tools.py:390`) decides HOW; the
manifest is advisory and probe wins on disagreement (`src/installer/execute.py:205-225`).

## Invariants & traps

- **Main vs client are different installs.** `main` installs llama.cpp +
  llama-swap and pre-fills settings; `client` installs only the engine
  runtime and never writes settings. llama-swap is planned only for `main`
  (`src/installer/probe.py:313-335`), and client probes look for
  `ggml-rpc-server` instead of `llama-server` (`src/installer/probe.py:180-193`).
- **`probe.py` stays pure and `execute.py` stays decision-free.** Decisions
  are plan steps in `probe.py`; handlers only perform them
  (`src/installer/probe.py:1-8`, `src/installer/execute.py:1-8`).
- **Idempotency is enforced twice.** Settings writes re-check the current
  value and keep a valid existing path (`src/installer/execute.py:264-273`);
  extraction uses temp + atomic `os.replace` (`src/installer/tools.py:192-195`).
- **swap.yaml `binary` is a FILE, not the install dir** (`src/installer/probe.py:341-350`).
- **macOS always uses the Metal asset**, even when the probe reports a CPU
  vendor; selecting the Linux `cpu` tarball produces an unrunnable Mach-O
  (`src/installer/probe.py:85-92`, `src/installer/tools.py:133-136`).
- **glibc gates.** CUDA is downgraded to Vulkan below glibc 2.38
  (`src/installer/tools.py:138-139`); Linux arm64 prebuilts below 2.38 are
  refused with a source-build message (`src/installer/tools.py:399-409`).
- **Both llama.cpp binaries are required**; a partial extract missing
  `ggml-rpc-server` must fail (`src/installer/tools.py:249-267`).
- **Windows extraction is Python `zipfile`, not PowerShell**, with traversal
  checks and truncated-download retries (`src/installer/tools.py:68-106`,
  `src/installer/execute.py:119-126`).
- **Service installs register only; they never start a second copy.**
  launchd/schtasks register for next login (`src/selfservice.py:119-122`,
  `159-162`); Linux enables linger (`:81-84`); Windows adds TCP
  8199/8090/8080 firewall rules (`src/selfservice.py:18`, `134-163`).
- **App vs agent uv differ.** `install.sh` uses the **gnu** uv build
  (`install.sh:47-49`); agent installers use the **musl** uv build and a
  **seeded** venv (`scripts/install-peer-agent.sh:52-55`, `116-118`).

## Recipes

### Add a new tool to the installer

1. Add typed step(s) in `src/installer/probe.py` (skip/install/repair +
   `ManifestUpdate`).
2. Add the executor in `src/installer/tools.py` and dispatch it from
   `install_tool()` (`src/installer/tools.py:390`).
3. Add asset-name data beside `LLCPP_ASSETS`/`SWAP_OS_MAP`
   (`src/installer/tools.py:34-50`).
4. Add hermetic tests under `tests/installer/` using the injected
   `StubFS`/recording runner pattern; never hit the network.

### Change role behaviour (main/client)

1. Edit the role branch in `probe()` (`src/installer/probe.py:211-366`) and
   `bootstrap._resolve_latest()` if release lookup differs by role.
2. Update `tests/installer/test_bootstrap_cli.py`
   (`test_install_client_role_passes_role_to_probe`).

### Edit shell installers or the demo seed

1. Keep shell installers idempotent (`install.sh:70-78`;
   `scripts/install-remote.sh:14-25`); update `docs/setup.md` §1 if flags change.
2. Demo: edit `docker/demo-entrypoint.sh` only; keep `gpu_vendor: cpu` and
   the `FARM_DEMO_AUTO`/`FARM_DEMO_RECIPE` contract (`docker-compose.yml:65-90`).
3. Run `bash -n` on POSIX scripts; read `install.bat` (no Windows runner here).

## Persistence / config / secrets

- Installer state: `~/.llama-rpc-farm/installer-state.yaml`; log:
  `~/.llama-rpc-farm/install.log` (`src/bootstrap.py:32-33`).
- Settings prefills go through the comment-preserving persister, never raw
  YAML dumps (`src/installer/execute.py:275-297`).
- Failure envelopes are redacted (`src/installer/execute.py:41-71`).
- No secrets are stored by this layer; agent tokens/HF tokens belong to the
  vault and the peer-agent installer writes only its 0600 env file.
- Quickstart is heavy and non-concurrent: download → save model config →
  `swap_manager.launch()` → gateway warmup (`docs/setup.md:90-98`).

## Verify

```bash
.venv/bin/python -m py_compile src/bootstrap.py src/installer/*.py src/selfservice.py
.venv/bin/python -m pytest tests/installer -q
bash -n install.sh scripts/quickstart.sh docker/demo-entrypoint.sh
.venv/bin/python -m pytest tests/test_selfservice.py -q
```
## Sync obligations

User-facing install changes must update `docs/setup.md`, the root
`README.md` install section, and the sibling site's install/quickstart
blocks; add a `farmctl` command if scriptable. See `AGENTS.md`.
