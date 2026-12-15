# Memory brain — tiers, provenance, and the write path

The **memory brain** is the Harness's long-term memory. Plain files are the
system of record; a SQLite full-text index is derived and rebuildable. The
board (`docs/kanban-board.md`) remains the durable truth for work in progress;
the brain remembers what happened, what is true, and what was decided.

It works with Qdrant and Obsidian installed, and without them.

## Goals

- **Compounding**: finished work and explicit facts become recallable, so the
  system gets more useful with use.
- **Purity**: deterministic IDs, supersession, provenance, redaction, and a
  hard promotion gate instead of silent drift.
- **No hidden state**: every memory surface is a readable file an operator can
  open, edit, or delete.
- **Optional backends**: Qdrant and Obsidian are accelerators, never a
  dependency for the core path.
- **Gated**: a worker never reads the principal's private memory, and only
  trusted interactive content can become a durable fact.

## Tiers

| Tier | What | Where | Loaded |
|---|---|---|---|
| Working | live turn, todos, card state, contract | process + board | always |
| Curated core | small, labelled blocks (charter, human, open loops, watchlist) | `core/*.md` | always (budgeted) |
| Episodic | what happened: run/card summaries, flushed context | `episodes/YYYY-MM-DD.jsonl` | on recall |
| Semantic | durable facts/preferences/decisions | promoted; index | on recall |
| Procedural | skills/roles that worked | Skills store | on demand |
| Graph | entities and links | Obsidian (optional) | on recall |
| Executive | the chief's private operating picture | planned | always (bounded) |

## Files

Per owner (sanitized to `[A-Za-z0-9_-]`), under
`<data>/config/farm_addons/memory/<owner>/`:

```
core/<label>.md                  curated core blocks (human-editable markdown)
core/.history/<label>-<ts>.md    pre-image written before every core_set
episodes/YYYY-MM-DD.jsonl        append-only episode records, one JSON per line
index.sqlite3                    derived FTS5 index (rebuildable)
```

`FARM_MEMORY_DIR` overrides the root (tests and alternate profiles).
`src/farm_addons/memory_brain.py` owns the store; it does not import
`qdrant`/`obsidian` so it always loads.

## Provenance

Every record carries:

- **origin** — `owner` (the principal typed it), `agent` (derived from owner
  content), `untrusted` (web/tool output), `system` (runtime/heartbeat/cron).
- **session** — `interactive`, `run`, `cron`, `heartbeat`, `system`.
- **created** — observed timestamp; **ttl** for expiry.
- **supersedes / superseded_by** — the lineage key that lets newer facts
  replace older ones instead of accumulating beside them.

### The structural promotion gate

`fact`, `preference`, and `decision` are **durable/promotable only when**
`origin in {owner, agent}` **and** `session == interactive`. Untrusted/system
content and `run`/`cron`/`heartbeat` sessions are written to the episode log
for auditability but are **never indexed**: no amount of later recall can
promote them. This is a code gate, not a prompt instruction.

`episode` and `note` are always stored (they are evidence, provenance-tagged).

Redaction runs at the write boundary (`sk-`, `hf_`, `github_pat_`, `ghp_`,
`Bearer`), so a secret never reaches the file or index.

## Scopes

Records are tagged `private:<principal>`, `run:<run_id>`, `board:<board_id>`,
`team:<role>`, or `org:<owner>`. Retrieval is filtered by scope:

- the **main chat** searches `private + org`;
- **sub-agents** search `org + team` only — never `private`;
- an empty scope set returns nothing (default-deny).

Callers without an identifiable owner (scripts/tests) keep the legacy Qdrant
path, and the old per-user collection stays readable for migration.

## Recall

Two lanes, cheap first:

