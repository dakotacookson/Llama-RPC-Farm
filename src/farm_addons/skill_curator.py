"""Read-only skill curation proposals.

The curator never mutates skills. It scans the installed Skills store and
returns actionable proposals (duplicates, stale skills, weak metadata) that a
user/admin can review and apply through the existing Skills endpoints.
"""
from __future__ import annotations

import re
import time

from . import skills

_STALE_DAYS = 90
_STOP = {"the", "and", "for", "with", "your", "this", "that", "from", "into",
         "skill", "agent", "using", "use", "how", "what", "when", "a", "an"}


def _tokens(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]{2,}", str(text or "").lower())
            if w not in _STOP}


def _similar(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


def scan(include_stale: bool = True, stale_days: int = _STALE_DAYS) -> dict:
    items = skills.list_skills()
    now = time.time()
    proposals = []
    seen = set()
    toks = {s["slug"]: _tokens(f"{s.get('name','')} {s.get('description','')}")
            for s in items}
    for i, a in enumerate(items):
        # Duplicate / near-duplicate skills.
        for b in items[i + 1:]:
            pair = tuple(sorted((a["slug"], b["slug"])))
            if pair in seen:
                continue
            score = _similar(toks.get(a["slug"], set()), toks.get(b["slug"], set()))
            if score >= 0.62:
                seen.add(pair)
                proposals.append({
                    "id": "dup:" + ":".join(pair),
                    "kind": "duplicate",
                    "severity": "warning",
                    "slugs": list(pair),
                    "title": "Possible duplicate skills",
                    "detail": f"{pair[0]} and {pair[1]} share {int(score*100)}% "
                              "of their significant terms. Review and merge or archive one.",
                    "actions": ["review", "archive_one"],
                })
        desc = str(a.get("description") or "").strip()
        if len(desc) < 24:
            proposals.append({
                "id": "meta:" + a["slug"],
                "kind": "metadata",
                "severity": "info",
                "slugs": [a["slug"]],
                "title": "Weak skill description",
                "detail": "Description is missing or too short for reliable selection.",
                "actions": ["edit"],
            })
        if include_stale:
            try:
                age_days = (now - float(a.get("updated") or now)) / 86400
            except Exception:
                age_days = 0
            if age_days >= max(1, int(stale_days or _STALE_DAYS)):
                proposals.append({
                    "id": "stale:" + a["slug"],
                    "kind": "stale",
                    "severity": "info",
                    "slugs": [a["slug"]],
                    "title": "Stale skill",
                    "detail": f"Not updated in {int(age_days)} days. Review, refresh, or archive.",
                    "actions": ["review", "archive"],
                })
    return {"proposals": proposals, "count": len(proposals),
            "skills": len(items), "stale_days": int(stale_days or _STALE_DAYS)}
