"""Procedural learning: propose skills from successful episodes, promote with
an explicit, structure-checked review.

This is intentionally conservative: candidates are derived from landed /
review-passed board episodes, deduplicated against the installed skills, and
promoted only through an explicit call. The check is structural (name,
description, body, no secrets, no duplicate) — not a behavioural model eval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid

from farm_addons import memory_brain, skills

SUCCESS_MARKERS = ("action: landed", "action: review_pass", "status: done")


def _path(owner):
    return os.path.join(memory_brain.state_dir(owner), "learning.json")


def _load(owner):
    try:
        with open(_path(owner), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(owner, items):
    path = _path(owner)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:60]


def _title_of(text):
    match = re.search(r"^card:\s*(.+)$", text or "", re.MULTILINE)
    return (match.group(1).strip() if match else "")[:100]


def propose(owner):
    """Scan successful episodes and stage new candidate skills."""
    owner = str(owner or "")
    items = _load(owner)
    existing = {str(x.get("id")) for x in items}
    installed = set()
    try:
        installed = {str(s.get("slug")) for s in skills.list_skills()}
    except Exception:  # noqa: BLE001
        pass
    added = 0
    for rec in memory_brain.iter_records(owner, kinds=["episode"]):
        text = str(rec.get("text") or "")
        if not any(marker in text for marker in SUCCESS_MARKERS):
            continue
        title = _title_of(text)
        slug = _slug(title)
        if not title or not slug or slug in installed:
            continue
        key = hashlib.sha1(slug.encode()).hexdigest()[:16]
        if key in existing:
            continue
        body = (
            f"# {title}\n\n"
            f"Use when this kind of task recurs on the farm.\n\n"
            "## What worked\n\n"
            f"{text[:2000]}\n\n"
            "## Steps\n\n"
            "1. Read the board contract and the card before editing.\n"
            "2. Reproduce the successful approach above; keep changes scoped.\n"
            "3. Run the relevant tests and report evidence on the card.\n")
        items.append({
            "id": key, "name": slug, "title": title,
            "description": f"Reusable approach for: {title}"[:240],
            "body": body, "status": "pending", "created": time.time(),
            "source_card": rec.get("card_id") or "",
            "eval": "structural", "score": 0.0,
        })
        added += 1
        if added >= 20:
            break
    if added:
        _save(owner, items)
    return list_candidates(owner)


def list_candidates(owner, include_closed=False):
    items = _load(owner)
    out = [x for x in items
           if include_closed or x.get("status") == "pending"]
    out.sort(key=lambda x: x.get("created") or 0)
    return out


def evaluate(candidate):
    """Structural gate. Returns (ok, reason)."""
    if not str(candidate.get("name") or "").strip():
        return False, "missing name"
    if not str(candidate.get("description") or "").strip():
        return False, "missing description"
    body = str(candidate.get("body") or "")
    if len(body.strip()) < 40:
        return False, "body too short"
    if memory_brain.redact(body) != body:
        return False, "contains a secret"
    try:
        installed = {str(s.get("slug")) for s in skills.list_skills()}
    except Exception:  # noqa: BLE001
        installed = set()
    if str(candidate.get("name")) in installed:
        return False, "skill already installed"
    return True, "structural checks passed"


def promote(owner, candidate_id):
    owner = str(owner or "")
    items = _load(owner)
    for item in items:
        if item.get("id") != candidate_id:
            continue
        if item.get("status") != "pending":
            return {"ok": False, "reason": "already " + str(item.get("status"))}
        ok, reason = evaluate(item)
        item["score"] = 1.0 if ok else 0.0
        item["eval_reason"] = reason
        if not ok:
            _save(owner, items)
            return {"ok": False, "reason": reason}
        try:
            skills.create_skill(item["name"], item["description"], item["body"])
        except Exception as e:  # noqa: BLE001
            _save(owner, items)
            return {"ok": False, "reason": str(e)[:300]}
        item["status"] = "promoted"
        item["promoted"] = time.time()
        _save(owner, items)
        try:
            memory_brain.remember(
                owner, scope="private:" + owner, kind="decision",
                text="Promoted skill: " + str(item.get("name")),
                origin="owner", session="interactive", importance=7,
                source="learning-promote")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "slug": item["name"]}
    return {"ok": False, "reason": "candidate not found"}
