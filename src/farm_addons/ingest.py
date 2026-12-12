"""RAG ingest: chunk sources -> embed via an on-farm model -> Qdrant.

The embedding model is chosen by the caller from the farm's dynamic model
list (``embedding_models``) and called through the OpenAI-compatible
``/v1/embeddings`` endpoint that llama-swap/llama-server exposes. Collection
metadata (dimension/distance/model) is persisted so a later ingest with a
different embedding model is rejected by the dim guard instead of silently
corrupting the collection.
"""
import asyncio
import datetime
import hashlib
import logging
import os
import re
import time
import uuid
from urllib.parse import urlparse

import httpx

from . import activity, config, qdrant

_GATEWAY_PORT = (os.environ.get("GATEWAY_PORT")
                 or os.environ.get("FARM_GATEWAY_PORT") or "8090")
DEFAULT_UPSTREAM = os.environ.get(
    "FARM_RAG_UPSTREAM", "http://127.0.0.1:" + str(_GATEWAY_PORT))
_log = logging.getLogger("llama_farm.assistant")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_EMBED_HINTS = ("embed", "bge", "e5", "gte", "nomic", "minilm", "mxbai",
                "jina", "voyage", "text-embedding", "embedding")


def _upstream() -> str:
    return os.environ.get("FARM_RAG_UPSTREAM", DEFAULT_UPSTREAM).rstrip("/")


def _valid_name(name: str) -> str:
    name = str(name or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError("invalid collection name (use letters, digits, _ or -)")
    return name


async def embedding_models() -> list:
    """Dynamic model list from the farm's OpenAI-compatible endpoint.

    Returns every served model id plus a ``likely_embedding`` hint so the UI
    can default to embedding-capable models without hardcoding names.
    """
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(_upstream() + "/v1/models")
        r.raise_for_status()
        data = r.json() or {}
    out = []
    for item in data.get("data") or []:
        mid = str(item.get("id") or "")
        if not mid:
            continue
        low = mid.lower()
        out.append({"id": mid,
                    "likely_embedding": any(h in low for h in _EMBED_HINTS)})
    out.sort(key=lambda m: (not m["likely_embedding"], m["id"]))
    return out


async def _embed_batch(client, model: str, chunk: list,
                       attempts: int = 8, api_key: str = "") -> list:
    """Embed one batch, tolerating a cold-starting llama-swap model.

    An unloaded embedding model is started by llama-swap on first request.
    That first request can 500/exit while the upstream warms, and NAS-backed
    weights can take minutes. Retry transient failures instead of failing
    document ingest.
    """
    last = None
    for attempt in range(attempts):
        try:
            _h = ({"authorization": "Bearer " + api_key}
                  if api_key else None)
            r = await client.post(_upstream() + "/v1/embeddings",
                                  json={"model": model, "input": chunk},
                                  headers=_h)
            if r.status_code >= 500:
                last = RuntimeError(
                    f"embedding upstream {r.status_code}: "
                    f"{r.text[:300]}")
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(3 * (attempt + 1), 20))
                    continue
                raise last
            r.raise_for_status()
            data = r.json() or {}
            rows = sorted(data.get("data") or [],
                          key=lambda d: d.get("index", 0))
            return [row.get("embedding") or [] for row in rows]
        except (httpx.TimeoutException, httpx.TransportError,
                httpx.HTTPStatusError) as e:
            last = e
            if isinstance(e, httpx.HTTPStatusError) and \
                    e.response.status_code < 500:
                raise
            if attempt + 1 < attempts:
                await asyncio.sleep(min(3 * (attempt + 1), 20))
                continue
            raise
    raise last or RuntimeError("embedding failed")


