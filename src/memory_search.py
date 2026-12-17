"""Search, open, download and delete memories across every memory source.

Sources: the Harness brain (per owner), the caller's Obsidian vault space and
the caller's Qdrant collections. Chunked Qdrant documents are one result each;
opening one splices its chunks back into the full document, deleting one
removes every chunk.

Scope follows memory_spaces: a person searches only their own memory; the
management view (console, or an admin with the Unrestricted chip) searches
everyone's and each result carries whose it is.

Item ids (opaque to the UI):
    brain:<owner>:<record id>      a brain fact/episode or core:<label>
    note:<vault-relative path>     an Obsidian note
    qdrant:<collection>:doc:<doc_id>   a chunked document
    qdrant:<collection>:pt:<point id>  a single point without a doc_id
"""
from __future__ import annotations

import os
import time

import memory_spaces
from farm_addons import config as addon_config
from farm_addons import ingest, memory_brain, memory_router, qdrant

import re

MAX_LIMIT = 200
_POINT_ID = re.compile(r"^(\d{1,20}|[0-9a-fA-F-]{32,36})$")
_SCAN_POINTS = 2000      # points read per collection for keyword search/listing
_SNIPPET = 280


class NotFound(Exception):
    pass


class Denied(Exception):
    pass


def _snip(text: str, query: str = "") -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    pos = 0
    q = str(query or "").strip().casefold()
    if q:
        for word in q.split():
            at = text.casefold().find(word)
            if at >= 0:
                pos = max(0, at - 60)
                break
    out = text[pos:pos + _SNIPPET]
    return ("…" if pos else "") + out + ("…" if pos + _SNIPPET < len(text) else "")


def _brain_owners(request) -> list:
    if not memory_spaces.sees_everything(request):
        return [memory_spaces.owner_for_request(request)]
    try:
        return sorted(d for d in os.listdir(memory_brain._root())
                      if os.path.isdir(os.path.join(memory_brain._root(), d)))
    except OSError:
        return [memory_spaces.owner_for_request(request)]


def _collections(request) -> list:
    try:
        names = qdrant.collections()
    except Exception:
        return []
    allow = memory_spaces.collection_allow(request)
    return [n for n in names if allow is None or n in allow]


def sources(request) -> dict:
    """The filter choices: all, brain, notes and each collection."""
    out = [{"id": "all", "label": "All memories"},
           {"id": "brain", "label": "Harness brain"}]
    if memory_spaces.vault_root():
        out.append({"id": "notes", "label": "Obsidian notes"})
    for name in _collections(request):
        out.append({"id": "qdrant:" + name, "label": name})
    return {"sources": out,
            "everyone": bool(memory_spaces.sees_everything(request))}


# ---------------------------------------------------------------- search

def _search_brain(request, query: str, limit: int) -> list:
    items = []
    for owner in _brain_owners(request):
        person = memory_spaces.person_for_owner(owner)
        try:
            if query:
                rows = memory_brain.recall(owner, scopes=None, query=query,
                                           k=min(limit, memory_brain.MAX_QUERY_K))
            else:
                rows = sorted(memory_brain.active_records(owner),
                              key=lambda r: -float(r.get("created") or 0))[:limit]
        except Exception:
            rows = []
        for r in rows:
            text = str(r.get("text") or "")
            items.append({
                "id": "brain:" + owner + ":" + str(r.get("id")),
                "source": "brain", "source_label": "Harness brain",
                "kind": str(r.get("kind") or "fact"),
                "title": text.split("\n", 1)[0][:90] or str(r.get("id")),
                "snippet": _snip(text, query),
                "person": person,
                "created": float(r.get("created") or 0),
                "score": float(r.get("score") or 0),
            })
    return items


def _vault_scope(request):
    """(root to search, vault root) for this caller."""
    root = memory_spaces.vault_root()
    if not root:
        return "", ""
    if memory_spaces.sees_everything(request):
        return root, root
    return memory_spaces.vault_space(memory_spaces.owner_for_request(request)), root


