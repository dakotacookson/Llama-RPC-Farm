"""Federated memory policy: brain, Obsidian notes, and Qdrant code lanes."""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

LANES = ("brain", "notes", "code")
HIGH_CONFIDENCE = 0.75
LOW_CONFIDENCE = 0.55

_CODE_WORDS = {
    "code", "codebase", "repo", "repository", "git", "function", "class",
    "method", "symbol", "import", "module", "package", "api", "bug", "stack",
    "trace", "error", "test", "build", "typescript", "python", "javascript",
    "go", "rust", "java", "sql", "workspace", "file", "implementation",
}
_NOTES_WORDS = {
    "doc", "docs", "document", "documentation", "note", "notes", "research",
    "wiki", "article", "paper", "readme", "todo", "todos", "checklist",
    "admin", "administrative", "meeting", "minutes", "spec", "plan",
}
_BRAIN_WORDS = {
    "prefer", "preference", "favorite", "favourite", "like", "love", "hate",
    "remember", "memory", "personal", "about me", "my name", "my style",
    "decision", "decided", "usually", "always", "never", "i am", "i use",
}
_TOKEN_RE = re.compile(r"[^\W_]+(?:_[^\W_]+)*")
_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _tokens(text) -> set[str]:
    return set(_TOKEN_RE.findall(str(text or "").casefold()))


def _search_tokens(text) -> set[str]:
    """Search tokens shared with the brain: any script, minus stopwords."""
    from . import memory_brain
    return memory_brain._tokens(text)


def _safe(value, fallback="user") -> str:
    return (_SAFE_RE.sub("-", str(value or "")).strip("-_")[:100]
            or fallback)


def _obsidian_allow():
    """Allowed Obsidian vault names for THIS request's identity.

    Resolves the same session key the gate uses (Bearer/X-Api-Key, or the
    web-login cookie / x-farm-session). Fails CLOSED: no credential, an
    unknown key, or any error means no vault access. None = admin/all.
    """
    try:
        import access
        h = access.request_auth_headers() or {}
        scope = {"headers": [(str(k).encode(), str(v).encode())
                             for k, v in h.items()]}
        tok = access.request_token_from_scope(scope)
        if not tok:
            try:
                if access.is_admin(None):
                    return None
            except Exception:
                pass
            return set()
        rec = access.key_record(tok)
        if not rec:
            return set()
        if rec.get("admin") or rec.get("memory_all"):
            return None
        val = (rec.get("memory") or {}).get("obsidian", set())
        if isinstance(val, str):
            val = [val]
        return set(val or [])
    except Exception:
        return set()


def _vault() -> str:
    try:
        from . import obsidian
        value = str(obsidian.settings().get("vault_dir") or "").strip()
    except Exception:
        value = ""
    if not value or not os.path.isdir(value):
        return ""
    allow = _obsidian_allow()
    if allow is None:
        return value
    base = os.path.basename(value.rstrip("/\\"))
    if base in allow or "*" in allow:
        return value
    return ""


def notes_available() -> bool:
    return bool(_vault())


_QDRANT_CACHE = {"at": 0.0, "value": False}


def _qdrant_collections() -> list:
    try:
        from . import qdrant
        return qdrant.collections()
    except Exception:
        return []


def qdrant_available() -> bool:
    now = time.time()
    if now - float(_QDRANT_CACHE.get("at") or 0) < 30:
        return bool(_QDRANT_CACHE.get("value"))
    value = bool(_qdrant_collections())
    _QDRANT_CACHE.update({"at": now, "value": value})
    return value


def capabilities(*, owner: str = "", collection: str = "", model: str = "",
                 workspace: str = "", code_collection: str = "") -> dict:
    vault = _vault()
    try:
        from . import memory_code
        entry = memory_code.active(owner)
    except Exception:
        entry = {}
    code_collection = str(code_collection or entry.get("collection") or "")
    code_workspace = str(workspace or entry.get("workspace") or "")
    code_model = str(model or entry.get("model") or "")
    qdrant_up = bool(code_collection and code_workspace and code_model
                     and _qdrant_collections())
    return {
        "brain": {"available": True, "kind": "file"},
        "notes": {"available": bool(vault), "kind": "obsidian",
                  "vault": vault},
        "code": {"available": bool(qdrant_up), "kind": "qdrant",
                 "collection": code_collection, "workspace": code_workspace},
    }