1. **Rule-based (zero model calls).** SQLite FTS5 candidates, filtered by
   scope, supersession, and TTL. Ranking is
   `relevance × recency × importance`, with importance assigned at write
   time. Recency fades episodes and notes with a 30-day half-life; facts,
   preferences and decisions do not fade (they last until superseded or
   expired). Tokens cover every script: CJK text is split into character
   pairs, and common English stopwords ("is", "the") are ignored unless the
   query has nothing else.
   **Vector lane:** with an embedding model set and **vector recall** on
   (default), each query also embeds up to 32 not-yet-embedded active
   records (stored in the brain index as `mem_vec`, keyed by record and
   model) and adds cosine matches as their own lane, fused with the word
   search by RRF. Tunables: `FARM_MEMORY_VECTOR_TIMEOUT` (8 s),
   `FARM_MEMORY_VECTOR_BATCH` (32). Each lane fails on its own; one broken
   lane never empties the others. The legacy vector collection is only mixed in for
   the main chat when the file brain returned no hits. It is best-effort,
   short-timeout, and never blocks a file-backed result.
2. **Deep lane (implemented).** When the index misses, `deep_recall` scans the
   raw episode files (scope-filtered) — the durable history, not just the
   derived index. A model-summarizer escalation can be layered on top.

## Temporal entity graph (derived)

`remember(..., subject=, predicate=, object=, valid_from=, valid_to=)` also
writes a **bi-temporal edge** into the derived SQLite graph
(`entities`, `entity_aliases`, `fact_edges`). A newer fact for the same
subject+predicate closes the prior edge (`valid_to`, `superseded_by`) and the
`mem` row, so:

- `recall(..., as_of=T)` answers "what was true at T";
- `graph_recall(owner, query, as_of=T, hops=N)` returns temporal/entity facts,
  with 1–2 hop expansion over the edge graph;
- `search_memory` accepts an optional `as_of` (ISO date/time) so chat can ask
  “what was true then”, not only “now”;
- `rebuild_index()` rebuilds the graph from the file store.

The graph is **derived**, never the source of truth. Plain facts still work;
structured fields are what populate the graph (the LLM extractor will supply
them later).

## Reranker (optional)

`src/farm_addons/rerank.py` uses a tiny local cross-encoder when present:
`FARM_RERANK_MODEL` → a directory with `model.onnx` + `tokenizer.json`
(recommended `cross-encoder/ms-marco-MiniLM-L-6-v2`, ~90 MB). It is lazy, CPU,
and optional; if absent it falls back to a deterministic lexical reranker.
Retrieval can fuse FTS + deep + graph with Reciprocal Rank Fusion and rerank
the top candidates. No model is vendored.

**Enable it**

- **Per user:** Harness → Settings → Memory → **rerank recall** (and
  **temporal graph** for the as-of entity lane). The pane shows
  `reranker: ONNX`, `reranker: lexical fallback`, or `reranker: off · ready`.
- **Server (admin), no bundled weights:** `onnxruntime` and `tokenizers` are in
  `requirements.txt`, but the model is fetched on demand. In **Settings →
  Memory**, click **Download ONNX model** (admin only), or
  `POST /api/assistant/brain/rerank/download` (`{force:true}` to refresh). It
  downloads the pre-exported `Xenova/ms-marco-MiniLM-L-6-v2` ONNX (~91 MB) into
  `config/farm_addons/rerank` and reloads; upstream licensing applies. Or drop
  in `model.onnx` + `tokenizer.json` yourself / set `FARM_RERANK_MODEL`.

  No model? The lexical fallback keeps the toggle working with zero extra
  footprint. Rerank is applied to `search_memory` candidates after RRF; it is
  not a per-write cost.
- **API:** `POST /api/assistant/settings` with
  `{"settings":{"memory_rerank":true,"memory_graph":true}}`;
  `GET /api/assistant/brain` returns `retrieval.rerank_mode`.
- **Evals:** `scripts/memory_eval.py --rerank --graph` measures the lanes.

## Fact extraction (episodes → structured facts)

A background pass turns trusted episodes (board/run/sub-agent history) into
structured facts so the temporal graph works from normal chat:

- Runs hourly from the Chief tick (plus a sweep over Assistant owners); also
  **Settings → Memory → Extract facts**, tool `brain_extract`, or
  `POST /api/assistant/brain/extract`. The **Extraction model** picker in
  Settings → Memory chooses the model (default: Same as chat). The Dream
  model defaults to Same as extraction. Either can be a harness model
  (`harness:<backend>[:model]`): it runs as a one-shot session in an empty
  temp folder with no farm MCP tools and every permission refused.
