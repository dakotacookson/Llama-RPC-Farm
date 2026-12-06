from __future__ import annotations

import json
import os
import re

from runtime_paths import asset_dir

_MAX_CHARS = 120000
_MAX_SEARCH = 20


def _root() -> str:
    base = os.path.join(asset_dir(), "docs")
    return base if os.path.isdir(base) else ""


def _files() -> list[str]:
    root = _root()
    if not root:
        return []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if n.endswith(".md") and os.path.isfile(os.path.join(root, n))]


def _slug(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _title(text: str, slug: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or slug
    return slug


def _description(text: str) -> str:
    for line in text.splitlines():
        t = line.strip()
        if not t or t.startswith(("#", "```", "|", "-", "*", ">", "<")):
            continue
        return t[:240]
    return ""


def list_docs() -> str:
    root = _root()
    if not root:
        return json.dumps({"error": "documentation is not installed",
                           "docs": []})
    rows = []
    for path in _files():
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        rows.append({
            "slug": _slug(path),
            "title": _title(text, _slug(path)),
            "description": _description(text),
            "bytes": len(text.encode("utf-8")),
        })
    return json.dumps({"count": len(rows), "docs": rows}, indent=2)


def search_docs(query: str, limit: int = 8) -> str:
    q = str(query or "").strip()
    if not q:
        return json.dumps({"error": "query is required", "results": []})
    tokens = [t for t in re.split(r"\s+", q.lower()) if t]
    try:
        limit = max(1, min(int(limit or 8), _MAX_SEARCH))
    except (TypeError, ValueError):
        limit = 8
    hits = []
    for path in _files():
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        lines = text.splitlines()
        title = _title(text, _slug(path))
        best = None
        for i, line in enumerate(lines):
            low = line.lower()
            score = sum(1 for t in tokens if t in low)
            if not score:
                continue
            if line.startswith("#"):
                score += 3
            if title.lower() in low:
                score += 2
            if best is None or score > best[0]:
                best = (score, i, line.strip())
        if best is None:
            continue
        score, i, line = best
        start = max(0, i - 2)
        end = min(len(lines), i + 3)
        snippet = "\n".join(lines[start:end]).strip()[:800]
        hits.append({
            "slug": _slug(path),
            "title": title,
            "line": i + 1,
            "score": score,
            "snippet": snippet,
        })
    hits.sort(key=lambda h: (-h["score"], h["slug"]))
    return json.dumps({"query": q, "count": len(hits[:limit]),
                       "results": hits[:limit]}, indent=2)


def read_doc(slug: str, section: str = "") -> str:
    root = _root()
    if not root:
        return "[error] documentation is not installed"
    raw = str(slug or "").strip()
    if "/" in raw or "\\" in raw:
        return "[error] invalid document slug"
    name = os.path.basename(raw)
    if name.lower().endswith(".md"):
        name = name[:-3]
    if not name:
        name = "README"
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        return "[error] invalid document slug"
    path = os.path.join(root, name + ".md")
    try:
        if os.path.commonpath([os.path.realpath(root),
                               os.path.realpath(path)]) != os.path.realpath(root):
            return "[error] invalid document path"
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return f"[error] document not found: {name}"
    want = str(section or "").strip()
    if want:
        lines = text.splitlines()
        start = None
        level = 0
        for i, line in enumerate(lines):
            m = re.match(r"^(#{1,6})\s+(.*)$", line)
            if not m:
                continue
            if m.group(2).strip().lower() == want.lower():
                start = i
                level = len(m.group(1))
                break
        if start is None:
            return f"[error] section not found in {name}: {section}"
        end = len(lines)
        for j in range(start + 1, len(lines)):
            m = re.match(r"^(#{1,6})\s+", lines[j])
            if m and len(m.group(1)) <= level:
                end = j
                break
        text = "\n".join(lines[start:end]).strip()
    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS] + "\n\n[truncated]"
    return f"# {name}.md\n\n{text}"


def handle(op: str, args: dict) -> str:
    args = args or {}
    if op in ("docs_list", "list"):
        return list_docs()
    if op in ("docs_search", "search"):
        return search_docs(str(args.get("q") or args.get("query") or ""),
                           int(args.get("limit") or 8))
    if op in ("docs_read", "read"):
        return read_doc(str(args.get("slug") or args.get("doc") or ""),
                        str(args.get("section") or ""))
    return "[error] unknown docs operation"
