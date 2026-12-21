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

import assistant_budget
from farm_addons import memory_brain, skills
import owner_locks
from public_errors import public_error

SUCCESS_MARKERS = ("action: landed", "action: review_pass", "status: done")

# Board cards created by the farm's own e2e / self-test / smoke suites are not
# real reusable procedures; learning from them only produces phantom
# candidates. Titles matching this prefix set are skipped (env-overridable).
_IGNORE_RE = re.compile(os.environ.get(
    "FARM_LEARNING_IGNORE",
    r"^(?:e2e[-_]|self-test|smoke-test|kanban|crud-smoke|verify-|part-\d+|"
    r"test-|matrix-)"), re.I)


def _ignored(title) -> bool:
    return bool(_IGNORE_RE.search(str(title or "").strip()))


def _path(owner):
    return os.path.join(memory_brain.state_dir(owner), "learning.json")


def _load(owner):
    try:
        with open(_path(owner), encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
    except (OSError, ValueError):
        return []
    # Collapse duplicate ids (older builds staged the same candidate more
    # than once under concurrency); keep the newest record per id.
    out = {}
    for x in data:
        if not isinstance(x, dict):
            continue
        cid = str(x.get("id") or "")
        if not cid:
            out[id(x)] = x
            continue
        prev = out.get(cid)
        if prev is None or (x.get("created") or 0) >= (prev.get("created") or 0):
            out[cid] = x
    return list(out.values())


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


@owner_locks.by_owner("learning")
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
        if not title or not slug or slug in installed or _ignored(title):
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
            "source_excerpt": text[:2000],
            "eval": "structural", "score": 0.0,
        })
        added += 1
        if added >= 20:
            break
    if added:
        _save(owner, items)
    return list_candidates(owner)


AUTO_SCAN_SECONDS = float(os.environ.get(
    "FARM_LEARNING_AUTO_SECONDS", "3600") or 3600)


def auto_scan(owner, *, min_interval=AUTO_SCAN_SECONDS, now=None):
    """Automatic, throttled proposal scan. Returns the candidate list."""
    owner = str(owner or "")
    if not owner:
        return []
    now = float(now or time.time())
    marker = os.path.join(memory_brain.state_dir(owner), "learning.auto")
    have_marker = False
    last = 0.0
    try:
        with open(marker, encoding="utf-8") as f:
            last = float((f.read() or "0").strip() or 0)
        have_marker = True
    except (OSError, ValueError):
        have_marker = False
    if have_marker and min_interval and now - last < float(min_interval):
        return list_candidates(owner)
    result = propose(owner)
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(str(now))
    except OSError:
        pass
    return result


def assistant_owners():
    """Owner ids that have an Assistant store (for the background sweep)."""
    try:
        import runtime_paths
        d = os.path.join(runtime_paths.data_dir(), "config", "assistant")
        return sorted(name[:-5] for name in os.listdir(d)
                      if name.endswith(".json") and name != ".secret.json")
    except OSError:
        return []


def sweep_all(*, min_interval=AUTO_SCAN_SECONDS):
    """Background sweep: auto-scan every Assistant owner (throttled)."""
    out = {}
    for owner in assistant_owners():
        try:
            out[owner] = auto_scan(owner, min_interval=min_interval)
        except Exception:  # noqa: BLE001
            continue
    return out


@owner_locks.by_owner("learning")
def dismiss(owner, candidate_id):
    """Dismiss a staged candidate without installing it."""
    items = _load(str(owner or ""))
    for item in items:
        if item.get("id") != candidate_id:
            continue
        if item.get("status") != "pending":
            return False
        item["status"] = "dismissed"
        item["dismissed"] = time.time()
        _save(str(owner or ""), items)
        return True
    return False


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


REVIEW_RUBRIC = (
    "You review a candidate reusable skill before it is installed.\n"
    "Rubric: 9-10 = clearly reusable and correct; 7-8 = useful with minor "
    "gaps; 5-6 = vague, duplicative, or low value; 0-4 = wrong, unsafe, or "
    "contains secrets.\n"
    "Reply exactly with two lines:\nSCORE: <0-10>\nREASON: <one sentence>")