- Reads only `origin in {owner, agent}` episodes; writes `origin=agent`,
  `session=consolidation` facts at `org:<owner>` through the same gate,
  dedupe/supersede, and budget. Untrusted/system content is never read.
- The model returns strict JSON (`subject/predicate/object/statement/
  confidence/valid_from/valid_to/evidence`); confidence below 0.55 is dropped.
- `save_memory` also accepts optional `subject`, `predicate`, `object`,
  `valid_from`, `valid_to` for explicit temporal facts.

## Core blocks

`core_set(owner, label, value)` writes an atomic file, copies the previous
version into `.history/`, and enforces a hard character limit
(`charter` 4000, `human` 3000, `open_loops` 4000, `watchlist` 2000; others
4000). Overflow raises `ValueError` — it is never a silent drop. The model
must consolidate or remove entries to make room.

## Compaction contract

Context compaction never mutates the stored chat. The main chat persists a
rolling summary on the chat record. Sub-agents compact on **whole turns** (an
assistant `tool_calls` turn is never separated from its `tool` results) and
**flush the dropped prefix to episodic memory first** (`session=run`,
non-promotable). A bounded copy is also kept on the agent record.

## Optional backends

- **Qdrant** — a derived vector index. `memory_backends.qdrant_sync` rebuilds it
  explicitly from the files (proxy-only, dimension-aware via
  `src/farm_addons/ingest.py`); `qdrant_import` copies a legacy collection into
  the file store. It is not on the hot write path, so no per-turn embedding.
- **Obsidian** — `memory_backends.obsidian_write` mirrors each episode into
  `Memory/<owner>/<date>.md` when `FARM_MEMORY_OBSIDIAN=1` and a vault is
  configured. Optional; the vault is the operator's surface.

Absence of either degrades recall quality, never the turn.

## Write path

- **Main chat** — explicit `save_memory` becomes a private durable fact.
- **Board** — `complete_card`, `apply_verdict`, `land_card`, and `fail_card`
  append episodic records (scope `board:<id>`, `session=run`).
- **Agent bus** — each message is persisted as a run episode (`run:<run_id>`).
- **Sub-agents** — recall only; no durable writes.
- **Chief** — directives are private decisions plus standing orders; its tick
  consolidates memory hourly.
- **Scopes** — an access key's `memory_scopes` narrows what a caller may read
  or write (exact name or `prefix:*`); default-deny inside the granted set.
- **Learned skills** — `assistant_learning` stages candidates from successful
  episodes and promotes them through a structural gate (explicit, not automatic).
- **Remaining** — a behavioural (model-scored) evaluation for learned skills
  and quality metrics over recall.

## UI surfaces

- **Harness → Settings → Memory** — file-store stats, per-owner/per-model token
  budget, granted scopes, "Rebuild Qdrant index", "Import legacy".
- **Farm Addons → Skills** — "Learned skill candidates" (scanned
  automatically) with Promote/Dismiss, next to the installed skills.
- **Farm Addons → Memory** — the provider/visualizer hub. It shows a read-only
  Harness brain card and notes that Qdrant is a derived index and Obsidian a
  mirror.

## Migration

Existing data lives in `<login>-assistant-farm` (Qdrant). The brain starts
empty and the main chat still merges legacy results; a one-shot
`rebuild_index`/import can copy the old collection into episodic files and
re-index without changing the API.

## Non-goals

- Not a replacement for the board's task truth.
- No automatic embedding or recall on every turn.
- No cross-owner reads, and no agent-writable durable memory in this phase.

## See also

- `docs/assistant.md` — chat, sub-agents, compaction
- `docs/memory-addons.md` — Qdrant/Obsidian providers and the visualizer
- `docs/kanban-board.md` — the durable board
- `src/farm_addons/memory_brain.py`, `tests/test_memory_brain.py`
