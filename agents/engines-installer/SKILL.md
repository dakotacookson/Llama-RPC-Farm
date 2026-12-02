---
name: engines-installer
description: Engine/tool installers — llama.cpp prebuilt selection (glibc/vendor/arch gates, source-build fallback), llama-swap install, uninstaller path guards, version probing, and the update/install job routes. Load before editing llamacpp_installer/uninstaller, swap_installer, llama_version, installer/, or the install/tools routes.
area: install
files:
  - src/llamacpp_installer.py
  - src/llamacpp_uninstaller.py
  - src/swap_installer.py
  - src/llama_version.py
  - src/installer/
  - src/routes/install.py
  - src/routes/tools_install.py
  - src/routes/tools.py
  - docs/cross-platform.md
  - docs/jetson.md
  - docs/raspberry-pi.md
  - tests/test_llamacpp_assets.py
  - tests/test_llamacpp_uninstaller.py
---

# Engines installer — prebuilts, source builds, uninstall, updates

Installing llama.cpp/llama-swap means picking the exact release asset the target
can actually run, staging it safely, verifying it, and swapping it in. When no
prebuilt works, the farm builds from source. Installs run through the peer agent
(no SSH).

## Ownership map

| File | Owns |
|---|---|
| `src/llamacpp_installer.py` | Release-asset discovery, `_pick_assets`, glibc/vendor/arch gates (`prebuilt_blocker`, `decide_engine_plan`, `resolve_arch`), `install_on`, `source_build_args`, `bootstrap_source_on`, `plan`. |
| `src/llamacpp_uninstaller.py` | Path-guarded uninstall (`_is_farm_bin_dir`, `uninstall`), version probe before removal, Windows PowerShell branch. |
| `src/swap_installer.py` | llama-swap release asset install (`plan`, `install_on`, `detect_on`). |
| `src/llama_version.py` | Build/version probing + latest-release TTL cache. |
| `src/installer/` | `env` (SystemInfo/RunCmd/FS), `probe` (plan steps), `execute` (Executor), `tools` (asset names/installs). |
| `src/routes/install.py` | Per-machine llama.cpp update jobs, app/agent release updates, `GET /api/llama-cpp-updates/{job_id}`. |
| `src/routes/tools_install.py` | Unified `/api/tools/install` NDJSON plan/execute, uninstall-llamacpp. |
| `src/routes/tools.py` | `/api/tools/verify`, `POST /api/restart`. |

**Single sources of truth:** asset choice = `llamacpp_installer._pick_assets`
(and `installer/tools` for the unified installer); glibc gates = the module
constants; version truth = release tags, never local source.

## Invariants & traps

- **glibc gates decide CUDA vs Vulkan vs source.** CUDA Linux prebuilts need
  glibc ≥ 2.38, Vulkan only 2.34, and **every** Linux arm64 prebuilt needs 2.38
  (`GLIBC_CUDA_MIN`, `GLIBC_ARM64_MIN`, `src/llamacpp_installer.py:61-73`).
  `prebuilt_blocker` forces source build when unmet (`:483-521`).
- **Resolve arch BEFORE gating.** A fresh Pi has no `detected.arch`;
  `resolve_arch` runs first so the arm64 gate applies on the first install
  (`:447,755-770`). Persist `arch`/`board` by MERGING into `detected`.
- **Jetson / legacy Tegra = CPU-only.** `gpu_unsupported` detects
  `gpu_unsupported`/`cpu_only` or Jetson Nano/TX boards and the installer forces
  CPU (`:287-305`; `docs/jetson.md`). Orin/Xavier (CUDA ≥ 11) are not blocked —
  never blanket-block "tegra".
- **POSIX tarballs need `--strip-components=1`; Windows zips are flat.** The
  staged install extracts with strip into `.bin.staging` then swaps
  (`src/llamacpp_installer.py:975-1000`; `docs/cross-platform.md:84,115-124`).
- **Staged install, never in-place.** Old `bin` is kept as `bin.bak-<stamp>`;
  the new tree is verified (`llama-server --version`) before swap
  (`:975-1005`).
- **Updates are release-driven.** The app/agent updates check the highest
  published release (Atom feed / releases API), install the release wheel or raw
  platform binary, then verify `/version` (`src/routes/install.py:211-745`).
  Local source/bundled versions never decide an update.
- **One update job per machine; process-local registry locked by
  `_LLAMA_UPDATES_LOCK`.** Long installs are polled background jobs
  (`src/routes/install.py:34-40,788-800,1115`; `src/update_state.py`).
- **Uninstall is path-guarded.** It only removes the installer's bin dir and
  clears `llama_bin`; a foreign/named path is refused and nothing is deleted
  (`src/llamacpp_uninstaller.py:116-150,278`; `tests/test_llamacpp_uninstaller.py:113-124`).
- **Version matching follows the release tag.** `llama_version` re-derives from
  the release cache so a new upstream release is seen
  (`tests/test_installer_update_paths.py:23`).
- **No shell transport.** Remote installs use typed agent endpoints; local
  Windows uses PowerShell, POSIX uses `bash -c`, list+`shell=False`.

## Recipes

### Add an upstream asset family

1. Extend `_pick_assets` fallback chain and `installer/tools.llcpp_asset_names`.
2. Add glibc/vendor/arch conditions explicitly; update `tests/test_llamacpp_assets.py`
   and `tests/test_arm64_support.py`.
3. Update `docs/cross-platform.md`.

### Add a source-build variant

1. Edit `source_build_args`; keep `-DGGML_RPC=ON` and vendor-derived flags
   (`src/llamacpp_installer.py:1114-1130`).
2. Update `tests/test_engine_mode.py` (`test_source_build_args_follow_specs`).

### Add an install route/action

1. Add a handler in `src/routes/install.py` or `tools_install.py`; long work as a
   background/polled job with a lock.
2. Add a `farmctl` command only if scriptable; wire contract test.

### Change uninstall behavior

1. Edit `src/llamacpp_uninstaller.py`; keep `_is_farm_bin_dir` guard and the
   version-probe-before-removal safety.
2. Update `tests/test_llamacpp_uninstaller.py`.

## Persistence / config / secrets

- Installed binaries under the user's engine dir; `llama_bin` in settings points
  at them. Unified installer state: `~/.llama-rpc-farm/installer-state.yaml`.
- Update/install jobs are in memory; versions cached with a TTL.
- Agent tokens come from the vault/sidecar; never baked into install commands.

## Verify

```bash
.venv/bin/python -m py_compile src/llamacpp_installer.py src/llamacpp_uninstaller.py src/swap_installer.py src/llama_version.py src/routes/install.py src/routes/tools_install.py src/routes/tools.py
.venv/bin/python -m pytest tests/test_llamacpp_assets.py tests/test_llamacpp_uninstaller.py
.venv/bin/python -m pytest tests/test_arm64_support.py tests/test_installer_update_paths.py tests/test_engine_mode.py
```

## Sync obligations

User-facing: update `docs/cross-platform.md`, `docs/jetson.md`,
`docs/raspberry-pi.md`, `docs/api.md`, `farmctl` if scriptable, and the sibling
`../llama-rpc-farm-site` per AGENTS.md.
