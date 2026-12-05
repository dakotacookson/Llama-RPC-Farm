# Memory addons: RAG (Qdrant) + Graph (Obsidian) + Visualizer

The **Memory** tab hosts the farm's retrieval/memory stack:

- **RAG** — Qdrant vector databases, Docker-managed by the farm.
- **Graph** — Obsidian vaults via the desktop app's Local REST API.
- **Memory Visualize** — a 2D/3D explorer for Qdrant collections and
  Obsidian notes, with live "activity" firing.

Everything is gated by the caller's farm access key (see *Memory pools*).

## Requirements

| Provider | Requirement |
|---|---|
| Qdrant | Docker (daemon reachable). The farm pulls/runs `qdrant/qdrant`; it never installs Docker for you — the UI shows per-OS install links when missing. If you run the **farm itself in Docker**, mount the host Docker socket (`/var/run/docker.sock`) and include the Docker CLI in that image, or run the farm directly on the host. |
| Obsidian | The desktop app. On **Linux**, the farm downloads the official AppImage and runs it headless under **Xvfb** (install `xvfb`). On **macOS/Windows**, install the official `.dmg`/`.exe` on the farm host and point the provider at its binary. The vault needs the **Local REST API** community plugin (the farm enables it). |

## RAG — Qdrant

Provider page: **Memory → RAG**. The provider card opens the Qdrant panel.

- **Install / start / stop / restart / uninstall**. Uninstall removes the
  container but **keeps data** on the configured storage path.
- **Docker config** (collapsed accordion): container name, image, HTTP/gRPC
  ports, restart policy, bind host, service API key, storage dir, bind mode
  (`:z`, Linux only), extra `docker run` args, env. Save → Recreate to apply.
- Defaults to **loopback binding** and an auto-generated Qdrant service API
  key, so Qdrant is never exposed directly; clients talk to the farm proxy.
- **Collections**: list/create/delete; the visualizer samples points from
  them.

### Proxy only

All Qdrant access goes through the farm proxy — do **not** call Qdrant on
`:6333` directly:

```
POST /api/addons/qdrant/proxy
Authorization: Bearer <farm-key>
{"method":"POST","path":"/collections/<c>/points/search","body":{"vector":[...],"limit":5}}
```

The proxy is a full passthrough (any method/path/body/params, binary
snapshots, telemetry, etc.). It only answers when Qdrant is **installed and
running** (503 otherwise), enforces the key's collection grants, records
touched point IDs (and write bodies) for the visualizer, and bumps
`data_rev` on writes so open visualizers auto-refresh.

## Ingest (build a RAG collection)

Memory → RAG can also **ingest** content into a collection. Pick an embedding
model from the farm's **dynamic model list** (no hardcoded names), then feed
files, URLs, or raw text; the farm chunks, embeds through the OpenAI-compatible
`/v1/embeddings` endpoint, and upserts the vectors into Qdrant.

```http
GET  /api/addons/rag/embedding-models      # {models:[{id, likely_embedding}]}
POST /api/addons/rag/ingest
{
  "collection": "docs",
  "model": "nomic-embed-text-v1.5",
  "sources": [
    {"type": "file", "path": "/home/farmuser/notes.md"},
    {"type": "url",  "url": "https://example.com/article"},
    {"type": "text", "text": "...", "label": "pasted"}
  ],
  "chunk_size": 900, "overlap": 120, "distance": "Cosine"
}
GET  /api/addons/rag/collections/meta       # dim/distance/model/count per collection
```

- The embedding dimension is discovered by probing the selected model.
- **Dim guard:** if a collection was created with a different vector size or
  recorded model, the ingest is rejected instead of corrupting the collection.
- Per-collection metadata is stored in `config/farm_addons/addons.yaml`
  (`rag.collection_meta`). Ingest is admin-only.

### Chunk schema & full-document reconstruction

Ingest follows the usual Qdrant RAG best practices: chunks are self-describing
**chunk sets** that carry their hierarchy, and the embedded text includes the
heading path (not just the payload):

- Each chunk point payload has: `text`, `context` (previous+current+next
  window, so retrieval can return a wider passage), `source`, `title`,
  `doc_id`, `content_hash`, `chunk_index`, `chunk_count`, `start`, `end`,
  `headings` (heading lineage), `collection`, `model`.
- Chunks cover the whole document (with overlap) and are written with
  **deterministic point IDs**; re-ingesting a document first deletes its old
  `doc_id` chunks, so revisions can't leave stale tail chunks.
- Retrieval returns the small chunk plus its `context` and `doc_id`.
- **Reconstruct the full document** from its chunks (offsets de-duplicate the
  overlap):

```http
POST /api/assistant/memory/document
Authorization: Bearer <farm-key>
{"collection": "docs", "doc_id": "<payload doc_id>"}
```

Tables are embedded as text; PDFs/DOCX/XLSX are extracted to text before
chunking (never raw bytes).