def build_review_prompt(candidate):
    return (REVIEW_RUBRIC
            + "\n\nCandidate skill:\nname: " + str(candidate.get("name") or "")
            + "\ndescription: " + str(candidate.get("description") or "")
            + "\nbody:\n" + str(candidate.get("body") or "")[:4000]
            + "\n\nSource episode:\n"
            + str(candidate.get("source_excerpt") or candidate.get("body") or "")[:2000])


def _parse_score(text):
    match = re.search(r"SCORE\s*:\s*(\d{1,2})", text or "", re.I)
    if not match:
        match = re.search(r"\b(10|[0-9])\b", text or "")
    try:
        return max(0, min(10, int(match.group(1)))) if match else 0
    except (TypeError, ValueError):
        return 0


def model_review(owner, candidate, *, completion=None):
    """Model-scored rubric review (not an execution replay).

    Returns {ok, score, reason, skipped?}. It is budget-gated and no-ops when
    no model target is resolvable, so callers can fall back to the structural
    gate or refuse.
    """
    try:
        import assistant_chief
        target = assistant_chief._target(owner)
    except Exception:  # noqa: BLE001
        target = None
    if not target or not target.get("base"):
        return {"ok": False, "skipped": True, "reason": "no model available"}
    prompt = build_review_prompt(candidate)
    model = target.get("model") or ""
    try:
        if not assistant_budget.allows(owner, need=(len(prompt) + 3) // 4,
                                       model=model):
            return {"ok": False, "skipped": True, "reason": "budget exhausted"}
    except Exception:  # noqa: BLE001
        pass
    if completion is None:
        try:
            import assistant_chief
            completion = assistant_chief._review_completion
        except Exception:  # noqa: BLE001
            return {"ok": False, "skipped": True, "reason": "no completion"}
    try:
        text = completion(prompt, model, target["base"], target["headers"])
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": public_error(e, "model review failed")}
    score = _parse_score(text)
    reason = ""
    m = re.search(r"REASON\s*:\s*(.+)", text or "", re.I)
    if m:
        reason = m.group(1).strip()[:300]
    try:
        assistant_budget.record(owner, prompt=(len(prompt) + 3) // 4,
                                completion=(len(text) + 3) // 4,
                                model=model, kind="learning-review")
    except Exception:  # noqa: BLE001
        pass
    ok = score >= 7 and "unsafe" not in (reason or "").lower()
    return {"ok": ok, "score": score, "reason": reason or "model score",
            "model": model}


@owner_locks.by_owner("learning")
def promote(owner, candidate_id, *, model_eval=False, completion=None):
    owner = str(owner or "")
    items = _load(owner)
    for item in items:
        if item.get("id") != candidate_id:
            continue
        if item.get("status") != "pending":
            return {"ok": False, "reason": "already " + str(item.get("status"))}
        ok, reason = evaluate(item)
        if not ok:
            item["score"] = 0.0
            item["eval_reason"] = reason
            _save(owner, items)
            return {"ok": False, "reason": reason}
        item["eval"] = "structural"
        item["score"] = 1.0
        item["eval_reason"] = reason
        if model_eval:
            review = model_review(owner, item, completion=completion)
            if review.get("skipped"):
                item["eval_reason"] = (reason + "; model review skipped: "
                                       + str(review.get("reason") or ""))
            else:
                item["eval"] = "model"
                item["score"] = float(review.get("score") or 0) / 10.0
                item["eval_reason"] = str(review.get("reason") or "")
                if not review.get("ok"):
                    _save(owner, items)
                    return {"ok": False,
                            "reason": "model review rejected: "
                                      + item["eval_reason"]}
        try:
            skills.create_skill(item["name"], item["description"], item["body"])
        except Exception as e:  # noqa: BLE001
            _save(owner, items)
            return {"ok": False, "reason": public_error(e, "could not create the skill")}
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