def _person_of_note(rel: str) -> str:
    parts = rel.split("/")
    if len(parts) > 2 and parts[0] == memory_spaces.PEOPLE_DIR:
        return parts[1]
    return ""


def _search_notes(request, query: str, limit: int) -> list:
    space, root = _vault_scope(request)
    if not space or not os.path.isdir(space):
        return []
    items = []
    if query:
        hits = memory_router.search_notes("", query, k=limit, vault=space)
        for h in hits:
            rel_space = str(h.get("source") or "")[len("obsidian:"):]
            full = os.path.join(space, rel_space)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            items.append({
                "id": "note:" + rel, "source": "notes",
                "source_label": "Obsidian notes", "kind": "note",
                "title": str(h.get("title") or os.path.basename(rel)),
                "snippet": _snip(h.get("text") or "", query),
                "person": _person_of_note(rel),
                "created": float(h.get("created") or 0),
                "score": float(h.get("score") or 0), "path": rel,
            })
        return items
    files = []
    for path in memory_router._note_files(space, limit=5000):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    files.sort(key=lambda x: -x[0])
    for mtime, path in files[:limit]:
        rel = os.path.relpath(str(path), root).replace(os.sep, "/")
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            text = ""
        items.append({
            "id": "note:" + rel, "source": "notes",
            "source_label": "Obsidian notes", "kind": "note",
            "title": path.stem, "snippet": _snip(text),
            "person": _person_of_note(rel), "created": float(mtime),
            "score": 0.0, "path": rel,
        })
    return items


def _group_points(coll: str, points: list, query: str, scores=None) -> list:
    """One item per document (doc_id); points without one stand alone."""
    docs = {}
    order = []
    for p in points:
        pay = p.get("payload") or {}
        doc = str(pay.get("doc_id") or "")
        key = ("doc:" + doc) if doc else ("pt:" + str(p.get("id")))
        score = float((scores or {}).get(str(p.get("id")), p.get("score") or 0))
        if key in docs:
            docs[key]["hits"] += 1
            if score > docs[key]["score"]:
                docs[key]["score"] = score
                docs[key]["snippet"] = _snip(pay.get("text") or "", query)
            continue
        title = (pay.get("title") or pay.get("source") or pay.get("name")
                 or (str(pay.get("text") or "").split("\n", 1)[0][:90])
                 or str(p.get("id")))
        docs[key] = {
            "id": "qdrant:" + coll + ":" + key, "source": "qdrant:" + coll,
            "source_label": coll, "kind": "document" if doc else "point",
            "title": str(title)[:160],
            "snippet": _snip(pay.get("text") or pay.get("content") or "", query),
            "person": "", "created": float(pay.get("created") or 0),
            "score": score, "hits": 1,
            "chunks": int(pay.get("chunk_count") or 1) if doc else 1,
        }
        order.append(key)
    return [docs[k] for k in order]


def _scroll(coll: str, limit: int) -> list:
    points, offset = [], None
    while len(points) < limit:
        body = {"limit": min(500, limit - len(points)), "with_payload": True,
                "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request("POST", f"/collections/{coll}/points/scroll",
                                  body, track=False)
        if st != 200 or not isinstance(data, dict):
            break
        res = data.get("result") or {}
        batch = res.get("points") or []
        points.extend(batch)
        offset = res.get("next_page_offset")
        if not batch or offset is None:
            break
    return points


