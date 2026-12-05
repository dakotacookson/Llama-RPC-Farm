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


def _suggest_description(slug, fallback_name):
    rec = skills.get_skill(slug)
    body = ""
    if rec:
        try:
            _meta, body = skills._frontmatter(rec.get("content") or "")
        except Exception:  # noqa: BLE001
            body = str(rec.get("content") or "")
    for line in body.splitlines():
        text = re.sub(r"[*_`>\s]+", " ", line).strip()
        if not text or text.startswith(("#", "```", "-", "1.")):
            continue
        if len(text) >= 20:
            return text[:180]
    return f"Reusable {fallback_name} workflow for the farm."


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
                ia = next((x for x in items if x["slug"] == pair[0]), {})
                ib = next((x for x in items if x["slug"] == pair[1]), {})
                keep = (pair[0] if int(ia.get("files") or 0)
                        >= int(ib.get("files") or 0) else pair[1])
                archive = pair[1] if keep == pair[0] else pair[0]
                proposals.append({
                    "id": "dup:" + ":".join(pair),
                    "kind": "duplicate",
                    "severity": "warning",
                    "slugs": list(pair),
                    "title": "Possible duplicate skills",
                    "detail": f"{pair[0]} and {pair[1]} share {int(score*100)}% "
                              "of their significant terms. Review and merge or archive one.",
                    "actions": ["review", "archive_one"],
                    "suggested": {"keep": keep, "archive": archive},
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
                "suggested": {"description": _suggest_description(
                    a["slug"], a.get("name") or a["slug"])},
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
                    "suggested": {"touch": True},
                })
    return {"proposals": proposals, "count": len(proposals),
            "skills": len(items), "stale_days": int(stale_days or _STALE_DAYS)}
