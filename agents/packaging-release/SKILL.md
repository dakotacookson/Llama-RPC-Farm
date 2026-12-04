---
name: packaging-release
description: Frozen binaries, native installers, Docker images, release workflows, version/build stamping, signing, and distribution templates. Load when editing packaging/*, Dockerfile*, docker-compose.yml, .github/workflows/, scripts/stamp_*.py, scripts/build_app_wheel.py, or docs/release.md / distribution.md / windows-signing.md.
area: infra
files:
  - packaging/app.spec
  - packaging/app.iss
  - packaging/agent.iss
  - packaging/app_entry.py
  - packaging/agent_entry.py
  - packaging/entitlements.plist
  - packaging/homebrew/
  - packaging/winget/
  - packaging/casaos/
  - packaging/proxmox/
  - packaging/unraid/
  - Dockerfile
  - Dockerfile.agent
  - docker-compose.yml
  - .github/workflows/
  - scripts/build_app_wheel.py
  - scripts/stamp_build_info.py
  - scripts/stamp_version.py
  - docs/release.md
  - docs/distribution.md
  - docs/windows-signing.md
---

# Packaging & release
## What it is

PyInstaller frozen apps/agents, native installers, Docker images, version
stamping, signing, and the rolling GitHub release (`release-X.Y.Z` plus the
moving `main-latest` pointer, `docs/release.md:1-8`).

## Ownership map

| File | Owns |
|---|---|
| `packaging/app.spec` | PyInstaller analysis: data files, hidden imports, frozen app exe. |
| `packaging/app_entry.py`, `agent_entry.py` | Frozen app/agent entry points. |
| `packaging/app.iss`, `agent.iss` | Windows Inno Setup installers + service/scheduled-task hooks. |
| `packaging/entitlements.plist` | macOS hardened-runtime entitlements (JIT/unsigned memory/library validation). |
| `packaging/{homebrew,winget,casaos,proxmox,unraid}/` | Per-channel distribution templates. |
| `Dockerfile`, `Dockerfile.agent`, `docker-compose.yml` | Container images + profiles (demo/solo/GPU/agent). |
| `.github/workflows/rolling-main.yml` | The release pipeline (version, build, publish). |
| `.github/workflows/macos-build.yml` | macOS app/agent `.pkg`, signing/notarization. |
| `.github/workflows/{ci,docker,gpu-e2e}.yml` | PR checks, GHCR, GPU smoke. |
| `scripts/stamp_version.py`, `stamp_build_info.py` | Version + component-commit stamping modules. |
| `scripts/build_app_wheel.py` | Universal source-payload wheel for non-git updates. |

Single sources of truth: `VERSION` is the floor (`docs/release.md:12-25`);
`scripts/stamp_version.py` is the only supported version writer
(`scripts/stamp_version.py:27-51`).

## Invariants & traps

- **The PyInstaller spec is the hidden-import surface.** `swap_gateway` is
  eager (`packaging/app.spec:22-24`), `farm_addons`/`routes` use
  `collect_submodules` (`:27-31`), `hf_xet` uses `collect_all` (`:35-41`).
  Any other dynamic package must be added here or it is missing at runtime.
- **Frozen builds never write into the bundle.** `app_entry.py` calls
  `ensure_runtime_layout()` (`packaging/app_entry.py:12-18`); data goes to
  the platform data dir or `LLAMA_FARM_DATA_DIR` (`docs/release.md:191-204`).
- **Both app and agent ship from every platform job** (`docs/release.md:48-61`),
  with **asset names as a contract** resolved by site/installers/updaters:
  `llama-rpc-farm_<v>_{amd64,arm64}.deb`, `..._macos-arm64.pkg`,
  `..._windows-x64-setup.exe`, `llama-rpc-farm-agent_<v>_*`, raw
  `llama-peer-agent-linux-*`, and the two `py3-none-any.whl` files
  (`docs/release.md:50-61`, `.github/workflows/rolling-main.yml:641-650`).
- **Component commits drive update prompts, not the release tag.** `prepare`
  computes app vs agent paths (`.github/workflows/rolling-main.yml:32-40`),
  `stamp_build_info.py` bakes them (`scripts/stamp_build_info.py:19-45`).
  New app-owned paths must be added to `APP_PATHS` or app-only changes will
  not prompt updates. Publish is gated on all builds (`docs/release.md:81-83`).
- **Linux pre-release checks are the test gate**: `py_compile`,
  `node --check`, `bash -n`, `pytest` (`.github/workflows/rolling-main.yml:114-117`).
- **macOS needs hardened runtime + entitlements**
  (`packaging/entitlements.plist:5-10`); the macOS build now fails closed when
  signing/notarization secrets are absent (override only with the
  `ALLOW_UNSIGNED_MACOS=1` repository variable) and verifies Developer ID,
  hardened runtime, stapled ticket, and `spctl --assess --type install`.
  UPX must stay off in `packaging/app.spec` because it invalidates Mach-O
  signatures/notarization. Windows signs inner exes/installers with SHA-256 +
  timestamp (`docs/windows-signing.md:98-106`).
- **The app wheel is a source payload**, not a pip library: `src`, `ui`,
  `peer_agent`, `scripts`, `packaging`, launchers
  (`scripts/build_app_wheel.py:17-22`). Keep that list current.

## Recipes

### Add a dynamically imported module to the frozen app

If it is under `farm_addons`/`routes` it is already collected; otherwise add
it to `hiddenimports`/`collect_all` (`packaging/app.spec:16-41`) and add any
data files to `datas` (`:7-13`). Build and launch the frozen binary with an
isolated `LLAMA_FARM_DATA_DIR` (`docs/release.md:182-189`).

### Bump / start a release line

Edit `VERSION` (MAJOR.MINOR.PATCH) to start a new line; the workflow computes
the next patch (`docs/release.md:12-25`). Never hand-edit the version fields
— run `python scripts/stamp_version.py X.Y.Z`. Update the distribution
checklist (winget SHA, GHCR tags, demo smoke) (`docs/distribution.md:107-114`).

### Change a native installer

Edit `packaging/app.iss`/`agent.iss`; filenames come from
`OutputBaseFilename` (`packaging/app.iss:20`, `packaging/agent.iss:20`), and
keep the `--install-service` + scheduled-task hooks
(`packaging/app.iss:39-45`, `packaging/agent.iss:32-38`). Confirm the Windows
workflow still finds `dist\*setup.exe`
(`.github/workflows/rolling-main.yml:508-549`).

### Add a distribution channel

Add `packaging/<channel>/`, a `docs/distribution.md` section + checklist row,
and — if it needs a release asset — the publish/upload list and release notes
in `rolling-main.yml` (`:641-650`).

## Persistence / config / secrets

- Version state: `VERSION`, `src/version.py`, `peer_agent/pyproject.toml`,
  `peer_agent/llama_peer_agent/__init__.py` (`scripts/stamp_version.py:12-15`).
- Generated (git-ignored): the two `build_info.py` modules
  (`scripts/stamp_build_info.py:19-20`); outputs in `dist/`, `agent-wheel/`,
  `build/`.
- Signing secrets are GitHub repository secrets only; never commit certs,
  passwords, or `.pfx`/`.p12` files (`docs/release.md:149-175`).

## Verify

```bash
.venv/bin/python -m py_compile scripts/stamp_version.py scripts/stamp_build_info.py scripts/build_app_wheel.py packaging/app_entry.py packaging/agent_entry.py
.venv/bin/python -m pytest tests/test_app_wheel.py tests/test_distribution_assets.py tests/test_component_updates.py -q
python3 -c "import yaml,sys; [yaml.safe_load(open(p)) for p in sys.argv[1:]]" docker-compose.yml packaging/casaos/docker-compose.yml packaging/winget/*.yaml
```
## Sync obligations

Release/version/distribution changes must update `docs/release.md` and
`docs/distribution.md`, plus the root `README.md` install section and the
sibling site's download/install blocks when install UX changes. See `AGENTS.md`.
