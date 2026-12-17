"""RAG addon: Docker-managed Qdrant + collection-scoped API proxy.

Key gating mirrors skills/MCP: an access key's ``qdrant`` allowlist limits
which collections it can touch (None = all, set = exact names). A scoped
key may only call collection-scoped Qdrant endpoints for its own
collections; docker lifecycle + collection creation are admin-only.
"""
import json
import math
import time
import threading
from typing import Any

import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

import access
import importlib

from farm_addons import qdrant, rag, graph, viz, activity, ingest, config

router = APIRouter()


@router.get("/api/addons/rag/providers")
async def rag_providers(request: Request):
    """Available vector-store providers (Qdrant today)."""
    return rag.providers()


class IngestSource(pydantic.BaseModel):
    type: str
    text: str | None = None
    path: str | None = None
    url: str | None = None
    label: str | None = None


class IngestIn(pydantic.BaseModel):
    collection: str
    model: str
    sources: list[IngestSource]
    chunk_size: int = 900
    overlap: int = 120
    distance: str = "Cosine"


@router.get("/api/addons/rag/embedding-models")
async def rag_embedding_models(request: Request):
    """Dynamic model list from the farm's OpenAI-compatible endpoint so the
    caller can pick an embedding model instead of hardcoding a name."""
    try:
        return {"models": await ingest.embedding_models()}
    except Exception as e:
        raise HTTPException(502, f"could not list models: {e}")


@router.get("/api/addons/rag/collections/meta")
async def rag_collection_meta(request: Request):
    """Persisted per-collection ingest metadata (dim/distance/model/count)."""
    _allow(request)
    return {"meta": config.rag_collection_meta(),
            "collections": qdrant.collections()}


@router.post("/api/addons/rag/ingest")
async def rag_ingest(k: IngestIn, request: Request):
    """Chunk sources, embed them with a chosen model, upsert into Qdrant."""
    _require_admin()
    try:
        try:
            _key = (access.request_token_from_scope(request.scope)
                    or access.request_key(request) or "")
        except Exception:
            _key = ""
        return await ingest.ingest(
            k.collection, k.model,
            [s.model_dump(exclude_none=True) for s in k.sources],
            chunk_size=k.chunk_size, overlap=k.overlap, distance=k.distance,
            api_key=_key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"ingest failed: {e}")


@router.get("/api/addons/graph/providers")
async def graph_providers(request: Request):
    """Graph providers, annotated with whether THIS identity may use them."""
    data = graph.providers()
    for p in data.get("providers", []):
        # Obsidian: everyone has their own space; other graph providers are
        # admin tools.
        try:
            p["allowed"] = (p.get("id") == "obsidian"
                            or access.request_memory_allow(
                                request, p.get("id")) is None)
        except Exception:
            p["allowed"] = False
    return data


@router.get("/api/addons/memory/access")
async def memory_access(request: Request):
    """Whether THIS identity may see the Memory tab and which providers."""
    # Every person has their own memory in each provider (memory_spaces).
    try:
        admin = bool(access.is_admin(None) or access.first_run())
    except Exception:
        admin = False
    return {"admin": admin, "qdrant": True, "obsidian": True, "show": True}


def _mem_error(e):
    import memory_search
    if isinstance(e, memory_search.Denied):
        return HTTPException(403, str(e))
    if isinstance(e, memory_search.NotFound):
        return HTTPException(404, str(e))
    return HTTPException(502, str(e))


@router.get("/api/addons/memory/sources")
async def memory_sources(request: Request):
    """Filter choices for Memory search: all, brain, notes, each collection
    this caller may see (own, or everyone's for an Unrestricted admin)."""
    import memory_search
    return await run_in_threadpool(memory_search.sources, request)


@router.get("/api/addons/memory/search")
async def memory_search_route(request: Request, q: str = "",
                              source: str = "all", limit: int = 50):
    import memory_search
    try:
        return await memory_search.search(
            request, q, source, limit,
            api_key=(access.request_token_from_scope(request.scope)
                     or access.request_key(request) or ""))
    except Exception as e:  # noqa: BLE001
        raise _mem_error(e)


