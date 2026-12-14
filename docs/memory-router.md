# Federated memory router

The Harness now has a policy layer in `src/farm_addons/memory_router.py` for
the file brain, Obsidian notes, and Qdrant-backed memory.

## Lanes

| Lane | Owns | Availability |
|---|---|---|
| `brain` | Preferences, personal facts, decisions | Always |
| `notes` | Research, docs, admin notes, todos | Obsidian vault configured |
| `code` | Codebase/workspace retrieval | Qdrant + registered git workspace |

Unavailable lanes are never selected. Brain and notes work without Qdrant.

## Routing

1. Deterministic keyword rules classify clear requests.
2. Clear requests use the selected lane immediately.
3. Ambiguous requests call the configured decision model with the available
   lanes as options. If it is unsure, the **Memory routing model** setting
   (or `FARM_MEMORY_FALLBACK_MODEL`) is asked next. It is off by default:
   no model is loaded just to route.
4. Decision confidence ≥ `0.55` selects that lane.
5. Lower confidence falls back to **all available lanes**.
6. A decision-model failure falls back to the deterministic route.

The router adds brain, notes, and a registered code lane to `search_memory`.
Qdrant remains optional; when a code index is registered, the code lane is
searched automatically.

## Tools

- `search_memory` — brain + notes, plus Qdrant when configured.
- `save_memory` — durable personal facts/preferences in the brain.
- `save_note` — Markdown research/admin notes in the Obsidian vault. Offered
  only when a vault is configured and never to sub-agents.
- `index_codebase` — index a farm-host git workspace into Qdrant. Requires an
  explicit workspace path; validates the git root, filters secrets/ignored
  files, and registers the collection for automatic code recall.

## Notes layout

`save_note` writes under:

```text
<vault>/Memory/<owner>/notes/YYYY-MM-DD-<slug>.md
```

Existing notes receive a `## Update` section instead of being overwritten.
Notes include `owner`, `created`, and `farm-memory` tags in frontmatter.

## Codebase index

`index_codebase` stores the collection, workspace, git HEAD, model, and file
count in `config/farm_addons/code_index.json`. The next `search_memory` can
then route to the code lane without the model naming a collection.

## Next phases

- Index Obsidian notes into the notes lane instead of scanning on demand.
- Add symbol-aware code chunks and repo/branch metadata.
- Add the read-only combined graph projection for the visualizer.
- Record router precision, fallback rate, and per-lane recall metrics.
