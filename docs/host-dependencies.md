# Host dependencies (main machine)

The farm has three dependency scopes. This page is about the first one.

| Scope | Lives on | Resolved by |
|---|---|---|
| **Host dependencies** | the **main machine** (the one serving the UI/API) | `src/host_deps.py` (local, OS/distro/arch aware) |
| Fleet / engine dependencies | master + every peer | peer agent (`/api/tools/install`, llama.cpp/llama-swap installers) |
| Addon runtime dependencies | wherever the addon runs | Docker (`deps.py`), MCP package runtimes |

Host dependencies are the things the app itself needs on the machine it runs
on, independent of any peer: Python, Docker, Node.js, uv, pipx, and git. They are
detected and (where possible) installed for the **host OS, Linux distro family,
and CPU arch** — not for the peers.

## What is tracked

| id | Required by | Auto-install |
|---|---|---|
| `python` | core, engines, addons | no (the app runs on it; the installer owns it) |
| `docker` | Memory (Qdrant), Open Terminal, MCP docker runtime | yes (per OS/distro) |
| `node` | MCP npm runtime, companion plugins | yes |
| `uv` | MCP pypi runtime | yes |
| `pipx` | MCP pypi fallback | yes |
| `git` | source installs, model/engine updates | yes |

`docker` distinguishes *installed* (`present`) from *usable right now*
(`ready` = `docker info` succeeds). A stopped Docker daemon shows as not ready
with a "is the daemon running?" reason instead of silently hiding addons.

## API

| Method + Path | Purpose |
|---|---|
| `GET /api/host-deps` | Full report: platform, distro family, arch, per-dependency status, `missing` list |
| `GET /api/host-deps/{id}` | One dependency's status |
| `POST /api/host-deps/{id}/install` | Install one dependency; streams NDJSON (`{"event":"log"}` … `{"event":"done","ok":bool}`). Body `{"dry_run": true}` prints the command without running it. Admin key required. |

The compatibility matrix (`GET /api/addons/compatibility`) and the host
dependency report share the same Docker probe (`host_deps.docker_available()`),
so they cannot disagree.

## CLI

```bash
./farmctl deps                     # status table; MISSING rows show the install command
./farmctl deps --json              # machine-readable report
./farmctl deps --install docker    # OS-aware install, streamed
./farmctl deps --install node --dry-run
```

## Design notes

- Install recipes are **static registry strings** keyed by
  `windows | macos | debian | fedora | rhel | arch | suse | linux`. No user
  input is interpolated into a shell command, so the streaming runner adds no
  injection surface.
- Linux family is read from `/etc/os-release` (`ID`/`ID_LIKE`). Unknown
  families fall back to the generic "use your package manager / follow the
  upstream docs" note rather than guessing.
- Docker is the one dependency that cannot always be one-click: Linux needs
  sudo + a daemon, Docker Desktop on Windows/macOS may need a first-run
  sign-in/reboot, and the Open Terminal image is amd64-only. When auto-install
  cannot finish, the status row keeps the exact manual command and the project
  URL. Python/uv, Node, and git install unattended.
- This layer does **not** touch peers. Engine installs on peers remain the
  peer-agent path.
