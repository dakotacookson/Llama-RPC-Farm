"""Pure decomposition / loop-protection helpers for the Kanban board.

No DB, no FastAPI. See docs/kanban-board.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class DecomposeConfig:
    max_attempts: int = 3
    max_depth: int = 3
    max_children: int = 12
    max_tool_rounds: int = 40
    max_identical_steps: int = 6
    size_threshold: int = 6000


def should_decompose(card: dict, stats: dict | None, cfg: DecomposeConfig) -> str | None:
    stats = stats or {}
    attempts = int(stats.get("attempts", card.get("attempts", 0)) or 0)
    depth = int(card.get("decomposition_depth", 0) or 0)
    if stats.get("loop_reason"):
        return str(stats["loop_reason"])
    if stats.get("requested"):
        return "agent_requested"
    if attempts >= int(cfg.max_attempts):
        return "max_attempts"
    rounds = int(stats.get("tool_rounds", 0) or 0)
    if rounds >= int(cfg.max_tool_rounds):
        return "tool_round_limit"
    same = int(stats.get("identical_steps", 0) or 0)
    if same > int(cfg.max_identical_steps):
        return "identical_steps"
    body_len = len(str(card.get("body") or ""))
    if body_len >= int(cfg.size_threshold) and depth < int(cfg.max_depth):
        return "too_large"
    return None


def detect_loop(steps: list, cfg: DecomposeConfig) -> str | None:
    """steps is a list of (tool_name, args_hash) pairs."""
    run = 0
    prev = None
    for step in steps or []:
        try:
            key = (str(step[0]), str(step[1]))
        except Exception:
            continue
        if key == prev:
            run += 1
        else:
            prev = key
            run = 1
        if run > int(cfg.max_identical_steps):
            return "loop_detected"
    return None


def _chunks_from_body(body: str) -> list[str]:
    text = str(body or "").strip()
    if not text:
        return []
    # Markdown headings split first.
    parts = [p.strip() for p in re.split(r"(?m)^(?:#{1,6}\s+)", text) if p.strip()]
    if len(parts) >= 2:
        return parts
    # Numbered / bulleted list items.
    lines = [ln.rstrip() for ln in text.splitlines()]
    bullets = [ln for ln in lines if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+\S", ln)]
    if len(bullets) >= 2:
        return [b.strip() for b in bullets]
    # Paragraphs.
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paras) >= 2:
        return paras
    # Fall back to equally sized line groups.
    if len(lines) >= 4:
        n = min(8, max(2, len(lines) // 4))
        size = max(1, (len(lines) + n - 1) // n)
        return ["\n".join(lines[i:i + size]).strip()
                for i in range(0, len(lines), size) if "\n".join(lines[i:i + size]).strip()]
    return [text]


def _title_from_chunk(chunk: str, idx: int) -> str:
    for ln in str(chunk or "").splitlines():
        ln = ln.strip()
        if ln:
            ln = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", ln)
            return f"Part {idx}: {ln[:120]}"
    return f"Part {idx}"


def fallback_subtasks(card: dict, n: int = 0) -> list[dict]:
    body = str((card or {}).get("body") or "")
    chunks = _chunks_from_body(body)
    if not chunks:
        title = str((card or {}).get("title") or "Task").strip()[:160]
        base = [
            ("Outline an approach", f"Break down and outline how to accomplish: {title}"),
            ("Implement the work", f"Carry out the implementation for: {title}"),
            ("Verify and report", f"Verify the work for '{title}' and report evidence."),
        ]
        count = 3
        if n and int(n) > 0:
            count = max(2, min(int(n), 6))
        items = []
        for i in range(count):
            t, b = base[i % len(base)]
            if i >= len(base):
                t = f"{t} ({i + 1})"
            items.append({"title": t[:160], "body": b, "model": "", "depends_on": []})
        return items
    if n and int(n) > 0:
        count = max(2, min(int(n), 8))
        if len(chunks) > count:
            size = (len(chunks) + count - 1) // count
            chunks = ["\n\n".join(chunks[i:i + size]) for i in range(0, len(chunks), size)]
    if len(chunks) == 1:
        chunks = [chunks[0], chunks[0]]
    out = []
    for i, chunk in enumerate(chunks[:8], start=1):
        out.append({"title": _title_from_chunk(chunk, i)[:160],
                    "body": chunk[:20000], "model": "", "depends_on": []})
    return out


def validate_subtasks(subtasks, cfg: DecomposeConfig) -> list[dict]:
    out, seen = [], set()
    for item in (subtasks or []):
        if isinstance(item, str):
            item = {"title": item, "body": item}
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:160]
        body = str(item.get("body") or "").strip()[:20000]
        if not title:
            title = _title_from_chunk(body or "Task", len(out) + 1)[:160]
        key = title.lower()
        if key in seen:
            continue
        seen.add(key)
        deps = item.get("depends_on") or []
        if not isinstance(deps, list):
            deps = []
        out.append({"title": title, "body": body,
                    "model": str(item.get("model") or "")[:200],
                    "depends_on": deps[:32]})
        if len(out) >= int(cfg.max_children):
            break
    return out


def chain_sequential(subtasks) -> list[dict]:
    """Return tasks where item i depends on item i-1 by integer index.

    The caller maps the indices to real card ids after insertion.
    """
    out = []
    for i, item in enumerate(subtasks or []):
        d = dict(item)
        d["depends_on"] = [i - 1] if i > 0 else []
        out.append(d)
    return out
