# Plugins addon

Farm-managed desktop plugins let an admin publish a trusted plugin catalog that
connected desktop companions sync and execute locally. Android and the web UI
do not execute plugins.

## Control plane

The **Addons → Plugins** tab is admin-only. It can:

- install from npm, a URL, a zip, or a local path
- install OpenCode-style packages (`package.json` + `main` exporting `setup`)
- enable/disable a plugin, edit timeout, download its zip
- manage shared farm commands
- expose `/api/addons/plugins/bundle` for companions

Plugins are trusted local Node code with the companion user's privileges. Only
install trusted plugins. `plugins_disabled` in the companion config can disable
IDs; tools time out after `timeout_ms` (default 60s).

## Runtime and compatibility

The companion installs plugin dependencies locally with its own Node/npm and
provides compatibility shims for `@opencode-ai/plugin` and
`@opencode-ai/sdk`. Supported subset: tools, commands, agents, providers,
storage, session IDs, context/prompt hooks, tool before/after hooks, core
session/message/permission/file events, worktree events, and native toasts.
Full OpenCode TUI/runtime features are not supported, and OpenCode itself is not
required.

Plugin tools are namespaced `plugin_<id>_<tool>`, appear only while the desktop
harness is connected, and go through the desktop permission policy.

## Per-key access

Plugin control routes are admin-only. Non-admin keys receive **no plugins by
default**. An admin can grant specific plugin IDs in the key editor; the
`/api/addons/plugins/bundle` response is filtered by that allowlist. This
default-deny behavior prevents legacy keys from inheriting the whole plugin
catalog.

## Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/addons/plugins` | admin | installed plugins |
| GET | `/api/addons/plugins/catalog` | admin | remote catalog |
| POST | `/api/addons/plugins/install` | admin | npm/url/path install |
| POST | `/api/addons/plugins` | admin | save plugin |
| POST | `/api/addons/plugins/import` | admin | upload zip |
| DELETE | `/api/addons/plugins/{id}` | admin | delete |
| GET | `/api/addons/plugins/{id}/download` | admin | download zip |
| GET | `/api/addons/plugins/bundle` | farm key | scoped companion bundle |
| GET | `/api/addons/plugins/client-config` | admin | client config snippet |
| GET/PUT | `/api/addons/commands` | admin | shared commands |