async def _search_collection(coll: str, query: str, limit: int,
                             api_key: str) -> list:
    if not query:
        return _group_points(coll, _scroll(coll, _SCAN_POINTS), "")[:limit]
    found = []
    model = str((addon_config.rag_collection_meta().get(coll) or {}).get("model") or "")
    if model:
        try:
            vecs = await ingest.embed_texts(model, [query], api_key=api_key)
            if vecs and vecs[0]:
                st, data = qdrant.request(
                    "POST", f"/collections/{coll}/points/search",
                    {"vector": vecs[0], "limit": limit * 3,
                     "with_payload": True}, track=False)
                if st == 200 and isinstance(data, dict):
                    found = data.get("result") or []
        except Exception:
            found = []
    words = [w for w in query.casefold().split() if w]
    seen = {str(p.get("id")) for p in found}
    for p in _scroll(coll, _SCAN_POINTS):
        if str(p.get("id")) in seen:
            continue
        pay = p.get("payload") or {}
        hay = " ".join(str(pay.get(k) or "") for k in
                       ("text", "content", "title", "source")).casefold()
        hit = sum(1 for w in words if w in hay)
        if hit:
            p = dict(p)
            p["score"] = hit / float(len(words))
            found.append(p)
    found.sort(key=lambda p: -float(p.get("score") or 0))
    return _group_points(coll, found, query)[:limit]


async def search(request, query: str = "", source: str = "all",
                 limit: int = 50, api_key: str = "") -> dict:
    query = str(query or "").strip()[:500]
    limit = max(1, min(int(limit or 50), MAX_LIMIT))
    source = str(source or "all")
    items: list = []
    if source in ("all", "brain"):
        items += _search_brain(request, query, limit)
    if source in ("all", "notes"):
        items += _search_notes(request, query, limit)
    colls = _collections(request)
    if source.startswith("qdrant:"):
        want = source[len("qdrant:"):]
        if want not in colls:
            raise Denied("collection not available")
        colls = [want]
    elif source != "all":
        colls = []
    for coll in colls:
        try:
            items += await _search_collection(coll, query, limit, api_key)
        except Exception:
            continue
    if query:
        items.sort(key=lambda it: (-float(it.get("score") or 0),
                                   -float(it.get("created") or 0)))
    else:
        items.sort(key=lambda it: -float(it.get("created") or 0))
    return {"items": items[:limit], "total": len(items), "query": query,
            "source": source,
            "everyone": bool(memory_spaces.sees_everything(request))}


# ---------------------------------------------------------------- one item

def _parse(item_id: str):
    item_id = str(item_id or "")
    kind, _, rest = item_id.partition(":")
    if kind == "brain":
        owner, _, rid = rest.partition(":")
        if not owner or not rid:
            raise NotFound("bad id")
        return "brain", owner, rid
    if kind == "note":
        if not rest:
            raise NotFound("bad id")
        return "note", rest, ""
    if kind == "qdrant":
        coll, _, ref = rest.partition(":")
        sub, _, key = ref.partition(":")
        if not coll or sub not in ("doc", "pt") or not key:
            raise NotFound("bad id")
        # a point id goes into a Qdrant URL path: integer or UUID only
        if sub == "pt" and not _POINT_ID.match(key):
            raise NotFound("bad id")
        return "qdrant", coll, sub + ":" + key
    raise NotFound("bad id")


def _check_brain_owner(request, owner: str) -> None:
    if owner != memory_spaces.owner_for_request(request) \
            and not memory_spaces.sees_everything(request):
        raise Denied("not your memory")


def _check_note(request, rel: str) -> str:
    root = memory_spaces.vault_root()
    if not root or not memory_spaces.vault_path_visible(request, rel):
        raise Denied("not your note")
    base = os.path.realpath(root)
    path = os.path.realpath(os.path.join(base, rel))
    if not path.startswith(base + os.sep) or not os.path.isfile(path) \
            or not path.lower().endswith((".md", ".markdown", ".txt")):
        raise NotFound("note not found")
    return path


def _check_collection(request, coll: str) -> None:
    if coll not in _collections(request):
        raise Denied("not your collection")


