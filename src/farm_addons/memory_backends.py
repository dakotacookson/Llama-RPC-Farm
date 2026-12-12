"""Optional memory backends: Qdrant derived index and Obsidian mirror.

The file store (``memory_brain``) is the source of truth. These helpers are
explicit, best-effort, and degrade to a no-op when a provider is absent.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone

import hashlib
import math

from . import ingest, memory_brain, obsidian, qdrant, viz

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


CORE_NODE_LABELS = ("charter", "human", "open_loops", "watchlist",
                    "standing_orders")


def _hash_vec(text, dim=64):
    vec = [0.0] * dim
    for tok in re.findall(r"[a-z0-9_]+", str(text or "").lower()):
        if len(tok) < 2:
            continue
        h = int(hashlib.sha1(tok.encode("utf-8")).hexdigest()[:8], 16)
        vec[h % dim] += 1.0
    return vec


def brain_points(owner, *, limit=2000):
    """File-brain records as 3D nodes for the Memory Visualize layer.

    Uses a token-hash feature vector (no embedding model, no Qdrant) and the
    same PCA/random projection as vector collections. Core blocks are included
    as anchors. Falls back to a deterministic ring for tiny sets.
    """
    owner = str(owner or "")
    cap = max(1, min(int(limit or 2000), 5000))
    records = []
    for label in CORE_NODE_LABELS:
        text = memory_brain.core_get(owner, label)
        if text.strip():
            records.append({"id": "core:" + label,
                            "label": "core · " + label,
                            "text": text, "kind": "core", "scope": "core",
                            "origin": "owner", "created": 0.0})
    active = memory_brain.active_records(owner)
    active.sort(key=lambda r: -float(r.get("created") or 0))
    records.extend(active[:max(0, cap - len(records))])
    if not records:
        return {"points": [], "count": 0, "method": "none", "dim": 64}
    vectors = [_hash_vec(r.get("text")) for r in records]
    if len(records) >= 3:
        coords, method = viz.project(vectors)
    else:
        coords, method = [], "ring"
    if not coords:
        coords, method = [], "ring"
        for i in range(len(records)):
            a = 2.0 * math.pi * i / max(1, len(records))
            coords.append([math.cos(a), 0.15 * math.sin(2 * a),
                           math.sin(a)])
    points, groups = [], []
    for i, rec in enumerate(records):
        c = list(coords[i]) if i < len(coords) else []
        c = (c + [0.0, 0.0, 0.0])[:3]
        text = " ".join(str(rec.get("text") or "").split())
        label = (str(rec.get("kind") or "note") + " · "
                 + (text[:96] or str(rec.get("id") or "")))
        subject = str(rec.get("subject") or "").strip()
        scope = str(rec.get("scope") or "").strip()
        kind = str(rec.get("kind") or "note").strip()
        group = ("subject:" + subject) if subject else (
            ("scope:" + scope) if scope else ("kind:" + kind))
        points.append({"id": rec.get("id"), "label": label[:120],
                       "x": float(c[0]), "y": float(c[1]),
                       "z": float(c[2]), "kind": rec.get("kind"),
                       "scope": rec.get("scope"),
                       "subject": subject or None, "group": group,
                       "origin": rec.get("origin")})
        groups.append((group, float(c[0]), float(c[1]), float(c[2])))
    # Entity/scope edges: nearest 2 *within the same subject/scope group*.
    by_group = {}
    for i, (g, _x, _y, _z) in enumerate(groups):
        by_group.setdefault(g, []).append(i)
    edges, seen = [], set()
    for idxs in by_group.values():
        if len(idxs) < 2:
            continue
        for i in idxs:
            xi, yi, zi = groups[i][1:]
            best = []
            for j in idxs:
                if j == i:
                    continue
                xj, yj, zj = groups[j][1:]
                d = (xj - xi) ** 2 + (yj - yi) ** 2 + (zj - zi) ** 2
                if len(best) < 2:
                    best.append((d, j)); best.sort()
                elif d < best[-1][0]:
                    best[-1] = (d, j); best.sort()
            for _d, j in best:
                a, b = (i, j) if i < j else (j, i)
                key = (a, b)
                if key in seen:
                    continue
                seen.add(key)
                edges.append([points[a].get("id"), points[b].get("id")])
    return {"points": points, "count": len(points), "method": method,
            "dim": 64, "edges": edges}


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
