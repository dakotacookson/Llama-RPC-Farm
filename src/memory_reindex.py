"""Keep each side's Qdrant index in step with its synced memory.

What syncs is source data: brain records (SQLite + JSONL), Obsidian notes
(files) and Qdrant *documents* (the rag_docs registry). Vectors depend on
the embedding model each side has, so they are rebuilt locally:

* rag documents: every registry row whose text changed since it was last
  embedded (or that was deleted) is re-embedded into / removed from this
  side's collection. A collection the sync manages is rebuilt from scratch
  when this side's model differs from the one that built it.
* brain: the user's brain collection is re-synced (memory_backends.
  qdrant_sync) when the set of active/superseded records changed.

Runs in a background thread: after every sync round that applied memory
changes (sync_core.apply -> kick), every few minutes (so a Qdrant or
embedding provider that comes back online catches up), and on demand from
Settings > Local. Never blocks sync, and does nothing without Qdrant.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time

_log = logging.getLogger("memory_reindex")
INTERVAL = 180.0
_COND = threading.Condition()
_PENDING: dict = {}   # owner -> (owner, key) brain jobs
_RAG_DIRTY = [True]
_THREAD = None
# one pass at a time: the background loop, sync wake-ups and "Re-index now"
# would otherwise embed the same documents twice and race on the state file
_RUN_LOCK = threading.Lock()
STATUS: dict = {"qdrant": None, "last": 0.0, "error": "", "indexed": 0,
                "brain": {}}


def _standalone() -> bool:
    try:
        import standalone
        return standalone.enabled()
    except Exception:  # noqa: BLE001
        return False


def qdrant_up() -> bool:
    from farm_addons import qdrant
    st, _ = qdrant.request("GET", "/collections", track=False, timeout=5)
    return st == 200


def kick(ident=None) -> None:
    """Something changed: re-index soon (non-blocking)."""
    with _COND:
        _RAG_DIRTY[0] = True
        if ident is not None and getattr(ident, "key", ""):
            _PENDING[ident.owner] = (ident.owner, ident.key)
        _COND.notify()
    start()


# ----------------------------------------------------------------- models

async def _default_model() -> str:
    """This side's embedding model for synced documents."""
    from farm_addons import config, ingest, local_embed
    cfg = (config.load().get("rag") or {}).get("sync_embedding_model")
    if cfg:
        return str(cfg)
    if _standalone():
        if local_embed.available():
            return local_embed.MODEL_ID
        return ""
    try:
        models = await ingest.embedding_models()
    except Exception:  # noqa: BLE001
        return ""
    likely = [m["id"] for m in models if m.get("likely_embedding")]
    return likely[0] if likely else ""


def _managed(name: str) -> bool:
    """Collections this side may drop and rebuild: everything on a local
    Harness; on a farm only users' personal synced collections."""
    if _standalone():
        return True
    from farm_addons import rag_docs
    c = rag_docs.coll(name)
    return bool(c and c.get("owner"))


# ----------------------------------------------------------------- work

async def _rag_once() -> int:
    from farm_addons import config, qdrant, rag_docs
    rows = rag_docs.dirty()
    if not rows:
        return 0
    by_coll: dict = {}
    for r in rows:
        by_coll.setdefault(r["collection"], []).append(r)
    done = 0
    for name, items in by_coll.items():
        gone = [r for r in items if r["deleted"]]
        for r in gone:
            st, _ = qdrant.request(
                "POST", f"/collections/{name}/points/delete?wait=true",
                {"filter": {"must": [{"key": "doc_id",
                                      "match": {"value": r["doc_id"]}}]}},
                track=False)
            if st in (200, 404):
                rag_docs.mark(name, r["doc_id"], rag_docs.GONE)
                done += 1
        if _managed(name) and rag_docs.live_count(name) == 0:
            if gone:
                qdrant.delete_collection(name)
                config.set_rag_collection_meta(name, {})
            continue
        live = [r for r in items if not r["deleted"]]
        if not live:
            continue
        meta = config.rag_collection_meta().get(name) or {}
        managed = _managed(name)
        # the model that built this collection first; a managed collection
        # falls back to this side's default (and is rebuilt with it)
        models = [m for m in dict.fromkeys(
            [meta.get("model") or "", await _default_model() if managed
             or not meta.get("model") else ""]) if m]
        if not models:
            rag_docs.mark_error(name, "no embedding model on this side: "
                                + ("download on-device embeddings in Settings"
                                   " > Local" if _standalone() else
                                   "set rag.sync_embedding_model"))
            continue
        for i, model in enumerate(models):
            if i:  # switching model: every document is re-embedded
                rag_docs.invalidate(name)
            todo = [r for r in rag_docs.dirty()
                    if r["collection"] == name and not r["deleted"]]
            ok, err = await _embed_docs(name, model, todo, managed and i > 0)
            if ok is not None:
                done += ok
                break
            rag_docs.mark_error(name, err)
            STATUS["error"] = f"{name}: {err}"[:300]
    return done