async def get_item(request, item_id: str) -> dict:
    kind, a, b = _parse(item_id)
    if kind == "brain":
        _check_brain_owner(request, a)
        if b.startswith("core:"):
            text = memory_brain.core_get(a, b[5:])
            if not text.strip():
                raise NotFound("memory not found")
            rec = {"id": b, "kind": "core", "text": text}
        else:
            rec = next((r for r in memory_brain.active_records(a)
                        if str(r.get("id")) == b), None)
            if rec is None:
                raise NotFound("memory not found")
        text = str(rec.get("text") or "")
        return {"id": item_id, "source": "brain", "kind": rec.get("kind") or "fact",
                "title": text.split("\n", 1)[0][:120] or b, "text": text,
                "person": memory_spaces.person_for_owner(a),
                "meta": {k: rec.get(k) for k in ("scope", "origin", "source",
                                                 "created", "importance")
                         if rec.get(k) is not None},
                "filename": "memory-" + memory_spaces.safe(b, "memory") + ".md"}
    if kind == "note":
        path = _check_note(request, a)
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        return {"id": item_id, "source": "notes", "kind": "note",
                "title": os.path.splitext(os.path.basename(path))[0],
                "text": text, "person": _person_of_note(a),
                "meta": {"path": a, "modified": os.path.getmtime(path)},
                "filename": os.path.basename(path)}
    _check_collection(request, a)
    sub, _, key = b.partition(":")
    if sub == "doc":
        doc = await ingest.reconstruct(a, key)
        if not doc:
            raise NotFound("document not found")
        title = str(doc.get("title") or doc.get("source") or key)
        return {"id": item_id, "source": "qdrant:" + a, "kind": "document",
                "title": title, "text": doc.get("text") or "", "person": "",
                "meta": {"collection": a, "doc_id": key,
                         "chunks": doc.get("chunks"),
                         "source": doc.get("source")},
                "filename": memory_spaces.safe(os.path.basename(title), "document")
                + ("" if "." in os.path.basename(title) else ".txt")}
    st, data = qdrant.request("GET", f"/collections/{a}/points/{key}",
                              track=False)
    res = (data or {}).get("result") if isinstance(data, dict) else None
    if st != 200 or not isinstance(res, dict):
        raise NotFound("point not found")
    pay = res.get("payload") or {}
    text = str(pay.get("text") or pay.get("content") or "")
    if not text:
        import json
        text = json.dumps(pay, indent=2, ensure_ascii=False)
    return {"id": item_id, "source": "qdrant:" + a, "kind": "point",
            "title": str(pay.get("title") or pay.get("source") or key),
            "text": text, "person": "",
            "meta": {"collection": a, "point": key},
            "filename": "point-" + memory_spaces.safe(key, "point") + ".txt"}


def delete_item(request, item_id: str) -> dict:
    kind, a, b = _parse(item_id)
    if kind == "brain":
        _check_brain_owner(request, a)
        if b.startswith("core:"):
            memory_brain.core_set(a, b[5:], "")
            return {"ok": True, "deleted": 1}
        ok = memory_brain.forget(a, b)
        if not ok:
            raise NotFound("memory not found")
        return {"ok": True, "deleted": 1}
    if kind == "note":
        path = _check_note(request, a)
        os.remove(path)
        try:
            from farm_addons import activity
            activity.bump_data()
        except Exception:
            pass
        return {"ok": True, "deleted": 1}
    _check_collection(request, a)
    sub, _, key = b.partition(":")
    if sub == "doc":
        filt = {"filter": {"must": [{"key": "doc_id", "match": {"value": key}}]}}
        st, _cnt = qdrant.request("POST", f"/collections/{a}/points/count",
                                  {**filt, "exact": True}, track=False)
        n = int(((_cnt or {}).get("result") or {}).get("count") or 0) \
            if st == 200 and isinstance(_cnt, dict) else 0
        st, body = qdrant.request(
            "POST", f"/collections/{a}/points/delete?wait=true", filt, track=False)
    else:
        n = 1
        st, body = qdrant.request(
            "POST", f"/collections/{a}/points/delete?wait=true",
            {"points": [key]}, track=False)
    if st not in (200, 201):
        raise RuntimeError(f"delete failed: {body}")
    try:
        from farm_addons import activity
        activity.bump_data()
    except Exception:
        pass
    return {"ok": True, "deleted": n, "at": time.time()}
