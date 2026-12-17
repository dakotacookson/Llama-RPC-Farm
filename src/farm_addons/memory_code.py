"""Git-guarded codebase indexing in Qdrant for the federated memory router."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import threading
import time

from . import config, ingest, qdrant

_LOCK = threading.RLock()
_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java",
    ".kt", ".kts", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".swift", ".scala", ".sh", ".bash", ".zsh", ".sql", ".md", ".json",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".html", ".css", ".scss",
    ".vue", ".svelte", ".proto", ".graphql", ".gql",
}
_CODE_EXTENSIONS = {e for e in _EXTENSIONS
                    if e not in {".md", ".json", ".yaml", ".yml",
                                 ".toml", ".ini", ".cfg"}}
INDEX_SCHEMA = 2

_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "dist", "build", ".venv", "venv",
    "__pycache__", ".mypy_cache", ".pytest_cache", "target", ".next",
    "vendor", "third_party", "coverage",
}
_SKIP_NAMES = {
    ".env", ".env.local", ".env.production", "id_rsa", "id_ed25519",
}
_SECRET_RE = re.compile(r"(secret|token|password|passwd|private[_-]?key)",
                         re.I)


def _state_path() -> str:
    return os.path.join(config.config_dir(), "farm_addons",
                        "code_index.json")


def _load() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _git(workspace: str, *args: str) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", workspace, *args], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"git unavailable: {e}") from e
    if r.returncode != 0:
        raise ValueError((r.stderr or "not a git repository").strip()[:300])
    return (r.stdout or "").strip()


def git_root(workspace: str) -> tuple[str, str]:
    ws = os.path.realpath(os.path.expanduser(str(workspace or "")))
    if not os.path.isdir(ws):
        raise ValueError("workspace directory does not exist")
    root = os.path.realpath(_git(ws, "rev-parse", "--show-toplevel"))
    if root != ws and not ws.startswith(root + os.sep):
        raise ValueError("workspace is outside its git root")
    return root, _git(root, "rev-parse", "HEAD")


def default_collection(root: str, owner: str = "") -> str:
    """Per owner: two people indexing the same folder never share an index."""
    key = (str(owner) + ":" + root) if owner else root
    return "code-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def collection_owner(coll: str) -> str:
    """The owner whose code index this collection is ("" if none)."""
    coll = str(coll or "")
    with _LOCK:
        for owner, ent in _load().items():
            if str((ent or {}).get("collection") or "") == coll:
                return str(owner)
    return ""


def git_fingerprint(root: str) -> str:
    """HEAD + tracked working-tree state. Changes when a commit/pull/edit lands."""
    head = _git(root, "rev-parse", "HEAD")
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    return hashlib.sha256((branch + "\n" + head + "\n" + status).encode()).hexdigest()


def register(owner: str, *, collection: str, workspace: str, root: str,
             commit: str, files: int, chunks: int, model: str = "",
             fingerprint: str = "", auto: bool | None = None,
             schema: int | None = None) -> dict:
    prev = active(owner)
    if auto is None:
        auto = bool(prev.get("auto"))
    entry = {
        "owner": str(owner or ""), "collection": collection,
        "workspace": workspace, "root": root, "commit": commit,
        "files": int(files), "chunks": int(chunks), "model": model,
        "fingerprint": fingerprint or prev.get("fingerprint", ""),
        "auto": bool(auto),
        "schema": int(schema if schema is not None
                      else (prev.get("schema") or 0)),
        "updated": time.time(),
    }
    with _LOCK:
        data = _load()
        data[str(owner or "")] = entry
        _save(data)
    return entry


def active(owner: str) -> dict:
    with _LOCK:
        return dict(_load().get(str(owner or "")) or {})


def _code_files(root: str, limit: int) -> list[str]:
    out = _git(root, "ls-files", "-z")
    files = []
    for name in out.split("\0"):
        if not name:
            continue
        lower = name.lower()
        parts = set(lower.replace("\\", "/").split("/"))
        if parts & _SKIP_DIRS:
            continue
        base = os.path.basename(lower)
        if base in _SKIP_NAMES or _SECRET_RE.search(base):
            continue
        if os.path.splitext(lower)[1] not in _CODE_EXTENSIONS:
            continue
        path = os.path.join(root, name)
        try:
            if os.path.getsize(path) > 400_000:
                continue
        except OSError:
            continue
        files.append(path)
        if len(files) >= limit:
            break
    return files


def _points_count(coll: str) -> int:
    try:
        st, b = qdrant.request("GET", f"/collections/{coll}", track=False)
        if st == 200:
            return int((b.get("result") or {}).get("points_count") or 0)
    except Exception:
        pass
    return 0


def _changed_paths(root: str, old_commit: str):
    changed, deleted = set(), set()
    try:
        out = _git(root, "diff", "--name-status", f"{old_commit}..HEAD")
        for line in (out or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            st, path = parts[0], parts[-1]
            if st.startswith("D"):
                deleted.add(path)
            else:
                changed.add(path)
                if st.startswith("R") and len(parts) > 2:
                    deleted.add(parts[1])
    except Exception:
        return None
    try:
        out = _git(root, "status", "--porcelain", "--untracked-files=all")
        for line in (out or "").splitlines():
            if len(line) < 4:
                continue
            st, path = line[:2], line[3:]
            if " -> " in path:
                old, new = path.split(" -> ", 1)
                deleted.add(old)
                changed.add(new)
                continue
            if "D" in st:
                deleted.add(path)
            elif st.strip():
                changed.add(path)
    except Exception:
        pass
    return changed, deleted


_GLOBAL_INDEX_LOCK = threading.Lock()
_INDEXING: set = set()


def is_indexing(owner: str | None = None) -> bool:
    if owner is None:
        return bool(_INDEXING)
    return str(owner) in _INDEXING


async def index_codebase(owner: str, workspace: str, collection: str = "",
                         model: str = "", *, limit: int = 800,
                         auto: bool | None = None,
                         api_key: str = "", full: bool = False) -> dict:
    if not model:
        raise ValueError("embedding model is required")
    owner_s = str(owner or "")
    # One embedder (often parallel=1 locally) => one index job at a time
    # across all owners, not just per user.
    if not _GLOBAL_INDEX_LOCK.acquire(blocking=False):
        return {"skipped": "already indexing", "collection": collection}
    _INDEXING.add(owner_s)
    try:
        try:
            import secrets_vault
            if api_key:
                secrets_vault.set_auto_index_key(owner_s, api_key)
            elif auto:
                api_key = secrets_vault.get_auto_index_key(owner_s) or ""
        except Exception:
            pass
        # Do not start while the swap daemon is being reloaded: that tears
        # down the embedding model mid-ingest.
        try:
            import swap_manager
            while swap_manager.reload_state.get("active"):
                await asyncio.sleep(0.5)
        except Exception:
            pass
        return await _index_codebase_locked(
            owner, workspace, collection, model, limit=limit, auto=auto,
            api_key=api_key, full=full)
    finally:
        _INDEXING.discard(owner_s)
        _GLOBAL_INDEX_LOCK.release()


async def _index_codebase_locked(owner: str, workspace: str, collection: str,
                                 model: str, *, limit: int = 800,
                                 auto: bool | None = None,
                                 api_key: str = "", full: bool = False) -> dict:
    root, commit = git_root(workspace)
    prev_entry = active(owner)
    coll = str(collection or "").strip()
    if coll:
        # Never write into (or rebuild) another person's code index.
        held = collection_owner(coll)
        if held and held != str(owner or ""):
            raise ValueError(f"collection '{coll}' belongs to someone else")
    else:
        same_root = (os.path.realpath(str(prev_entry.get("root") or ""))
                     == os.path.realpath(root))
        coll = (str(prev_entry.get("collection") or "") if same_root else ""
                ) or default_collection(root, owner)
    files = _code_files(root, max(1, min(int(limit or 800), 3000)))
    if not files:
        raise ValueError("no indexable code files found")
    rel = {os.path.relpath(p, root).replace(os.sep, "/"): p for p in files}
    prev = active(owner)
    try:
        prev_root = os.path.realpath(str(prev.get("root")
                                        or prev.get("workspace") or ""))
    except Exception:
        prev_root = ""
    schema_ok = int(prev.get("schema") or 0) == INDEX_SCHEMA
    incremental = (not full and bool(prev) and prev_root == root and schema_ok
                   and bool(prev.get("commit")))
    changed, deleted = set(rel), set()
    if incremental:
        _ch = _changed_paths(root, str(prev.get("commit")))
        if _ch is None:
            incremental = False
        else:
            changed, deleted = _ch
            changed = {p for p in changed if p in rel}
            if not changed and not deleted:
                try:
                    fp = git_fingerprint(root)
                except Exception:
                    fp = ""
                entry = register(owner, collection=coll,
                                 workspace=str(workspace), root=root,
                                 commit=commit, files=len(files),
                                 chunks=int(prev.get("chunks") or 0),
                                 model=model, fingerprint=fp, auto=auto,
                                 schema=INDEX_SCHEMA)
                return {"collection": coll, "skipped": "unchanged",
                        "code_index": entry}
    if not incremental and (not prev or (prev_root == root and not schema_ok)):
        # First index or a chunking/label-schema change: the code collection
        # is derived, so rebuild it cleanly instead of mixing old points.
        try:
            st, info = qdrant.collection_info(coll)
            pts = int(((info or {}).get("result") or {}).get(
                "points_count") or 0) if st == 200 else 0
            if not prev or pts or not schema_ok:
                qdrant.delete_collection(coll)
                config.set_rag_collection_meta(coll, {})
        except Exception:
            pass
    if incremental:
        if deleted:
            try:
                await asyncio.to_thread(ingest.delete_sources, coll,
                                        sorted(deleted))
            except Exception:
                pass
        sources = [{"type": "file", "path": rel[p], "label": p}
                   for p in sorted(changed)]
        if not sources:
            try:
                fp = git_fingerprint(root)
            except Exception:
                fp = ""
            entry = register(owner, collection=coll, workspace=str(workspace),
                             root=root, commit=commit, files=len(files),
                             chunks=int(prev.get("chunks") or 0), model=model,
                             fingerprint=fp, auto=auto, schema=INDEX_SCHEMA)
            return {"collection": coll, "skipped": "only deletions",
                    "deleted": len(deleted), "code_index": entry}
    else:
        sources = [{"type": "file", "path": p, "label": r}
                   for r, p in rel.items()]
    result = await ingest.ingest(
        coll, model, sources, chunk_size=2000, overlap=200, owner=owner,
        max_chunks=0, api_key=api_key, code=True)
    if result.get("stored") == "brain":
        return {**result, "code_index": {
            "stored": "brain", "workspace": str(workspace),
            "root": root, "files": len(files)}}
    try:
        fp = git_fingerprint(root)
    except Exception:
        fp = ""
    chunks = _points_count(coll) or int(result.get("chunks") or 0)
    entry = register(owner, collection=coll, workspace=str(workspace),
                     root=root, commit=commit, files=len(files),
                     chunks=chunks, model=model, fingerprint=fp, auto=auto,
                     schema=INDEX_SCHEMA)
    return {**result, "code_index": entry, "incremental": incremental,
            "changed": len(changed), "deleted": len(deleted)}


async def search_code(owner: str, query: str, *, k: int = 4,
                      collection: str = "", model: str = "",
                      api_key: str = "") -> list:
    entry = active(owner)
    coll = str(collection or entry.get("collection") or "").strip()
    emb = str(model or entry.get("model") or "").strip()
    if not coll or not emb or not str(query or "").strip():
        return []
    try:
        vectors = await asyncio.wait_for(
            ingest.embed_texts(emb, [query], api_key=api_key), timeout=8.0)
    except Exception:  # noqa: BLE001 - code search is optional
        return []
    if not vectors or not vectors[0]:
        return []
    st, body = qdrant.request(
        "POST", f"/collections/{coll}/points/search",
        {"vector": vectors[0], "limit": max(1, min(int(k or 4), 12)),
         "with_payload": True})
    if st != 200 or not isinstance(body, dict):
        return []
    hits = []
    for point in body.get("result") or []:
        payload = point.get("payload") or {}
        text = str(payload.get("text") or payload.get("context") or "")
        if not text:
            continue
        source = str(payload.get("source") or payload.get("path") or coll)
        hits.append({
            "id": str(point.get("id") or source),
            "doc_id": str(payload.get("doc_id") or point.get("id") or source),
            "source": "code:" + source,
            "title": str(payload.get("title") or os.path.basename(source)),
            "text": text,
            "context": str(payload.get("context") or text),
            "score": point.get("score"),
            "origin": "owner",
            "kind": "code",
            "scope": "code:" + str(owner or ""),
            "commit": entry.get("commit") or "",
            "workspace": entry.get("workspace") or "",
        })
    return hits

def all_entries() -> list:
    with _LOCK:
        return [dict(v) for v in (_load() or {}).values()
                if isinstance(v, dict) and v.get("owner")]


def set_auto(owner: str, auto: bool) -> dict:
    with _LOCK:
        data = _load()
        ent = data.get(str(owner or ""))
        if not isinstance(ent, dict):
            return {}
        ent["auto"] = bool(auto)
        ent["updated"] = time.time()
        data[str(owner or "")] = ent
        _save(data)
        return dict(ent)


_WATCH_TASK = None
_WATCH_PENDING: dict = {}


async def _autoindex_watch(interval: float = 60.0) -> None:
    """Reindex any auto-enabled code workspace whose git fingerprint changed.

    Requires the same fingerprint on two consecutive polls (edits settle),
    so a burst of saves does not trigger an index on every tick.
    """
    while True:
        try:
            await asyncio.sleep(max(10.0, float(interval)))
        except asyncio.CancelledError:
            raise
        for ent in all_entries():
            if not ent.get("auto"):
                continue
            owner = str(ent.get("owner") or "")
            root = str(ent.get("root") or ent.get("workspace") or "")
            if not owner or not root or not os.path.isdir(root):
                continue
            try:
                fp = git_fingerprint(root)
            except Exception:
                continue
            if fp == ent.get("fingerprint"):
                _WATCH_PENDING.pop(owner, None)
                continue
            if _WATCH_PENDING.get(owner) != fp:
                _WATCH_PENDING[owner] = fp
                continue
            try:
                await index_codebase(owner, root, str(ent.get("collection") or ""),
                                     str(ent.get("model") or ""), auto=True)
                _WATCH_PENDING.pop(owner, None)
            except Exception:
                pass


def start_autoindex_watch(interval: float = 60.0) -> None:
    global _WATCH_TASK
    if _WATCH_TASK is not None and not _WATCH_TASK.done():
        return
    try:
        _WATCH_TASK = asyncio.get_running_loop().create_task(
            _autoindex_watch(interval))
    except RuntimeError:
        _WATCH_TASK = None


def stop_autoindex_watch() -> None:
    global _WATCH_TASK
    if _WATCH_TASK is not None:
        _WATCH_TASK.cancel()
        _WATCH_TASK = None