async def _embed_docs(name, model, rows, recreate):
    """(count, '') on success, (None, error) on failure."""
    from farm_addons import ingest, rag_docs
    groups: dict = {}
    for r in rows:  # one call per chunking setup
        groups.setdefault((r["chunk_size"], r["overlap"]), []).append(r)
    n = 0
    for (size, overlap), docs in groups.items():
        payload = [{"doc_id": r["doc_id"], "source": r["source"],
                    "title": r["title"], "text": r["text"]} for r in docs]
        try:
            await ingest.index_docs(name, model, payload, size, overlap,
                                    recreate=recreate or _managed(name))
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"[:300]
        for r in docs:
            rag_docs.mark(name, r["doc_id"], r["content_hash"], model)
            n += 1
    return n, ""


def _fingerprint(owner: str) -> str:
    from farm_addons import memory_brain
    ids = sorted(str(r.get("id")) for r in memory_brain.active_records(owner))
    gone = sorted(memory_brain.inactive_ids(owner))
    return hashlib.sha256(json.dumps([ids, gone]).encode()).hexdigest()


def _state_path() -> str:
    from farm_addons import config
    d = os.path.join(config.config_dir(), "sync")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, "reindex.json")


def _load_state() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(s: dict) -> None:
    p = _state_path()
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(s, f)
    os.replace(p + ".tmp", p)


async def _brain_once(owner: str, key: str) -> dict:
    """Re-sync the user's brain collection when their records changed.

    On a farm only a collection the user already has is maintained (Qdrant
    memory is opt-in there); a local Harness with Qdrant installed always
    keeps one."""
    from farm_addons import local_embed, memory_backends, qdrant
    from routes import assistant as A
    settings = A._load_settings(owner, key)
    coll = str(settings.get("collection") or "") or \
        memory_backends.default_collection(owner)
    model = str(settings.get("embedding_model") or "")
    if not model and _standalone() and local_embed.available():
        model = local_embed.MODEL_ID
    if not model:
        return {"skipped": "no embedding model"}
    if not _standalone() and coll not in set(qdrant.collections()):
        return {"skipped": "no brain collection"}
    fp = _fingerprint(owner)
    st = _load_state()
    prev = (st.get("brain") or {}).get(owner) or {}
    if prev.get("fp") == fp and prev.get("model") == model \
            and prev.get("coll") == coll:
        return {"skipped": "unchanged"}
    res = await memory_backends.qdrant_sync(owner, collection=coll, model=model)
    if res.get("error"):
        if "dimension mismatch" in res["error"]:  # new model: rebuild
            qdrant.delete_collection(coll)
            res = await memory_backends.qdrant_sync(owner, collection=coll,
                                                    model=model)
        if res.get("error"):
            return res
    st.setdefault("brain", {})[owner] = {"fp": fp, "model": model,
                                         "coll": coll, "at": time.time()}
    _save_state(st)
    return res


def run_once() -> dict:
    """One pass (also callable from tests and Settings > Local). A call made
    while another pass runs waits for it, then does its own (cheap: work the
    other pass finished is skipped)."""
    with _RUN_LOCK:
        return _run_once()


def _run_once() -> dict:
    out = {"qdrant": False, "indexed": 0, "brain": {}}
    try:
        up = qdrant_up()
    except Exception:  # noqa: BLE001
        up = False
    STATUS["qdrant"] = up
    out["qdrant"] = up
    with _COND:
        jobs = list(_PENDING.values())
        _PENDING.clear()
        _RAG_DIRTY[0] = False
    if not up:
        with _COND:  # keep the brain jobs for when Qdrant is back
            for owner, key in jobs:
                _PENDING.setdefault(owner, (owner, key))
        return out
    try:
        out["indexed"] = asyncio.run(_rag_once())
        STATUS["indexed"] = out["indexed"]
    except Exception as e:  # noqa: BLE001
        STATUS["error"] = f"{type(e).__name__}: {e}"[:300]
        _log.warning("rag reindex failed: %s", e)
    for owner, key in jobs:
        try:
            res = asyncio.run(_brain_once(owner, key))
        except Exception as e:  # noqa: BLE001
            res = {"error": f"{type(e).__name__}: {e}"[:300]}
        out["brain"][owner] = res
        STATUS["brain"][owner] = res
    STATUS["last"] = time.time()
    return out


def _loop():
    while True:
        with _COND:
            if not _RAG_DIRTY[0] and not _PENDING:
                _COND.wait(timeout=INTERVAL)
            _RAG_DIRTY[0] = True  # periodic pass: Qdrant may be back
        try:
            run_once()
        except Exception as e:  # noqa: BLE001
            _log.warning("reindex pass failed: %s", e)
        time.sleep(2.0)  # debounce bursts of sync rounds


def start() -> None:
    global _THREAD
    if os.environ.get("FARM_MEMORY_REINDEX", "1") == "0":
        return
    if _THREAD is not None and _THREAD.is_alive():
        return
    _THREAD = threading.Thread(target=_loop, name="memory-reindex", daemon=True)
    _THREAD.start()


def start_if_needed() -> None:
    """At startup: resume indexing work a restart interrupted."""
    try:
        from farm_addons import config, rag_docs
        if os.path.exists(os.path.join(config.config_dir(), "rag_docs.sqlite")) \
                and rag_docs.dirty():
            start()
    except Exception:  # noqa: BLE001
        pass


def status() -> dict:
    try:
        from farm_addons import rag_docs
        docs = rag_docs.summary()
    except Exception:  # noqa: BLE001
        docs = {}
    return {"qdrant": STATUS["qdrant"], "last": STATUS["last"],
            "error": STATUS["error"], "documents": docs}
