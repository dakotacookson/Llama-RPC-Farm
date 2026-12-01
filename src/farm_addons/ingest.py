"""RAG ingest: chunk sources -> embed via an on-farm model -> Qdrant.

The embedding model is chosen by the caller from the farm's dynamic model
list (``embedding_models``) and called through the OpenAI-compatible
``/v1/embeddings`` endpoint that llama-swap/llama-server exposes. Collection
metadata (dimension/distance/model) is persisted so a later ingest with a
different embedding model is rejected by the dim guard instead of silently
corrupting the collection.
"""
import datetime
import hashlib
import os
import re
import uuid
from urllib.parse import urlparse

import httpx

from . import config, qdrant

DEFAULT_UPSTREAM = os.environ.get("FARM_RAG_UPSTREAM", "http://127.0.0.1:8080")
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


async def embed_texts(model: str, texts: list, batch: int = 32) -> list:
    vectors = []
    async with httpx.AsyncClient(timeout=120) as client:
        for i in range(0, len(texts), batch):
            chunk = texts[i:i + batch]
            r = await client.post(_upstream() + "/v1/embeddings",
                                  json={"model": model, "input": chunk})
            r.raise_for_status()
            data = r.json() or {}
            rows = sorted(data.get("data") or [],
                          key=lambda d: d.get("index", 0))
            vectors.extend([row.get("embedding") or [] for row in rows])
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
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [(os.path.basename(path), f.read())]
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
                 distance: str = "Cosine", upsert_batch: int = 64) -> dict:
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

    chunks = []  # (label, chunk_index, text)
    for label, text in docs:
        for i, piece in enumerate(chunk_text(text, chunk_size, overlap)):
            chunks.append((label, i, piece))
    if not chunks:
        raise ValueError("no text extracted from the provided sources")

    vectors = await embed_texts(model, [c[2] for c in chunks])
    if not vectors or not vectors[0]:
        raise ValueError("embedding endpoint returned no vectors")
    dim = len(vectors[0])
    for vec in vectors:
        if len(vec) != dim:
            raise ValueError("embedding endpoint returned inconsistent dims")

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

    if status == 404 or existing_dim is None:
        if status not in (404, 0) and existing_dim is None:
            # couldn't introspect an existing collection; refuse to clobber
            raise ValueError(f"cannot introspect existing collection '{name}'")
        cstatus, cbody = qdrant.create_collection(name, dim, distance)
        if cstatus not in (200, 201):
            raise ValueError(f"failed to create collection: {cbody}")

    points = []
    for (label, idx, text), vec in zip(chunks, vectors):
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL,
                             f"{name}:{label}:{idx}:"
                             + hashlib.sha1(text.encode()).hexdigest()[:12]))
        points.append({
            "id": pid,
            "vector": vec,
            "payload": {"text": text, "source": label, "chunk": idx,
                        "collection": name, "model": model},
        })

    upserted = 0
    for i in range(0, len(points), max(1, int(upsert_batch))):
        batch = points[i:i + max(1, int(upsert_batch))]
        st, body = qdrant.request(
            "PUT", f"/collections/{name}/points?wait=true", {"points": batch})
        if st not in (200, 201):
            raise ValueError(f"qdrant upsert failed: {body}")
        upserted += len(batch)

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
            "distance": distance, "chunks": len(chunks),
            "upserted": upserted, "sources": len(docs), **info}
