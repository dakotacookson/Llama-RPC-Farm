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


def default_collection(root: str) -> str:
    return "code-" + hashlib.sha1(root.encode("utf-8")).hexdigest()[:12]


def register(owner: str, *, collection: str, workspace: str, root: str,
             commit: str, files: int, chunks: int, model: str = "") -> dict:
    entry = {
        "owner": str(owner or ""), "collection": collection,
        "workspace": workspace, "root": root, "commit": commit,
        "files": int(files), "chunks": int(chunks), "model": model,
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
        if os.path.splitext(lower)[1] not in _EXTENSIONS:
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


async def index_codebase(owner: str, workspace: str, collection: str = "",
                         model: str = "", *, limit: int = 800) -> dict:
    if not model:
        raise ValueError("embedding model is required")
    root, commit = git_root(workspace)
    coll = str(collection or "").strip() or default_collection(root)
    files = _code_files(root, max(1, min(int(limit or 800), 3000)))
    if not files:
        raise ValueError("no indexable code files found")
    sources = [{"type": "file", "path": p} for p in files]
    result = await ingest.ingest(
        coll, model, sources, chunk_size=1200, overlap=120, owner=owner)
    if result.get("stored") == "brain":
        return {**result, "code_index": {
            "stored": "brain", "workspace": str(workspace),
            "root": root, "files": len(files)}}
    entry = register(owner, collection=coll, workspace=str(workspace),
                     root=root, commit=commit, files=len(files),
                     chunks=int(result.get("chunks") or 0), model=model)
    return {**result, "code_index": entry}


async def search_code(owner: str, query: str, *, k: int = 4,
                      collection: str = "", model: str = "") -> list:
    entry = active(owner)
    coll = str(collection or entry.get("collection") or "").strip()
    emb = str(model or entry.get("model") or "").strip()
    if not coll or not emb or not str(query or "").strip():
        return []
    try:
        vectors = await asyncio.wait_for(
            ingest.embed_texts(emb, [query]), timeout=8.0)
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