@router.get("/api/addons/memory/item")
async def memory_item(request: Request, id: str):
    """One memory in full; a chunked document comes back spliced together."""
    import memory_search
    try:
        return await memory_search.get_item(request, id)
    except Exception as e:  # noqa: BLE001
        raise _mem_error(e)


@router.delete("/api/addons/memory/item")
async def memory_item_delete(request: Request, id: str):
    """Delete one memory; a chunked document loses every chunk."""
    import memory_search
    try:
        return await run_in_threadpool(memory_search.delete_item, request, id)
    except Exception as e:  # noqa: BLE001
        raise _mem_error(e)


@router.get("/api/addons/qdrant/graph")
async def rag_graph(request: Request):
    """Provider→collection graph data (node size = point count)."""
    allow = _allow(request)
    names = qdrant.collections()
    if allow is not None:
        names = [n for n in names if n in allow]
    nodes = [{"id": "provider:qdrant", "label": "Qdrant", "kind": "provider"}]
    edges = []
    for n in names:
        pts = 0
        dim = 0
        st, info = qdrant.collection_info(n)
        if st == 200 and isinstance(info, dict):
            r = info.get("result") or {}
            pts = r.get("points_count") or r.get("vectors_count") or 0
            vec = (((r.get("config") or {}).get("params") or {})
                   .get("vectors") or {})
            if isinstance(vec, dict):
                dim = vec.get("size") or 0
        nodes.append({"id": "coll:" + n, "label": n, "kind": "collection",
                      "points": pts, "dim": dim})
        edges.append(["provider:qdrant", "coll:" + n])
    return {"nodes": nodes, "edges": edges}


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


def _allow(request, activity=False):
    """None = all collections; a set (possibly empty) = allowlist.

    The brain (per-owner files, not a Qdrant collection) is added only for the
    activity feed, which shows brain events filtered per owner. Raw Qdrant
    access never gets a collection named "brain" unless it was granted: it
    would be one collection shared by every key, readable and writable by all."""
    try:
        allow = access.request_qdrant_allow(request)
    except Exception:
        allow = set()
    if allow is not None:
        # allow is already the caller's own collections (memory_spaces); the
        # assistant collection is added in case Qdrant listing failed.
        try:
            from routes.assistant import _user_collection
            allow = set(allow)
            allow.add(_user_collection(request))
            if activity:
                allow.add("brain")
        except Exception:
            pass
    return allow


def _collection_from_path(path: str):
    parts = (path or "").strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "collections":
        return parts[1]
    return None


def _extract_ids(data):
    """Pull point ids from scroll/search/retrieve responses regardless of
    whether payload/vector were requested."""
    out = []
    if not isinstance(data, dict):
        return out
    r = data.get("result")
    def add(it):
        if isinstance(it, dict) and "id" in it:
            out.append(it["id"])
    if isinstance(r, list):
        for it in r:
            add(it)
    elif isinstance(r, dict):
        for it in (r.get("points") or []):
            add(it)
        if ("id" in r) and ("vector" in r or "payload" in r) and not r.get("points"):
            add(r)
    return out


def _is_write_op(method, path):
    m = (method or "GET").upper()
    p = (path or "").rstrip("/")
    if m in ("PUT", "DELETE", "PATCH"):
        return True
    if m == "POST" and (p.endswith("/points") or p.endswith("/points/delete")
                        or p.endswith("/points/batch")):
        return True
    return False


def _ids_from_body(body):
    out = []
    if isinstance(body, dict):
        if isinstance(body.get("ids"), list):
            out.extend(body["ids"])
        for pt in (body.get("points") or []):
            if isinstance(pt, dict) and "id" in pt:
                out.append(pt["id"])
    return [str(x) for x in out]


def _check(allow, name):
    if allow is None:
        return
    if name not in allow:
        raise HTTPException(403, f"collection '{name}' not permitted")


@router.get("/api/addons/qdrant/status")
async def status(request: Request):
    st = qdrant.status()
    host = None
    try:
        host = request.url.hostname
    except Exception:
        pass
    # Only advertise a browser-reachable dashboard when Qdrant is not
    # locked to loopback. Loopback-bound Qdrant is reached via the farm
    # proxy only (that is where per-key collection gating lives).
    if host and st.get("bind_host") not in ("127.0.0.1", "::1", "localhost"):
        try:
            st["dashboard"] = f"http://{host}:{st['container']['http_port']}/dashboard"
        except Exception:
            pass
    else:
        st["dashboard"] = None
    return st