async def embed_texts(model: str, texts: list, batch: int = 32,
                      api_key: str = "") -> list:
    vectors = []
    # Cold model loads can legitimately take a long time (NAS weights,
    # CPU-only peers). Keep the request alive instead of cutting at 2 min.
    timeout = httpx.Timeout(
        connect=15.0, read=float(os.environ.get(
            "FARM_RAG_EMBED_TIMEOUT", "7200")), write=120.0, pool=60.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for i in range(0, len(texts), batch):
            chunk = texts[i:i + batch]
            vectors.extend(await _embed_batch(client, model, chunk,
                                              api_key=api_key))
    return vectors


def chunk_text(text: str, size: int = 900, overlap: int = 120) -> list:
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    if not text:
        return []
    size = max(64, int(size))
    overlap = max(0, min(int(overlap), size // 2))
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        # try to end on a paragraph/sentence/word boundary
        if end < len(text):
            for sep in ("\n\n", "\n", ". ", " "):
                cut = text.rfind(sep, start + size // 2, end)
                if cut != -1:
                    end = cut + len(sep)
                    break
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$", re.M)


def _headings(text: str):
    return [(m.start(), len(m.group(1)), m.group(2).strip())
            for m in _HEADING_RE.finditer(text)]


def _lineage(headings, pos: int):
    stack = []
    for hpos, level, title in headings:
        if hpos > pos:
            break
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
    return [t for _lvl, t in stack]


def chunk_document(text: str, size: int = 900, overlap: int = 120) -> list:
    """Chunk a document for RAG, keeping offsets, heading lineage, and a
    parent context window. Chunks cover the whole text (with overlap) so the
    original can be reconstructed from them."""
    text = re.sub(r"\r\n?", "\n", text or "")
    if not text.strip():
        return []
    size = max(64, int(size))
    overlap = max(0, min(int(overlap), size // 2))
    heads = _headings(text)
    chunks, start, idx, n = [], 0, 0, len(text)
    while start < n:
        end = min(n, start + size)
        if end < n:
            for sep in ("\n\n", "\n", ". ", " "):
                cut = text.rfind(sep, start + size // 2, end)
                if cut != -1:
                    end = cut + len(sep)
                    break
        piece = text[start:end]
        if piece.strip():
            chunks.append({"text": piece, "start": start, "end": end,
                           "index": idx, "headings": _lineage(heads, start)})
            idx += 1
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    # parent context = previous + current + next chunk (retrieve small, return
    # a wider window to the model)
    for i, c in enumerate(chunks):
        a = chunks[max(0, i - 1)]["start"]
        b = chunks[min(len(chunks) - 1, i + 1)]["end"]
        c["context"] = text[a:b]
    return chunks



_SYMBOL_LINE = re.compile(
    r"^\s*(?:async\s+)?(?:def|class|function|func|fn|interface|struct|"
    r"type|enum|impl|module|namespace|export|public|private|protected|"
    r"static)\b")
_SYMBOL_NAME = re.compile(
    r"\b(?:def|class|function|func|fn|interface|struct|type|enum|module|"
    r"namespace|impl)\s+([A-Za-z_$][\w$-]*)")


def _symbol_name(line: str) -> str:
    m = _SYMBOL_NAME.search(line or "")
    return m.group(1) if m else "module"


def chunk_code(text: str, size: int = 2000, overlap: int = 200,
               label: str = "") -> list:
    """Structure-aware code chunking: prefer function/class boundaries.

    Targets ~size chars (~500 tokens for code), 10% overlap, and stamps each
    chunk with its file path + symbol so the embedding text carries context.
    """
    text = re.sub(r"\r\n?", "\n", text or "")
    if not text.strip():
        return []
    size = max(256, int(size))
    overlap = max(0, min(int(overlap), size // 2))
    lines = text.splitlines(keepends=True)
    chunks, buf = [], []
    buf_len = start = pos = idx = 0
    symbol = "module"
    pending = None

    def flush(end):
        nonlocal buf, buf_len, idx
        if not buf:
            return
        piece = "".join(buf)
        if piece.strip():
            heads = ([label, symbol] if label else [symbol])
            chunks.append({"text": piece, "start": start, "end": end,
                           "index": idx, "headings": heads})
            idx += 1

    for line in lines:
        is_sym = bool(_SYMBOL_LINE.match(line))
        if is_sym:
            pending = _symbol_name(line)
        if buf and ((is_sym and buf_len >= int(size * 0.4))
                    or buf_len + len(line) > size):
            flush(pos)
            tail = "".join(buf)[-overlap:] if overlap else ""
            buf = [tail] if tail else []
            buf_len = len(tail)
            start = pos - len(tail)
            if is_sym:
                symbol = pending or symbol
        if not buf and is_sym:
            symbol = pending or symbol
        buf.append(line)
        buf_len += len(line)
        pos += len(line)
    flush(pos)
    if not chunks and text.strip():
        chunks = [{"text": text, "start": 0, "end": len(text), "index": 0,
                   "headings": ([label] if label else ["module"])}]
    for i, c in enumerate(chunks):
        a = chunks[max(0, i - 1)]["start"]
        b = chunks[min(len(chunks) - 1, i + 1)]["end"]
        c["context"] = text[a:b]
    return chunks


def delete_sources(name: str, labels: list) -> dict:
    """Delete vector points for removed code files (by payload source)."""
    vals = [str(x) for x in (labels or []) if str(x).strip()][:1000]
    if not vals:
        return {"deleted": 0}
    filt = {"should": [{"key": "source", "match": {"value": v}}
                       for v in vals]}
    st, body = qdrant.request(
        "POST", f"/collections/{name}/points/delete?wait=true",
        {"filter": filt}, track=False)
    return {"status": st, "deleted": len(vals), "body": body}


def _embed_text(chunk: dict) -> str:
    """Embed the heading lineage with the chunk (best practice: put the
    hierarchy in the embedded text, not only in payload)."""
    lineage = chunk.get("headings") or []
    if lineage:
        return " > ".join(lineage) + "\n\n" + chunk.get("text", "")
    return chunk.get("text", "")



def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    return re.sub(r"[ \t]+", " ", text)


async def _read_source(src: dict) -> list:
    """Return [(label, text)] for a source spec."""
    typ = str(src.get("type") or "").lower()
    if typ == "text":
        label = src.get("label") or "text"
        return [(label, str(src.get("text") or ""))]
    if typ == "file":
        path = os.path.expanduser(str(src.get("path") or ""))
        if not path or not os.path.isfile(path):
            raise ValueError(f"file not found: {path or '(empty)'}")
        label = src.get("label") or os.path.basename(path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [(label, f.read())]
    if typ == "url":
        url = str(src.get("url") or "")
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError(f"unsupported url: {url!r}")
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            body = r.text
        if "html" in (r.headers.get("content-type") or "") or "<html" in body[:500].lower():
            body = _strip_html(body)
        return [(url, body)]
    raise ValueError(f"unknown source type: {typ!r}")


def _existing_dim(name: str):
    status, info = qdrant.collection_info(name)
    if status == 404 or status == 0:
        return status, None
    if status != 200 or not isinstance(info, dict):
        return status, None
    try:
        vectors = ((info.get("result") or {}).get("config") or {}) \
            .get("params", {}).get("vectors")
        if isinstance(vectors, dict) and "size" in vectors:
            return status, int(vectors["size"])
        # named-vector layout: pick the first
        if isinstance(vectors, dict):
            first = next(iter(vectors.values()), None)
            if isinstance(first, dict) and "size" in first:
                return status, int(first["size"])
    except Exception:
        pass
    return status, None


async def ingest(collection: str, model: str, sources: list,
                 chunk_size: int = 900, overlap: int = 120,
                 distance: str = "Cosine", upsert_batch: int = 64,
                 owner: str = "", max_chunks: int | None = None,
                 api_key: str = "", code: bool = False) -> dict:
    name = _valid_name(collection)
    model = str(model or "").strip()
    if not model:
        raise ValueError("embedding model is required")
    if not sources:
        raise ValueError("at least one source is required")

    docs = []
    for src in sources:
        if not isinstance(src, dict):
            raise ValueError("each source must be an object")
        docs.extend(await _read_source(src))

    documents, entries = [], []
    for label, text in docs:
        doc_id = hashlib.sha256(f"{name}:{label}".encode()).hexdigest()[:16]
        content_hash = hashlib.sha256((text or "").encode()).hexdigest()[:16]
        cs = (chunk_code(text, chunk_size, overlap, label=label)
              if code else chunk_document(text, chunk_size, overlap))
        if not cs:
            continue
        title = (cs[0]["headings"][0] if cs[0]["headings"]
                 else (os.path.basename(label) or label))[:300]
        documents.append({"doc_id": doc_id, "source": label, "title": title,
                          "chunks": len(cs), "content_hash": content_hash})
        for c in cs:
            entries.append({"doc_id": doc_id, "source": label,
                            "content_hash": content_hash, "title": title,
                            "chunk_count": len(cs), "chunk": c})
    if not entries:
        raise ValueError("no text extracted from the provided sources")

    if max_chunks is None:
        max_chunks = int(os.environ.get("FARM_RAG_MAX_CHUNKS", "0"))
    _log.info("ingest_start collection=%s model=%s docs=%d chunks=%d",
              name, model, len(documents), len(entries))
    if max_chunks and len(entries) > max_chunks:
        raise ValueError(
            f"document produces {len(entries)} chunks, above the "
            f"{max_chunks}-chunk ingest limit; split the file or raise "
            "FARM_RAG_MAX_CHUNKS")

    if owner:
        try:
            st, _b = qdrant.request("GET", "/collections", track=False)
            qdrant_up = (st == 200)
        except Exception:
            qdrant_up = False
        if not qdrant_up:
            from . import memory_brain
            written = 0
            for ent in entries:
                txt = str((ent.get("chunk") or {}).get("text") or "")
                if not txt:
                    continue
                try:
                    memory_brain.remember(
                        owner, scope="org", kind="note",
                        text=(str(ent.get("source") or name) + ": " + txt)[:12000],
                        origin="agent", session="consolidation",
                        source="rag:" + name)
                    written += 1
                except Exception:
                    continue
            return {"collection": name, "model": model,
                    "chunks": len(entries), "upserted": 0,
                    "stored": "brain", "written": written}

    # Probe the model once for the vector dimension, then embed + upsert in
    # batches so a large document has visible progress and doesn't need all
    # vectors in memory before the first Qdrant write.
    probe = await embed_texts(model, [_embed_text(entries[0]["chunk"])],
                              api_key=api_key)
    if not probe or not probe[0]:
        raise ValueError("embedding endpoint returned no vectors")
    dim = len(probe[0])

    status, existing_dim = _existing_dim(name)
    meta = config.rag_collection_meta().get(name) or {}
    if meta.get("dim") and int(meta["dim"]) != dim:
        raise ValueError(
            f"collection '{name}' was built with dim {meta['dim']} but model "
            f"'{model}' returns dim {dim}; use a new collection or the same model")
    if existing_dim is not None and existing_dim != dim:
        raise ValueError(
            f"collection '{name}' has vector size {existing_dim} but model "
            f"'{model}' returns dim {dim}")

    fresh = False
    if status == 404 or existing_dim is None:
        if status not in (404, 0) and existing_dim is None:
            raise ValueError(f"cannot introspect existing collection '{name}'")
        cstatus, cbody = qdrant.create_collection(name, dim, distance)
        if cstatus not in (200, 201):
            raise ValueError(f"failed to create collection: {cbody}")
        fresh = True

    # Keyword payload indexes keep document reconstruction (filter by doc_id)
    # and source lookups fast as a collection grows; Qdrant builds them in the
    # background and the calls are idempotent. Best-effort: older Qdrant
    # builds or a transient error must not block ingest.
    for field in ("doc_id", "source"):
        try:
            qdrant.request(
                "PUT", f"/collections/{name}/index",
                {"field_name": field, "field_schema": "keyword"},
                track=False)
        except Exception:  # noqa: BLE001
            pass

    # Idempotent re-ingest: drop this document's previous chunks so a shorter
    # revision cannot leave orphan tail chunks behind. A freshly created
    # collection has nothing to delete (and 400+ empty deletes cost a minute).
    if not fresh:
        for d in documents:
            await asyncio.to_thread(
                qdrant.request,
                "POST", f"/collections/{name}/points/delete?wait=true",
                {"filter": {"should": [
                    {"key": "doc_id", "match": {"value": d["doc_id"]}},
                    {"key": "source", "match": {"value": d["source"]}}]}})

    ts = datetime.datetime.now(datetime.timezone.utc).isoformat(
        timespec="seconds")
    upserted = 0
    step = max(1, min(int(upsert_batch or 64), 256))
    for i in range(0, len(entries), step):
        batch_entries = entries[i:i + step]
        _t_batch = time.monotonic()
        vectors = await embed_texts(
            model, [_embed_text(e["chunk"]) for e in batch_entries],
            api_key=api_key)
        if len(vectors) != len(batch_entries) or not vectors:
            raise ValueError("embedding endpoint returned an unexpected "
                             f"number of vectors ({len(vectors)} for "
                             f"{len(batch_entries)} chunks)")
        points = []
        for e, vec in zip(batch_entries, vectors):
            if not vec:
                raise ValueError("embedding endpoint returned an empty vector")
            if len(vec) != dim:
                raise ValueError("embedding endpoint returned inconsistent dims")
            c = e["chunk"]
            pid = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                 f"{name}:{e['doc_id']}:{c['index']}"))
            points.append({
                "id": pid,
                "vector": vec,
                "payload": {
                    "text": c["text"],
                    "context": c.get("context") or c["text"],
                    "source": e["source"],
                    "doc_id": e["doc_id"],
                    "content_hash": e["content_hash"],
                    "title": e["title"],
                    "chunk_index": c["index"],
                    "chunk_count": e["chunk_count"],
                    "start": c["start"],
                    "end": c["end"],
                    "headings": c.get("headings") or [],
                    "collection": name,
                    "model": model,
                    "ingested_at": ts,
                },
            })
        st, body = await asyncio.to_thread(
            qdrant.request,
            "PUT", f"/collections/{name}/points?wait=true",
            {"points": points})
        if st not in (200, 201):
            raise ValueError(f"qdrant upsert failed: {body}")
        try:
            activity.record(name, [p.get("id") for p in points], "ingest")
            activity.bump_data()
        except Exception:
            pass
        upserted += len(points)
        _log.info("ingest_batch collection=%s %d/%d ms=%d",
                  name, upserted, len(entries),
                  int((time.monotonic() - _t_batch) * 1000))

    _log.info("ingest_done collection=%s model=%s chunks=%d upserted=%d",
              name, model, len(entries), upserted)
    info = {
        "dim": dim,
        "distance": distance,
        "model": model,
        "count": upserted,
        "updated": datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        config.set_rag_collection_meta(name, info)
    except Exception:
        pass
    return {"collection": name, "model": model, "dim": dim,
            "distance": distance, "chunks": len(entries),
            "upserted": upserted, "sources": len(docs),
            "documents": documents, **info}


async def reconstruct(collection: str, doc_id: str):
    """Rebuild a full document from its stored chunks (ordered by chunk_index,
    de-duplicating the overlap via start offsets)."""
    name = _valid_name(collection)
    points, offset = [], None
    while True:
        body = {"limit": 1000, "with_payload": True, "with_vector": False,
                "filter": {"must": [
                    {"key": "doc_id", "match": {"value": doc_id}}]}}
        if offset is not None:
            body["offset"] = offset
        # track=False: this is an internal read. track=True routes through the
        # app's own public proxy endpoint, and inside an async request handler
        # that nested loopback call deadlocks on the single event loop until
        # the 20s timeout, then falls back to direct Qdrant.
        st, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body, track=False)
        if st != 200 or not isinstance(data, dict):
            raise ValueError(f"scroll failed: {data}")
        result = data.get("result") or {}
        batch = result.get("points") or []
        points.extend(batch)
        offset = result.get("next_page_offset")
        if not batch or offset is None:
            break
    if not points:
        return None
    points.sort(key=lambda p: (p.get("payload") or {}).get("chunk_index", 0))
    meta, out = {}, ""
    for p in points:
        c = p.get("payload") or {}
        if not meta:
            meta = {k: c.get(k) for k in ("source", "doc_id", "title",
                                          "content_hash", "chunk_count",
                                          "collection", "model", "headings")}
        s = int(c.get("start") or 0)
        piece = c.get("text") or ""
        if s >= len(out):
            out += " " * (s - len(out)) + piece
        else:
            overlap = len(out) - s
            if overlap < len(piece):
                out += piece[overlap:]
    return {**meta, "text": out, "chunks": len(points)}
