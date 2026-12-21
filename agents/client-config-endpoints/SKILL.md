---
name: client-config-endpoints
description: The per-user Client config directory — GET /api/endpoints and the data-driven UI cards/snippets it feeds. Load before touching routes/endpoints.py, the client-config tab in app.js/index.html, or per-system client-config text.
area: api/client-config
files:
  - src/routes/endpoints.py
  - ui/static/app.js
  - ui/templates/index.html
  - docs/access.md
  - tests/test_addons_clients.py
---

# Client config endpoints — data-driven setup directory

`GET /api/endpoints` builds, for the calling identity, the list of systems that
are both configured and granted (llama-swap/OpenAI, Qdrant, MCP, Skills,
Obsidian, Terminal, Assistant), each with copyable `endpoints`, a per-system
`config_text`, and one all-in-one setup config. The UI renders cards purely from
that response.

## Ownership map

| File | Owns |
|---|---|
| `src/routes/endpoints.py` | `_capabilities`, `_qdrant/_mcp/_skills/_obsidian/_terminal/_llama`, `_system_text`, `_all_in_one`, the `/api/endpoints` handler. |
| `ui/static/app.js` | `loadEndpoints`, `_endpointsRender`, `_endpointCard`, `_endpointsOpenSystem/OpenAll`, `_endpointsSubtab`, modal copy/download. |
| `ui/templates/index.html` | `#tab-client-config`: `#endpoints-subtabs`, `#endpoints-list`, `#endpoints-pane-all`, `#endpoints-pane-connect`, `#endpoints-modal`. |
| `docs/access.md` | User-facing "Connect a client" guidance. |
| `src/access.py` | Grant resolution consumed by the builders (`request_qdrant_allow`, `request_memory_allow`, `current_key_record`, `session_user`). |

**Single source of truth:** the systems list is whatever `_capabilities` + the
`_*` builders return from live config/grants. The UI must never hardcode a card.

## Invariants & traps

- **Data-driven, never a hardcoded card list.** `endpoints()` iterates the
  builders and appends only non-None systems, then stamps `config_text`
  (`src/routes/endpoints.py:344-370`). Reintroducing a static system list in JS
  or HTML violates the AGENTS.md rule.
- **Only existent + granted systems appear.** Qdrant needs installed container
  and a non-empty grant (`_qdrant`, `:99-128`); Obsidian likewise
  (`:193-210`); Terminal needs an existing container (`:131-149`); MCP needs
  `allowed and enabled` servers (`:152-170`); Skills needs allowed slugs
  (`:173-190`). Empty → `None` → omitted.
- **llama-swap is only listed when a model capability exists.** `_llama`
  returns None when chat/vision/audio/embedding/decision are all empty and only
  then exposes `/v1`, `/v1/chat/completions`, `/v1/messages`, plus conditional
  embeddings/audio endpoints (`:213-235`).
- **URLs come from the request, not hardcoded.** `_urls` derives `base` from
  `request.base_url` and `gateway` from the request host + `GATEWAY_PORT`
  (`:31-36`).
- **Snippets use `<farm-key>` placeholders, never a real key.**
  `_all_in_one` rewrites `<your-key>` → `<farm-key>` and emits a
  machine-readable JSON config (`:238-341`); tests assert no raw key and no
  unfilled `<URL>` (`tests/test_addons_clients.py:11-12` — that test covers the
  addons_status snippet surface; keep the same placeholder discipline here).
- **Assistant is gated by `features.assistant_enabled()`** (`:356-365`).
- **UI must tolerate an empty systems list** — `_endpointsRender` shows a hint
  instead (`ui/static/app.js:8574-8584`). Cards are rendered from
  `s.endpoints`, `s.status`, `s.icon`, `s.description`.
- **The tab loads on activation**, `data-tab === "client-config"` →
  `loadEndpoints()` (`ui/static/app.js:462`); refresh button re-calls it
  (`:8614`).

## Recipes

### Add a new system to the directory

1. Write a `_<system>(...)` builder in `src/routes/endpoints.py` returning
   `None` unless installed **and** granted to this key, else a dict with
   `id`, `name`, `icon`, `description`, `endpoints` (via `_ep`).
2. Add it to the tuple in `endpoints()` (`:351-353`).
3. Add its branch to `_all_in_one`'s machine-readable `systems` map (`:260-283`)
   and, if useful, a section in the text body (`:294-317`).
4. No JS change is needed — the card renders from the response.
5. Update `docs/access.md`.

### Change what a system exposes

1. Edit that builder's `endpoints`/`config_text` inputs; `_system_text` is the
   shared copy/download body (`:70-96`).
2. Keep the `<farm-key>` placeholder; never embed a token.

### Remove a system

1. Delete its builder and tuple entry; remove its `_all_in_one` branch.
2. Confirm no UI reference expects its `id`.

## Persistence / config / secrets

Reads live config/grants via `config_loader`, `access`, and the
`farm_addons` managers (qdrant/graph/skills/terminal/mcp). It persists nothing.
Access keys are shown only as `<farm-key>`; Qdrant access keys are masked by the
addon layer. Client configs never put a key in a URL.

## Verify

```bash
.venv/bin/python -m py_compile src/routes/endpoints.py
node --check ui/static/app.js
.venv/bin/python -m pytest tests/test_addons_clients.py tests/test_farm_addons.py tests/test_memory_spaces.py
```

Manual: open User → Client config; confirm cards match granted systems, each
opens a `config_text`, All-in-one downloads one file, Connect tab loads clients.

## Sync obligations

User-facing: update `docs/access.md` and the sibling
`../llama-rpc-farm-site` docs page; mention endpoint changes in `docs/api.md`
if route shapes change.
