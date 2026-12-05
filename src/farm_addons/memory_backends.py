"""Optional memory backends: Qdrant derived index and Obsidian mirror.

The file store (``memory_brain``) is the source of truth. These helpers are
explicit, best-effort, and degrade to a no-op when a provider is absent.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone

from . import ingest, memory_brain, obsidian, qdrant

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe(value):
    return _SAFE.sub("-", str(value or "")).strip("-_")[:100] or "user"


def default_collection(owner):
    return _safe(owner) + "-assistant-farm"


def _collection_dim(info):
    """Vector size from a Qdrant collection-info response, or None."""
    try:
        params = ((info or {}).get("result") or {}).get("config", {}).get(
            "params", {})
        vectors = params.get("vectors")
        if isinstance(vectors, dict):
            if "size" in vectors:
                return int(vectors.get("size") or 0)
            for value in vectors.values():
                if isinstance(value, dict) and value.get("size"):
                    return int(value["size"])
    except (TypeError, ValueError, AttributeError):
        return None
    return None


async def qdrant_sync(owner, *, collection="", model="", scopes=None,
                      kinds=None, limit=2000):
    """(Re)index active records into Qdrant through the farm proxy."""
    if not model:
        raise ValueError("embedding model is required")
    coll = str(collection or default_collection(owner))
    # Only active records: the derived index must not resurrect superseded
    # facts or expired entries.
    records = memory_brain.active_records(owner, scopes=scopes, kinds=kinds)
    records = records[:max(1, min(int(limit or 2000), 10000))]
    if not records:
        return {"synced": 0, "collection": coll}
    vectors = await ingest.embed_texts(model, [r.get("text") or "" for r in records])
    dim = len(vectors and vectors[0] or [])
    if not dim:
        return {"synced": 0, "collection": coll}
    existing = set()
    try:
        existing = set(qdrant.collections())
    except Exception:  # noqa: BLE001
        pass
    if coll not in existing:
        created = qdrant.create_collection(coll, dim, "Cosine")
        st = (created[0] if isinstance(created, (tuple, list)) and created
              else 200)
        if st not in (200, 201):
            return {"synced": 0, "collection": coll,
                    "error": f"create failed ({st})"}
    else:
        st, info = qdrant.collection_info(coll)
        existing_dim = _collection_dim(info) if st == 200 else None
        if existing_dim and existing_dim != dim:
            return {"synced": 0, "collection": coll,
                    "error": (f"dimension mismatch: collection {existing_dim}"
                              f", model {dim}")}
    points = []
    for rec, vec in zip(records, vectors):
        if not vec:
            continue
        points.append({"id": rec["id"], "vector": vec,
                       "payload": {"text": rec.get("text") or "",
                                   "context": rec.get("text") or "",
                                   "source": rec.get("source") or "memory-brain",
                                   "doc_id": rec["id"],
                                   "scope": rec.get("scope"),
                                   "kind": rec.get("kind"),
                                   "origin": rec.get("origin"),
                                   "created": rec.get("created")}})
    synced = 0
    for i in range(0, len(points), 128):
        st, _body = qdrant.request(
            "PUT", f"/collections/{coll}/points?wait=true",
            {"points": points[i:i + 128]})
        if st in (200, 201, 202):
            synced += len(points[i:i + 128])
    # Prune points for records that are now superseded/expired.
    deleted = 0
    stale = memory_brain.inactive_ids(owner, scopes=scopes, kinds=kinds)
    for i in range(0, len(stale), 256):
        st, _b = qdrant.request(
            "POST", f"/collections/{coll}/points/delete?wait=true",
            {"points": stale[i:i + 256]})
        if st in (200, 201, 202):
            deleted += len(stale[i:i + 256])
    return {"synced": synced, "deleted": deleted, "collection": coll}


def qdrant_import(owner, *, collection, model="", limit=5000):
    """Copy a legacy collection's text payloads into the brain as facts."""
    coll = str(collection or "").strip()
    if not coll:
        raise ValueError("collection is required")
    imported = 0
    offset = None
    while imported < max(1, int(limit or 5000)):
        body = {"limit": 128, "with_payload": True, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, resp = qdrant.request(
            "POST", f"/collections/{coll}/points/scroll", body)
        if st != 200 or not isinstance(resp, dict):
            break
        result = resp.get("result") or {}
        points = result.get("points") or []
        if not points:
            break
        for point in points:
            payload = point.get("payload") or {}
            text = str(payload.get("text") or payload.get("context") or "").strip()
            if not text:
                continue
            try:
                memory_brain.remember(
                    owner, scope="private:" + str(owner), kind="fact",
                    text=text, origin="agent", session="interactive",
                    importance=6, source="legacy-qdrant",
                    card_id=str(payload.get("card_id") or ""),
                    run_id=str(payload.get("run_id") or ""))
                imported += 1
            except Exception:  # noqa: BLE001
                continue
            if imported >= int(limit or 5000):
                break
        offset = result.get("next_page_offset")
        if offset is None:
            break
    return {"imported": imported, "collection": coll}


def obsidian_write(owner, rec):
    """Append one episode to a human-readable note in the Obsidian vault."""
    try:
        settings = obsidian.settings()
    except Exception:  # noqa: BLE001
        return None
    vault = str(settings.get("vault_dir") or "").strip()
    if not vault or not os.path.isdir(vault):
        return None
    day = datetime.fromtimestamp(
        float(rec.get("created") or time.time()), tz=timezone.utc
    ).strftime("%Y-%m-%d")
    folder = os.path.join(vault, "Memory", _safe(owner))
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, day + ".md")
        header = "" if os.path.exists(path) else (
            f"# Memory — {_safe(owner)} — {day}\n\n")
        block = (
            f"## {rec.get('kind') or 'note'} · {rec.get('scope') or ''}\n"
            f"- id: `{rec.get('id') or ''}`\n"
            f"- origin: {rec.get('origin') or ''} / "
            f"session: {rec.get('session') or ''}\n\n"
            f"{rec.get('text') or ''}\n\n")
        with open(path, "a", encoding="utf-8") as f:
            f.write(header + block)
        return path
    except OSError:
        return None