@router.get("/api/addons/qdrant/activity")
async def qdrant_activity(request: Request):
    """Recently touched memory items (Qdrant points + Obsidian notes)."""
    allow = _allow(request, activity=True)
    try:
        import memory_spaces
        oprefix = memory_spaces.vault_prefix(request)
    except Exception:
        oprefix = ""
    return activity.recent(allow=allow, allow_obsidian=oprefix)


QD_CLIENT_TEMPLATE = """# Qdrant via Llama-RPC-Farm — PROXY ONLY

Use ONLY the farm proxy. Do NOT call Qdrant directly on :6333, and do NOT
point QDRANT_URL / QDRANT_HOST at the Qdrant container. Direct access bypasses
farm auth and the Memory Visualizer's activity tracking.

Proxy endpoint: POST <BASE>/api/addons/qdrant/proxy
  (<BASE> is the Llama-RPC-Farm app on :8199 — this is NOT a Qdrant port.)
Auth:  Authorization: Bearer <farm-key>
Body:  {"method":"<GET|POST|PUT|DELETE>","path":"<qdrant path>",
        "body":<json|null>,"params":<json|null>,"headers":<json|null>,
        "track":true}

Request examples:
- list collections:
  {"method":"GET","path":"/collections"}
- collection info (dimension/distance):
  {"method":"GET","path":"/collections/<collection>"}
- search:
  {"method":"POST","path":"/collections/<collection>/points/search","body":{"vector":[...],"limit":5,"with_payload":true}}
- scroll:
  {"method":"POST","path":"/collections/<collection>/points/scroll","body":{"limit":20,"with_payload":true}}
- retrieve by ids:
  {"method":"POST","path":"/collections/<collection>/points","body":{"ids":[<id1>,<id2>],"with_payload":true}}
- upsert:
  {"method":"PUT","path":"/collections/<collection>/points","body":{"points":[{"id":<id>,"vector":[...],"payload":{}}]}}
- delete points:
  {"method":"POST","path":"/collections/<collection>/points/delete","body":{"points":[<id1>]}}
- create collection:
  {"method":"PUT","path":"/collections/<collection>","body":{"vectors":{"size":<dim>,"distance":"Cosine"}}}
- delete collection:
  {"method":"DELETE","path":"/collections/<collection>"}

curl:
```bash
curl -s <BASE>/api/addons/qdrant/proxy \
  -H "Authorization: Bearer <farm-key>" \
  -H "Content-Type: application/json" \
  -d '{"method":"POST","path":"/collections/<collection>/points/scroll","body":{"limit":10,"with_payload":true}}'
```

Python helper:
```python
import requests
FARM = "<BASE>"
KEY = "<farm-key>"
def qdrant(method, path, body=None, params=None, track=True):
    r = requests.post(FARM + "/api/addons/qdrant/proxy",
        headers={"Authorization": "Bearer " + KEY},
        json={"method": method, "path": path, "body": body,
              "params": params, "track": track},
        timeout=60)
    r.raise_for_status()
    return r.json()
```

## Activity tracking (Memory Visualizer)
Every point read/write through this proxy is recorded automatically and
drives the Memory Visualizer's activity lights. Keep "track" true (the default). Set
"track": false ONLY for automated bulk scans/backups you do not want to
light the brain.

## Setup checklist for an AI assistant
1. GET /collections through the proxy; use only collections granted to the key.
2. GET /collections/<name> to read vector size + distance.
3. Search/scroll/retrieve through the proxy before writing; never invent ids/vectors.
4. Upsert with vectors matching the collection dimension; delete by point id.
5. Do not use qdrant_url, :6333, or the Qdrant container directly.

Notes:
- The access key sees only its granted collections (proxy enforces this).
- The proxy response is the raw Qdrant JSON result.
"""


@router.get("/api/addons/qdrant/client-config")
async def qdrant_client_config(request: Request):
    base = str(request.base_url).rstrip("/")
    return {"text": QD_CLIENT_TEMPLATE.replace("<BASE>", base)}