def _keyword_score(query: str, words: set[str]) -> int:
    tokens = _tokens(query)
    text = str(query or "").lower()
    return sum(1 for word in words if word in tokens or word in text)


def deterministic(query: str, caps: dict, *, workspace: str = "") -> dict:
    available = [lane for lane in LANES
                 if (caps.get(lane) or {}).get("available")]
    if not available:
        return {"lanes": [], "confidence": 0.0, "source": "none"}
    if len(available) == 1:
        return {"lanes": available, "confidence": 1.0, "source": "only"}
    code_score = _keyword_score(query, _CODE_WORDS) if "code" in available else 0
    notes_score = _keyword_score(query, _NOTES_WORDS) if "notes" in available else 0
    brain_score = _keyword_score(query, _BRAIN_WORDS)
    if workspace and code_score:
        code_score += 1
    best = max(code_score, notes_score, brain_score)
    if best <= 0:
        return {"lanes": [lane for lane in ("brain", "notes") if lane in available],
                "confidence": 0.45, "source": "default"}
    winners = []
    if code_score == best and "code" in available:
        winners.append("code")
    if notes_score == best and "notes" in available:
        winners.append("notes")
    if brain_score == best:
        winners.append("brain")
    confidence = min(0.95, 0.65 + 0.10 * best)
    return {"lanes": winners or available, "confidence": confidence,
            "source": "rules"}


async def plan(query: str, caps: dict, *, workspace: str = "",
               decision=None) -> dict:
    """Pick lanes. A decision callback is used only for ambiguous queries."""
    rules = deterministic(query, caps, workspace=workspace)
    available = [lane for lane in LANES
                 if (caps.get(lane) or {}).get("available")]
    if (rules["confidence"] >= HIGH_CONFIDENCE or not decision
            or len(available) < 2):
        return rules
    try:
        answer = await decision(query, available)
    except Exception:
        return rules
    if not isinstance(answer, dict):
        return rules
    choice = str(answer.get("choice") or "")
    try:
        confidence = float(answer.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if choice in available and confidence >= LOW_CONFIDENCE:
        return {"lanes": [choice], "confidence": round(confidence, 4),
                "source": "decision-model"}
    if confidence < LOW_CONFIDENCE:
        return {"lanes": available, "confidence": round(confidence, 4),
                "source": "decision-fallback"}
    return rules


def _note_files(vault: str, limit: int = 2500, folder: str = ""):
    count = 0
    root = os.path.join(vault, folder) if folder else vault
    if not os.path.isdir(root):
        return
    for root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs
                   if d not in (".obsidian", ".git", ".trash", "node_modules")]
        if not folder:
            # Agent memory folders are isolated; only an agent-scoped recall
            # may read them.
            dirs[:] = [d for d in dirs if d.lower() != "agents"]
        for name in files:
            if not name.lower().endswith((".md", ".markdown", ".txt")):
                continue
            yield Path(root) / name
            count += 1
            if count >= limit:
                return


def search_notes(owner: str, query: str, *, k: int = 4,
                 vault: str | None = None, folder: str = "") -> list:
    root = vault or _vault()
    if not root or not str(query or "").strip():
        return []
    wanted = _search_tokens(query)
    if not wanted:
        return []
    scored = []
    for path in _note_files(root, folder=folder):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:200000]
        except OSError:
            continue
        hay = _search_tokens(text)
        title = path.stem
        title_tokens = _search_tokens(title.replace("-", " ").replace("_", " "))
        overlap = len(wanted & hay)
        if not overlap:
            continue
        score = overlap / float(len(wanted))
        score += 0.25 * len(wanted & title_tokens)
        if score <= 0:
            continue
        lower = text.casefold()
        pos = min((lower.find(word) for word in wanted
                   if lower.find(word) >= 0), default=0)
        start = max(0, pos - 180)
        snippet = text[start:start + 1200].strip()
        try:
            rel = str(path.relative_to(vault or root)).replace("\\", "/")
        except ValueError:
            rel = path.name
        scored.append((score, rel, title, snippet, path))
    scored.sort(key=lambda item: (-item[0], item[1]))
    hits = []
    for score, rel, title, snippet, path in scored[:max(1, int(k or 4))]:
        stat = None
        try:
            stat = path.stat()
        except OSError:
            pass
        hits.append({
            "id": "obsidian:" + rel,
            "doc_id": "obsidian:" + rel,
            "source": "obsidian:" + rel,
            "title": title,
            "text": snippet,
            "context": snippet,
            "score": round(score, 6),
            "origin": "owner",
            "kind": "note",
            "scope": "notes:" + str(owner or ""),
            "created": float(stat.st_mtime) if stat else time.time(),
        })
    return hits