## Graph — Obsidian

Provider page: **Memory → Graph**. The provider card opens the detail view.

- **Status / install / start / stop / uninstall**. Uninstall removes the app
  files but **keeps the vault**.
- Config: vault dir, REST port (27124), insecure port (27123), plugin API
  key, install dir/binary.
- `GET /api/addons/graph/obsidian/notes3d` returns the vault's notes and
  `[[wikilinks]]` laid out in 3D (used by the visualizer).
- There is **no farm proxy for Obsidian**. Its Local REST API is
  loopback-only on the farm host; client config shows how to use it locally.

### Activity without a proxy

Obsidian has no server-side event stream, and the vault may live on
SMB/CIFS where `inotify` does not work. The farm therefore runs a **poll
watcher** while Obsidian is running:

- **Reads:** polls `.obsidian/workspace.json` (`lastOpenFiles` + active
  leaf) and records opened notes.
- **Writes:** polls `.md` mtime/size and records created/modified notes.
- Changes bump `data_rev`, so an open visualizer re-renders automatically.

Disable with `FARM_OBSIDIAN_WATCH_DISABLE=1`. Caveat: this captures
"recently opened" and edits, not every internal read.

## Memory pools (access control)

Access keys grant **memory pools** — a flat list across providers:

- `"*"` — all pools (Qdrant collections + Obsidian vault).
- `["qdrant:hermes_md_docs", "obsidian:Obsidian"]` — only those.
- absent/empty — **no memory access** (the Memory tab is hidden for that
  identity unless admin).

Admins/console see everything; only admins can install/configure
providers. The Access tab presents a single **Memory pools** list with
*All pools* / *Selected only*. Legacy key fields (`memory`, `qdrant`) are
still parsed for compatibility.

`GET /api/addons/memory/access` reports what the current identity may use;
the UI hides the Memory tab and per-provider cards accordingly.

## Visualizer

**Memory → Memory Visualize**.

- **Layers** sidebar lists Qdrant collections and the Obsidian vault (only
  those the key may use). Check one or more; use **Max points** to cap.
- **View**: **Points** (projected point cloud with connecting lines) or
  **Brain** (3D wireframe brain with points on the cortical surface and
  faint connecting lines).
- **Focus / zoom-in**: click any node to zoom and centre on it and highlight
  its direct connections (its nearest-neighbour subgraph). A side panel lists
  the related nodes; click one to follow the link, or press **Esc** / the ✕
  button (or click empty space) to zoom back out. Works in both Views.
- **Point detail (double-click)**: double-click a node to open a modal with
  everything behind that point.
  - **Qdrant**: the chunk payload and, for RAG-ingested chunks, the whole
    source document rebuilt from `doc_id` with this chunk's byte range
    highlighted in place (so you can read it in context). Points without a
    `doc_id` show the chunk and payload only.
  - **Obsidian**: the full note text (the vault path is the point).
  - **Harness brain**: the record's text, kind, scope, origin, and timestamp.
  - Backed by `GET /api/addons/qdrant/collections/{name}/points/{id}/detail`,
    `GET /api/addons/graph/obsidian/note?path=`, and
    `GET /api/assistant/brain/record?id=`.
- **Activity**: when memory is touched, the base dims to a greyed accent
  and matching items light in the theme accent, bob/fire, then fade back to
  idle. Qdrant uses exact point IDs (proxy); Obsidian uses note paths
  (watcher). Direct unproxied Qdrant calls are not tracked.
- **Auto-refresh** (~1.8s debounce) when `data_rev` changes (Qdrant writes,
  Obsidian file changes), only while the visualizer is visible.

## Client configs

Both provider pages and the Skills page have **Client config** buttons
that generate copy-paste snippets:

- Qdrant: **proxy-only** instructions, examples, and a Python helper.
- Obsidian: farm `notes3d`/activity endpoints (Bearer farm key) plus Local
  REST API details for the farm host.

## Backup / restore

- Qdrant: its data lives on the configured storage path (bind mount).
  Removing the container with **Uninstall** keeps it; recreating with the
  same `storage_dir` recovers collections.
- Portable point export: scroll all points with vectors/payload to JSONL.
- Obsidian: the vault is ordinary files; back it up directly. Uninstall
  keeps it.
- The farm config lives in `config/farm_addons/addons.yaml` (`rag.qdrant`,
  `graph.obsidian`) — copy it for a full restore.

## Troubleshooting

- **503 from the Qdrant proxy** — container not installed/running; install
  and start it in Memory → RAG.
- **Docker missing** — UI shows per-OS links; Qdrant needs Docker.
- **Obsidian REST 401** — the plugin API key changed; save it in the
  Obsidian provider config or re-read it from the vault plugin data.
- **No glow for Qdrant** — only proxy calls are tracked; direct `:6333`
  calls are not.
- **CIFS vault** — read/write tracking uses polling (workspace.json +
  mtime); `inotify` is not used and is not required.
