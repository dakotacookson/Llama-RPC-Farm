"""Registry of the source text behind Qdrant document collections.

Vectors are a derived index: they depend on the embedding model each side
has. What syncs between a standalone Harness and a farm is the documents
(text + chunking parameters); each side re-embeds them into its own Qdrant
with its own model (memory_reindex). This SQLite registry is that source of
truth: ingest records every document it embeds, sync writes pulled documents
here marked dirty, and the re-indexer embeds dirty rows when Qdrant and an
embedding model are available.

``colls`` maps a local collection name to its *wire* name:
  * ``~name``  a personal collection (a standalone user's own; on a farm,
    ``<login>-name`` owned by that user),
  * ``name``   a shared farm collection, granted through memory pools.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from . import config

_LOCK = threading.RLock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  collection TEXT NOT NULL, doc_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '', content_hash TEXT NOT NULL DEFAULT '',
  chunk_size INTEGER NOT NULL DEFAULT 900, overlap INTEGER NOT NULL DEFAULT 120,
  updated REAL NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
  indexed_hash TEXT NOT NULL DEFAULT '', indexed_model TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (collection, doc_id));
CREATE TABLE IF NOT EXISTS colls (
  name TEXT PRIMARY KEY, wire TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0, backfilled INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS colls_wire ON colls(wire, owner);
"""
GONE = "gone"
_TOMB_KEEP = 90 * 86400


def _path() -> str:
    return os.path.join(config.config_dir(), "rag_docs.sqlite")


def conn() -> sqlite3.Connection:
    os.makedirs(config.config_dir(), exist_ok=True)
    c = sqlite3.connect(_path(), timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    return c


def _standalone() -> bool:
    try:
        import standalone
        return standalone.enabled()
    except Exception:  # noqa: BLE001
        return False


def coll(name: str) -> dict | None:
    with _LOCK:
        c = conn()
        try:
            r = c.execute("SELECT * FROM colls WHERE name=?", (name,)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()


def colls() -> list:
    with _LOCK:
        c = conn()
        try:
            return [dict(r) for r in c.execute("SELECT * FROM colls ORDER BY name")]
        finally:
            c.close()


def ensure_coll(name: str, wire: str = "", owner: str = "",
                backfilled: bool = True) -> dict:
    """Register a collection (kept if it already exists). A standalone
    profile's own collections are personal (``~name``); a farm's are shared
    unless ``owner`` is given."""
    if not wire:
        wire = ("~" + name) if _standalone() else name
    with _LOCK:
        c = conn()
        try:
            c.execute("INSERT OR IGNORE INTO colls (name, wire, owner, created, "
                      "backfilled) VALUES (?,?,?,?,?)",
                      (name, wire, owner, time.time(), 1 if backfilled else 0))
            c.commit()
            return dict(c.execute("SELECT * FROM colls WHERE name=?",
                                  (name,)).fetchone())
        finally:
            c.close()


def record_ingest(collection: str, texts: list, chunk_size: int,
                  overlap: int, model: str) -> None:
    """Called after a successful ingest: the vectors are current."""
    ensure_coll(collection)
    now = time.time()
    with _LOCK:
        c = conn()
        try:
            for d in texts:
                c.execute(
                    "INSERT OR REPLACE INTO docs (collection, doc_id, title, "
                    "source, text, content_hash, chunk_size, overlap, updated, "
                    "deleted, indexed_hash, indexed_model, error) VALUES "
                    "(?,?,?,?,?,?,?,?,?,0,?,?,'')",
                    (collection, d["doc_id"], d.get("title") or "",
                     d.get("source") or "", d.get("text") or "",
                     d["content_hash"], int(chunk_size), int(overlap), now,
                     d["content_hash"], model))
            c.commit()
        finally:
            c.close()


def put(collection: str, doc_id: str, data: dict, updated: float) -> None:
    """A document from sync: stored dirty, embedded later by the re-indexer."""
    from .ingest import content_hash
    text = str(data.get("text") or "")
    with _LOCK:
        c = conn()
        try:
            c.execute(
                "INSERT INTO docs (collection, doc_id, title, source, text, "
                "content_hash, chunk_size, overlap, updated, deleted) VALUES "
                "(?,?,?,?,?,?,?,?,?,0) ON CONFLICT(collection, doc_id) DO UPDATE "
                "SET title=excluded.title, source=excluded.source, "
                "text=excluded.text, content_hash=excluded.content_hash, "
                "chunk_size=excluded.chunk_size, overlap=excluded.overlap, "
                "updated=excluded.updated, deleted=0, error=''",
                (collection, doc_id, str(data.get("title") or "")[:300],
                 str(data.get("source") or "")[:2000], text, content_hash(text),
                 int(data.get("chunk_size") or 900),
                 int(data.get("overlap") or 120), float(updated)))
            c.commit()
        finally:
            c.close()


def delete(collection: str, doc_id: str, updated: float | None = None) -> None:
    with _LOCK:
        c = conn()
        try:
            c.execute("INSERT INTO docs (collection, doc_id, updated, deleted) "
                      "VALUES (?,?,?,1) ON CONFLICT(collection, doc_id) DO "
                      "UPDATE SET deleted=1, text='', updated=excluded.updated",
                      (collection, doc_id, float(updated or time.time())))
            c.commit()
        finally:
            c.close()


def drop_collection(collection: str) -> None:
    """The Qdrant collection was deleted: every document becomes a
    tombstone (already gone from the index)."""
    now = time.time()
    with _LOCK:
        c = conn()
        try:
            c.execute("UPDATE docs SET deleted=1, text='', updated=?, "
                      "indexed_hash=? WHERE collection=? AND deleted=0",
                      (now, GONE, collection))
            c.commit()
        finally:
            c.close()


def rows(collection: str) -> list:
    with _LOCK:
        c = conn()
        try:
            cutoff = time.time() - _TOMB_KEEP
            c.execute("DELETE FROM docs WHERE deleted=1 AND updated<? AND "
                      "indexed_hash=?", (cutoff, GONE))
            c.commit()
            return [dict(r) for r in c.execute(
                "SELECT collection, doc_id, title, source, content_hash, "
                "chunk_size, overlap, updated, deleted FROM docs WHERE "
                "collection=?", (collection,))]
        finally:
            c.close()


def text_of(collection: str, doc_id: str) -> str:
    with _LOCK:
        c = conn()
        try:
            r = c.execute("SELECT text FROM docs WHERE collection=? AND doc_id=?",
                          (collection, doc_id)).fetchone()
            return r[0] if r else ""
        finally:
            c.close()


def dirty() -> list:
    """Rows whose vectors are stale: changed text, or deleted but still
    indexed."""
    with _LOCK:
        c = conn()
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM docs WHERE (deleted=0 AND indexed_hash!=content_hash)"
                " OR (deleted=1 AND indexed_hash!=?) ORDER BY collection, updated",
                (GONE,))]
        finally:
            c.close()