@router.post("/api/addons/qdrant/install")
async def install(request: Request):
    _require_admin()
    return qdrant.install()


class ConfigIn(pydantic.BaseModel):
    container: str | None = None
    image: str | None = None
    http_port: int | None = None
    grpc_port: int | None = None
    storage_dir: str | None = None
    restart: str | None = None
    bind_mode: str | None = None
    extra_args: list[str] | str | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    api_key: str | None = None
    bind_host: str | None = None


@router.get("/api/addons/qdrant/config")
async def get_config(request: Request):
    _require_admin()
    s = dict(qdrant.settings())
    s["api_key_set"] = bool(s.pop("api_key", "") or "")
    s["env_keys"] = sorted((s.pop("env", {}) or {}).keys())
    return s


@router.patch("/api/addons/qdrant/config")
async def set_config(k: ConfigIn, request: Request):
    _require_admin()
    patch = k.model_dump(exclude_none=True)
    return qdrant.save_settings(patch)


@router.post("/api/addons/qdrant/recreate")
async def recreate(request: Request):
    """Remove the container and re-run it with the current Docker config
    (e.g. after changing storage_dir/image/ports). Data on the bind mount
    is preserved."""
    _require_admin()
    qdrant.remove()
    return qdrant.install()


@router.post("/api/addons/qdrant/start")
async def start(request: Request):
    _require_admin()
    return qdrant.start()


@router.post("/api/addons/qdrant/stop")
async def stop(request: Request):
    _require_admin()
    return qdrant.stop()


@router.post("/api/addons/qdrant/restart")
async def restart(request: Request):
    _require_admin()
    return qdrant.restart()


@router.post("/api/addons/qdrant/remove")
async def remove(request: Request):
    _require_admin()
    return qdrant.remove()


@router.post("/api/addons/qdrant/uninstall")
async def uninstall(request: Request):
    _require_admin()
    res = qdrant.remove()
    return {"ok": res.get("ok"), "detail": res,
            "data_preserved": qdrant.settings()["storage_dir"]}


@router.get("/api/addons/qdrant/logs")
async def logs(request: Request, tail: int = 200):
    _require_admin()
    return qdrant.logs(tail)


@router.get("/api/addons/qdrant/collections")
async def list_collections(request: Request):
    allow = _allow(request)
    names = qdrant.collections()
    if allow is not None:
        names = [n for n in names if n in allow]
    return {"collections": names, "url": qdrant.settings()["url"]}


class CollectionIn(pydantic.BaseModel):
    name: str
    size: int = 768
    distance: str = "Cosine"


@router.post("/api/addons/qdrant/collections")
async def create_collection(k: CollectionIn, request: Request):
    _require_admin()
    name = (k.name or "").strip()
    if not name:
        raise HTTPException(400, "name required")
    st, data = qdrant.create_collection(name, k.size, k.distance)
    return JSONResponse(status_code=st if st else 502, content=data)


@router.get("/api/addons/qdrant/collections/{name}")
async def collection_info(name: str, request: Request):
    _check(_allow(request), name)
    st, data = qdrant.collection_info(name)
    return JSONResponse(status_code=st if st else 502, content=data)


