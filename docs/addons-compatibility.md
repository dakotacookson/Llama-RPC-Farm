# Addon compatibility

The Addons tabs call `GET /api/addons/compatibility` and show a banner for
anything unavailable on the current host. The matrix lives in
`src/farm_addons/compat.py`.

| Addon | Linux | macOS | Windows | ARM / Raspberry Pi |
|---|---|---|---|---|
| MCP servers | yes* | yes* | yes* | yes* |
| Skills | yes | yes | yes | yes |
| Prompts | yes | yes | yes | yes |
| Plugins | yes* | yes* | yes* | yes* |
| Memory / Qdrant | Docker | Docker Desktop | Docker Desktop | Docker, if the image supports ARM |
| Open Terminal | Docker | Docker Desktop | Docker Desktop | **not supported by default** (image is amd64-oriented) |
| Obsidian graph | auto on x86_64 | manual desktop app | manual desktop app | **automatic installer unsupported** |
| Agent terminal (PTY) | yes | yes | **no — unsupported; Open Terminal is only a Docker sandbox, not an agent coding UI** | yes on POSIX Linux |
| Cloud providers / Anthropic bridge | yes | yes | yes | yes |
| Backup / updates | yes | yes | yes | yes |

`*` MCP package availability depends on its runtime: `npx`, `uvx`, `pipx`,
Docker, `dnx`, or `mcpb`. Plugin execution also needs Node.js/npm on the
desktop companion; Android/web never execute plugins. The registry add flow
marks missing or unsupported runtimes per package.

Docker-backed addons require Docker Engine/Desktop to be installed and
running. The Addons banner reports this rather than failing later.