def _save_note_to_brain(owner, title, body, now, kind="note"):
    """Obsidian is optional: keep the note in the main brain when it is absent."""
    from . import memory_brain
    tag = "" if kind == "note" else "[" + str(kind) + "] "
    rec = memory_brain.remember(
        owner, scope="org", kind="note",
        text=(tag + str(title) + "\n\n" + str(body))[:12000],
        origin="owner", session="interactive", source=str(kind or "note"),
        importance=6)
    return {"path": "brain:" + str((rec or {}).get("id") or ""),
            "stored": "brain", "created": now, "kind": kind}


def save_note(owner: str, title: str, body: str, *,
              vault: str | None = None, folder: str = "",
              kind: str = "note") -> dict:
    """Write a note/diary/research entry into the Obsidian vault.

    kind=note -> <vault>/notes/<date>-<slug>.md
    kind=diary -> <vault>/Diary Entries/diary-<date>.md (append same day)
    kind=research -> <vault>/Research/<date>-<slug>.md
    Falls back to the main brain when Obsidian is unavailable.
    """
    title = str(title or "").strip()
    body = str(body or "").strip()
    if not title or not body:
        raise ValueError("title and body are required")
    kind = str(kind or "note").strip().lower()
    if kind not in ("note", "diary", "research"):
        kind = "note"
    now = time.time()
    root = vault or _vault()
    if not root:
        return _save_note_to_brain(owner, title, body, now, kind)
    try:
        from . import obsidian
        st = obsidian.settings()
    except Exception:
        st = {}
    dirs = {"note": st.get("notes_dir") or "notes",
            "diary": st.get("diary_dir") or "Diary Entries",
            "research": st.get("research_dir") or "Research"}
    rel_dir = str(folder or "").strip() or dirs[kind]
    target_dir = os.path.join(root, rel_dir)
    try:
        os.makedirs(target_dir, exist_ok=True)
        dt = datetime.fromtimestamp(now, tz=timezone.utc)
        day = dt.strftime("%Y-%m-%d")
        slug = _safe(title.lower(), "note")[:80]
        if kind == "diary":
            path = os.path.join(target_dir, "diary-" + day + ".md")
        else:
            path = os.path.join(target_dir, day + "-" + slug + ".md")
        if os.path.exists(path):
            with open(path, "a", encoding="utf-8") as f:
                if kind == "diary":
                    f.write("\n\n## " + dt.strftime("%H:%M") + "\n\n" + body + "\n")
                else:
                    f.write("\n\n## Update\n\n" + body + "\n")
        else:
            with open(path, "w", encoding="utf-8") as f:
                if kind == "diary":
                    f.write(f"# Diary Entry - {dt:%B} {dt.day}, {dt.year}\n\n{body}\n")
                else:
                    f.write("---\n")
                    f.write("title: " + title + "\n")
                    f.write("owner: " + _safe(owner, "user") + "\n")
                    f.write("created: " + dt.isoformat() + "\n")
                    f.write("tags: [farm-" + kind + "]\n")
                    f.write("---\n\n# " + title + "\n\n" + body + "\n")
        return {"path": os.path.relpath(path, root).replace("\\", "/"),
                "absolute": path, "created": now, "stored": "obsidian",
                "kind": kind}
    except OSError:
        return _save_note_to_brain(owner, title, body, now, kind)


def merge_notes(brain_hits: list, note_hits: list, *, k: int,
                 rrf_k: int = 60) -> list:
    """RRF fusion for the cheap brain + notes lanes."""
    if not note_hits:
        return list(brain_hits)[:k]
    if not brain_hits:
        return list(note_hits)[:k]
    scores, items = {}, {}
    for rows in (brain_hits, note_hits):
        for rank, row in enumerate(rows):
            key = row.get("id") or row.get("doc_id") or row.get("source") or rank
            scores[key] = scores.get(key, 0.0) + 1.0 / (rrf_k + rank + 1)
            items.setdefault(key, row)
    return [items[key] for key in sorted(scores, key=lambda x: -scores[x])][:k]