def mark(collection: str, doc_id: str, indexed_hash: str, model: str = "",
         error: str = "") -> None:
    with _LOCK:
        c = conn()
        try:
            c.execute("UPDATE docs SET indexed_hash=?, indexed_model=?, error=? "
                      "WHERE collection=? AND doc_id=?",
                      (indexed_hash, model, error[:300], collection, doc_id))
            c.commit()
        finally:
            c.close()


def mark_error(collection: str, error: str) -> None:
    with _LOCK:
        c = conn()
        try:
            c.execute("UPDATE docs SET error=? WHERE collection=? AND "
                      "indexed_hash!=content_hash AND deleted=0",
                      (error[:300], collection))
            c.commit()
        finally:
            c.close()


def invalidate(collection: str) -> None:
    """The collection's index was rebuilt from scratch: re-embed all."""
    with _LOCK:
        c = conn()
        try:
            c.execute("UPDATE docs SET indexed_hash='' WHERE collection=? AND "
                      "deleted=0", (collection,))
            c.commit()
        finally:
            c.close()


def live_count(collection: str) -> int:
    with _LOCK:
        c = conn()
        try:
            return int(c.execute("SELECT COUNT(*) FROM docs WHERE collection=? "
                                 "AND deleted=0", (collection,)).fetchone()[0])
        finally:
            c.close()


def summary() -> dict:
    with _LOCK:
        c = conn()
        try:
            r = c.execute(
                "SELECT COUNT(*) AS docs, SUM(CASE WHEN (deleted=0 AND "
                "indexed_hash!=content_hash) OR (deleted=1 AND indexed_hash!=?) "
                "THEN 1 ELSE 0 END) AS pending, MAX(error) AS error FROM docs "
                "WHERE deleted=0 OR indexed_hash!=?", (GONE, GONE)).fetchone()
            return {"documents": int(r["docs"] or 0),
                    "pending": int(r["pending"] or 0),
                    "error": r["error"] or ""}
        finally:
            c.close()


def backfill(collection: str) -> int:
    """Record documents of a collection ingested before this registry
    existed, rebuilt from their chunks (once per collection)."""
    import asyncio

    from . import ingest, qdrant
    cr = coll(collection)
    if cr and cr.get("backfilled"):
        return 0
    ids, offset = set(), None
    for _ in range(1000):
        body = {"limit": 512, "with_payload": ["doc_id"], "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request("POST", f"/collections/{collection}/points/scroll",
                                  body, track=False)
        if st != 200 or not isinstance(data, dict):
            return 0  # unreachable: retry next time
        res = data.get("result") or {}
        for p in res.get("points") or []:
            did = (p.get("payload") or {}).get("doc_id")
            if did:
                ids.add(str(did))
        offset = res.get("next_page_offset")
        if offset is None:
            break
    n = 0
    for did in sorted(ids):
        with _LOCK:
            c = conn()
            try:
                have = c.execute("SELECT 1 FROM docs WHERE collection=? AND doc_id=?",
                                 (collection, did)).fetchone()
            finally:
                c.close()
        if have:
            continue
        try:
            doc = asyncio.run(ingest.reconstruct(collection, did))
        except Exception:  # noqa: BLE001
            doc = None
        if not doc or not doc.get("text"):
            continue
        ch = ingest.content_hash(doc["text"])
        with _LOCK:
            c = conn()
            try:
                c.execute(
                    "INSERT OR IGNORE INTO docs (collection, doc_id, title, source,"
                    " text, content_hash, updated, indexed_hash, indexed_model) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (collection, did, str(doc.get("title") or ""),
                     str(doc.get("source") or ""), doc["text"], ch, time.time(),
                     ch, str(doc.get("model") or "")))
                c.commit()
            finally:
                c.close()
        n += 1
    with _LOCK:
        c = conn()
        try:
            c.execute("UPDATE colls SET backfilled=1 WHERE name=?", (collection,))
            c.commit()
        finally:
            c.close()
    return n