@router.get("/api/addons/qdrant/collections/{name}/sample")
async def sample_points(name: str, request: Request, limit: int = 250):
    """Sample points WITH vectors for the in-app vector graph."""
    _check(_allow(request), name)
    limit = max(10, min(int(limit or 250), 500))
    st, data = qdrant.request(
        "POST", f"/collections/{name}/points/scroll",
        {"limit": limit, "with_vector": True, "with_payload": True},
        track=False)
    if st != 200 or not isinstance(data, dict):
        return JSONResponse(status_code=st if st else 502, content=data)
    pts = ((data.get("result") or {}).get("points") or [])
    out = []
    dim = None
    for p in pts:
        v = p.get("vector")
        if isinstance(v, dict):
            v = next(iter(v.values()), []) if v else []
        if not isinstance(v, list) or not v:
            continue
        dim = dim or len(v)
        payload = p.get("payload") or {}
        label = ""
        for key in ("text", "title", "name", "content", "question", "chunk",
                    "path", "source"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                label = val.strip()
                break
        if not label:
            label = str(p.get("id"))
        out.append({"id": p.get("id"), "v": v, "label": label[:120]})
    return {"points": out, "dim": dim, "count": len(out),
            "scanned": len(pts)}


def _search_edges(name, ids, vecs, k=2, batch=64):
    edges, seen = [], set()
    for start in range(0, len(ids), batch):
        searches = [{"vector": v, "limit": min(64, k + 2),
                     "with_payload": False}
                    for v in vecs[start:start + batch]]
        try:
            st, data = qdrant.request(
                "POST", f"/collections/{name}/points/search/batch",
                {"searches": searches}, track=False)
        except Exception:  # noqa: BLE001
            return []
        if st != 200 or not isinstance(data, dict):
            return []
        results = data.get("result") or []
        for off, hits in enumerate(results):
            if start + off >= len(ids):
                break
            src = ids[start + off]
            added = 0
            for hit in hits or []:
                dst = str(hit.get("id"))
                if dst == src:
                    continue
                a, b = (src, dst) if src < dst else (dst, src)
                key = a + "\0" + b
                if key in seen:
                    continue
                seen.add(key)
                edges.append([a, b])
                added += 1
                if added >= k:
                    break
    return edges


def _semantic_layout(coords, pts, edges, iterations=8, alpha=0.22):
    """Pull semantic neighbours together before the visualizer draws them.

    PCA keeps global variance but often separates kNN neighbours. A short
    Laplacian relaxation on the real kNN graph groups connected points while
    re-normalising so the overall cloud does not collapse.
    """
    n = min(len(coords), len(pts))
    if n < 3 or not edges:
        return coords
    ids = {str(p.get("id")): i for i, p in enumerate(pts[:n])}
    adj = [[] for _ in range(n)]
    for e in edges:
        try:
            a, b = ids[str(e[0])], ids[str(e[1])]
        except (KeyError, IndexError):
            continue
        if a == b:
            continue
        adj[a].append(b)
        adj[b].append(a)
    work = [[float(c[0]), float(c[1]), float(c[2])]
            for c in coords[:n]]
    for _ in range(max(1, iterations)):
        nxt = []
        for i, c in enumerate(work):
            nb = adj[i]
            if not nb:
                nxt.append(c)
                continue
            ax = ay = az = 0.0
            for j in nb:
                q = work[j]
                ax += q[0]; ay += q[1]; az += q[2]
            m = len(nb)
            nxt.append([c[0] * (1 - alpha) + (ax / m) * alpha,
                        c[1] * (1 - alpha) + (ay / m) * alpha,
                        c[2] * (1 - alpha) + (az / m) * alpha])
        work = nxt
        mx = sum(c[0] for c in work) / n
        my = sum(c[1] for c in work) / n
        mz = sum(c[2] for c in work) / n
        radius = max((math.hypot(c[0] - mx, c[1] - my, c[2] - mz)
                       for c in work), default=0.0) or 1.0
        work = [[(c[0] - mx) / radius, (c[1] - my) / radius,
                 (c[2] - mz) / radius] for c in work]
    if len(coords) > n:
        work.extend(list(c) for c in coords[n:])
    return work


_P3D_LOCK = threading.Lock()
_P3D_CACHE = {}


def _cluster_chunks(coords, k_target=None, squeeze=0.38, iterations=8):
    """Pack semantically-close points into compact local chunks.

    The graph layout already groups neighbours; k-means over that layout then
    shrinks each cluster around its own centre. This avoids the uniform
    all-around sphere look, especially for sparse collections.
    """
    n = len(coords)
    if n < 12:
        return coords
    k = k_target or int(round(max(4, min(48, n / 80.0))))
    k = max(2, min(k, n))
    pts = [[float(c[0]), float(c[1]), float(c[2])] for c in coords]
    # deterministic spread-out seeds
    cent = [list(pts[(i * n) // k]) for i in range(k)]
    assign = [0] * n
    for _ in range(max(1, iterations)):
        for i, p in enumerate(pts):
            bi, bd = 0, float("inf")
            for c, q in enumerate(cent):
                dx = p[0] - q[0]; dy = p[1] - q[1]; dz = p[2] - q[2]
                d = dx * dx + dy * dy + dz * dz
                if d < bd: bd, bi = d, c
            assign[i] = bi
        sums = [[0.0, 0.0, 0.0, 0] for _ in range(k)]
        for i, p in enumerate(pts):
            a = assign[i]; t = sums[a]
            t[0] += p[0]; t[1] += p[1]; t[2] += p[2]; t[3] += 1
        for c in range(k):
            if sums[c][3]:
                cent[c] = [sums[c][0] / sums[c][3], sums[c][1] / sums[c][3],
                           sums[c][2] / sums[c][3]]
    out = []
    for i, p in enumerate(pts):
        c = cent[assign[i]]
        out.append([c[0] + (p[0] - c[0]) * squeeze,
                    c[1] + (p[1] - c[1]) * squeeze,
                    c[2] + (p[2] - c[2]) * squeeze])
    mx = sum(c[0] for c in out) / n
    my = sum(c[1] for c in out) / n
    mz = sum(c[2] for c in out) / n
    radius = max((math.hypot(c[0] - mx, c[1] - my, c[2] - mz)
                   for c in out), default=0.0) or 1.0
    return [[(c[0] - mx) / radius, (c[1] - my) / radius,
             (c[2] - mz) / radius] for c in out]


def _spring_layout(coords, pts, edges, target=0.18, iterations=20, strength=0.25):
    """Shorten semantic edges directly, then renormalise.

    This is the missing piece for sparse collections: PCA/smoothing can leave
    a few very long kNN edges, which show up as giant activity jumps. The
    spring pass pulls only over-long edges together and keeps every point
    distinct.
    """
    n = min(len(coords), len(pts))
    if n < 3 or not edges:
        return coords
    ids = {str(p.get("id")): i for i, p in enumerate(pts[:n])}
    adj = [[] for _ in range(n)]
    for e in edges:
        try:
            a, b = ids[str(e[0])], ids[str(e[1])]
        except (KeyError, IndexError):
            continue
        if a != b:
            adj[a].append(b); adj[b].append(a)
    w = [[float(c[0]), float(c[1]), float(c[2])] for c in coords[:n]]
    for _ in range(max(1, iterations)):
        force = [[0.0, 0.0, 0.0] for _ in range(n)]
        for i in range(n):
            for j in adj[i]:
                if j <= i:
                    continue
                dx = w[j][0] - w[i][0]; dy = w[j][1] - w[i][1]
                dz = w[j][2] - w[i][2]
                dist = math.hypot(dx, dy, dz) or 1e-9
                if dist <= target:
                    continue
                f = (dist - target) / dist * strength
                force[i][0] += dx * f; force[i][1] += dy * f; force[i][2] += dz * f
                force[j][0] -= dx * f; force[j][1] -= dy * f; force[j][2] -= dz * f
        for i in range(n):
            w[i][0] += force[i][0]; w[i][1] += force[i][1]; w[i][2] += force[i][2]
        mx = sum(c[0] for c in w) / n
        my = sum(c[1] for c in w) / n
        mz = sum(c[2] for c in w) / n
        radius = max((math.hypot(c[0] - mx, c[1] - my, c[2] - mz)
                       for c in w), default=0.0) or 1.0
        w = [[(c[0] - mx) / radius, (c[1] - my) / radius,
              (c[2] - mz) / radius] for c in w]
    if len(coords) > n:
        w.extend(list(c) for c in coords[n:])
    return w


_EDGE_LOCK = threading.Lock()
_EDGE_CACHE = {}


def _semantic_edges(name, pts, k=2):
    """kNN edges from the real vectors, cached and grown incrementally.

    Re-scrolling all points is still needed for coordinates, but Qdrant HNSW
    search is only run for new ids. Repeat views of an unchanged collection
    return immediately.
    """
    ids = [str(p.get("id")) for p in pts]
    vecs = [p.get("v") for p in pts]
    sig = tuple(ids)
    with _EDGE_LOCK:
        cache = _EDGE_CACHE.get(name)
        if cache and cache.get("sig") == sig:
            return cache.get("edges") or []
        edges = None
        if cache:
            known = set(cache.get("ids") or ())
            current = set(ids)
            if known and known.issubset(current) and len(current) > len(known):
                new_idx = [i for i, pid in enumerate(ids) if pid not in known]
                fresh = _search_edges(name, [ids[i] for i in new_idx],
                                      [vecs[i] for i in new_idx], k)
                if fresh:
                    edges = list(cache.get("edges") or [])
                    seen = {tuple(e) for e in edges}
                    for e in fresh:
                        key = (e[0], e[1]) if e[0] < e[1] else (e[1], e[0])
                        if key not in seen:
                            seen.add(key)
                            edges.append([key[0], key[1]])
        if edges is None:
            edges = _search_edges(name, ids, vecs, k)
        _EDGE_CACHE[name] = {"sig": sig, "ids": list(ids), "edges": edges}
        if len(_EDGE_CACHE) > 8:
            _EDGE_CACHE.pop(next(iter(_EDGE_CACHE)))
        return edges


@router.get("/api/addons/qdrant/collections/{name}/points3d")
def points3d(name: str, request: Request, max: int = 20000):
    _check(_allow(request), name)
    key = (name, int(max or 20000))
    now = time.time()
    hit = _P3D_CACHE.get(key)
    if hit and now - hit[0] < 3.0:
        return hit[1]
    with _P3D_LOCK:
        hit = _P3D_CACHE.get(key)
        if hit and time.time() - hit[0] < 3.0:
            return hit[1]
        result = _points3d_run(name, request, max)
        if isinstance(result, dict) and result.get("points") is not None:
            _P3D_CACHE[key] = (time.time(), result)
            if len(_P3D_CACHE) > 16:
                _P3D_CACHE.pop(next(iter(_P3D_CACHE)))
        return result


def _points3d_run(name: str, request: Request, max: int = 20000):
    """ALL points for a collection, PCA-projected to 3D for the visualizer."""
    _check(_allow(request), name)
    cap = int(max or 20000)
    cap = min(cap, 20000)
    if cap < 1:
        cap = 1
    pts = []
    offset = None
    dim = None
    while len(pts) < cap:
        body = {"limit": min(1000, cap - len(pts)), "with_vector": True,
                "with_payload": True}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body,
            track=False)
        if st != 200 or not isinstance(data, dict):
            if not pts:
                return JSONResponse(status_code=st if st else 502,
                                    content=data)
            break
        res = data.get("result") or {}
        batch = res.get("points") or []
        for p in batch:
            v = p.get("vector")
            if isinstance(v, dict):
                v = next(iter(v.values()), []) if v else []
            if not isinstance(v, list) or not v:
                continue
            dim = dim or len(v)
            payload = p.get("payload") or {}
            label = ""
            for key in ("text", "title", "name", "content", "question",
                        "chunk", "path", "source"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    label = val.strip()
                    break
            if not label:
                label = str(p.get("id"))
            pts.append({"id": p.get("id"), "v": v, "label": label[:120]})
        offset = res.get("next_page_offset")
        if not batch or offset is None:
            break
    if not pts:
        return {"points": [], "count": 0, "dim": dim, "method": "none"}
    coords, method = viz.project([p["v"] for p in pts])
    edges = _semantic_edges(name, pts)
    coords = _semantic_layout(coords, pts, edges)
    coords = _cluster_chunks(coords)
    coords = _spring_layout(coords, pts, edges)
    out = []
    for i, p in enumerate(pts):
        c = list(coords[i]) if i < len(coords) else []
        c = (c + [0.0, 0.0, 0.0])[:3]  # projector may return <3 axes
        out.append({"id": p["id"], "label": p["label"],
                    "x": c[0], "y": c[1], "z": c[2]})
    return {"points": out, "count": len(out), "dim": dim, "method": method,
            "edges": edges}


@router.get("/api/addons/qdrant/collections/{name}/points/{point_id}/detail")
async def point_detail(name: str, point_id: str, request: Request):
    """One point's payload plus its reconstructed source document.

    The visualizer only receives projected coordinates, so this is the
    drill-down: the chunk payload, and for RAG-ingested chunks the whole
    source document rebuilt from `doc_id` with the chunk's byte range marked.
    """
    _check(_allow(request), name)
    st, data = qdrant.request(
        "GET", f"/collections/{name}/points/{point_id}", track=False)
    if st != 200 or not isinstance(data, dict):
        return JSONResponse(status_code=st if st else 502, content=data)
    res = data.get("result")
    if isinstance(res, list):
        res = res[0] if res else None
    if not isinstance(res, dict):
        raise HTTPException(404, "point not found")
    try:
        activity.record(name, [str(point_id)], "GET")
        activity.bump_data()
    except Exception:
        pass
    payload = res.get("payload") or {}
    vec = res.get("vector")
    if isinstance(vec, dict):
        vec = next(iter(vec.values()), []) if vec else []
    dim = len(vec) if isinstance(vec, list) else None
    out = {"id": res.get("id"), "payload": payload, "vector_dim": dim,
           "document": None, "highlight": None}

    doc_id = payload.get("doc_id")
    if doc_id:
        from farm_addons import ingest
        try:
            doc = await ingest.reconstruct(name, str(doc_id))
        except Exception:  # noqa: BLE001 — detail view must not 500
            doc = None
        if doc:
            out["document"] = doc
            text = doc.get("text") or ""
            start = payload.get("start")
            end = payload.get("end")
            if isinstance(start, int) and isinstance(end, int) and end >= start:
                start = max(0, min(start, len(text)))
                end = max(start, min(end, len(text)))
                out["highlight"] = {
                    "start": start, "end": end,
                    "text": text[start:end],
                    "chunk_index": payload.get("chunk_index"),
                }
    return out


@router.delete("/api/addons/qdrant/collections/{name}")
async def delete_collection(name: str, request: Request):
    allow = _allow(request)
    if allow is not None:
        _check(allow, name)
    elif not (access.is_admin(None) or access.first_run()):
        raise HTTPException(404, "not found")
    st, data = qdrant.delete_collection(name)
    return JSONResponse(status_code=st if st else 502, content=data)


class ProxyIn(pydantic.BaseModel):
    method: str = "GET"
    path: str
    body: Any = None
    params: dict | None = None
    headers: dict | None = None
    track: bool = True


async def _do_proxy(provider: str, p: ProxyIn, request: Request):
    """Provider-generic passthrough; only active when the provider is installed."""
    entry = rag.get_provider(provider)
    if entry is None:
        raise HTTPException(404, f"unknown RAG provider '{provider}'")
    stt = entry["status"]()
    if not stt.get("installed"):
        raise HTTPException(503, f"RAG provider '{provider}' is not installed")
    if not stt.get("running"):
        raise HTTPException(503, f"RAG provider '{provider}' is not running")
    allow = _allow(request)
    path = p.path or ""
    if not path.startswith("/"):
        path = "/" + path
    if provider == "qdrant":
        if allow is not None:
            name = _collection_from_path(path)
            if name is None:
                raise HTTPException(
                    403, "this key may only use collection-scoped Qdrant calls")
            _check(allow, name)
    elif not (access.is_admin(None) or access.first_run()):
        raise HTTPException(404, "not found")
    mod = importlib.import_module(entry["module"])
    st, hdrs, raw = mod.request_raw(p.method, path, p.body, p.params, p.headers)
    if provider == "qdrant" and p.track:
        try:
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {}
            coll = _collection_from_path(path) or ""
            activity.record(coll, _extract_ids(parsed), p.method)
            if _is_write_op(p.method, path):
                activity.bump_data()
                wids = _ids_from_body(p.body)
                if wids:
                    activity.record(coll, wids, p.method)
        except Exception:
            pass
    if not st:
        return JSONResponse(status_code=502, content={
            "error": raw.decode("utf-8", "replace")[:500]})
    out = {}
    for k, v in (hdrs or {}).items():
        if k.lower() in ("content-type", "content-disposition"):
            out[k] = v
    return Response(content=raw, status_code=st, headers=out)


@router.post("/api/addons/qdrant/proxy")
async def proxy(p: ProxyIn, request: Request):
    """Backwards-compatible Qdrant proxy."""
    return await _do_proxy("qdrant", p, request)


@router.post("/api/addons/rag/{provider}/proxy")
async def rag_proxy(provider: str, p: ProxyIn, request: Request):
    """Provider-generic RAG passthrough (Qdrant today; more later)."""
    return await _do_proxy(provider, p, request)
