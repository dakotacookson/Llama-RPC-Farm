"""Durable async decision queue for the Chief of Staff.

The principal answers through the UI/API. An unanswered decision expires after
its TTL; if a default was supplied it is applied, otherwise it is recorded as
expired (hold). Both are written to the private memory as decisions.
"""
from __future__ import annotations

import json
import os
import time
import uuid

import assistant_notifications
from farm_addons import memory_brain
import owner_locks

MAX_OPEN = 50
DEFAULT_TTL = 86400.0


def _path(owner):
    return os.path.join(memory_brain.state_dir(owner), "decisions.json")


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


@owner_locks.by_owner("decisions")
def ask(owner, question, *, options=None, default=None, ttl=DEFAULT_TTL,
        source="chief"):
    owner = str(owner or "")
    text = str(question or "").strip()
    if not owner or not text:
        return None
    now = time.time()
    items = _load(owner)
    item = {"id": uuid.uuid4().hex, "question": text[:2000],
            "options": [str(x)[:200] for x in (options or [])][:10],
            "default": (None if default is None else str(default)[:200]),
            "expires": now + max(60.0, float(ttl or DEFAULT_TTL)),
            "status": "pending", "created": now, "answered": None,
            "answer": None, "source": str(source or "")[:80]}
    pending = [x for x in items if x.get("status") == "pending"]
    if len(pending) >= MAX_OPEN:
        pending.sort(key=lambda x: x.get("created") or 0)
        pending[0]["status"] = "expired"
        pending[0]["answered"] = now
    items.append(item)
    _save(owner, items)
    try:
        assistant_notifications.add(owner, {
            "name": "chief", "status": "decision", "outcome": "question",
            "summary": text, "job_id": item["id"]})
    except Exception:  # noqa: BLE001
        pass
    return item


def list_open(owner, include_closed=False):
    items = _load(owner)
    out = [x for x in items
           if include_closed or x.get("status") == "pending"]
    out.sort(key=lambda x: x.get("created") or 0)
    return out


@owner_locks.by_owner("decisions")
def answer(owner, decision_id, choice):
    owner = str(owner or "")
    items = _load(owner)
    for item in items:
        if item.get("id") != decision_id:
            continue
        if item.get("status") != "pending":
            return None
        item["status"] = "answered"
        item["answer"] = str(choice or "")[:2000]
        item["answered"] = time.time()
        _save(owner, items)
        try:
            memory_brain.remember(
                owner, scope="private:" + owner, kind="decision",
                text=("Decision: " + str(item.get("question") or "")
                      + " -> " + item["answer"]),
                origin="owner", session="interactive", importance=9,
                source="decision-queue")
        except Exception:  # noqa: BLE001
            pass
        return item
    return None


@owner_locks.by_owner("decisions")
def sweep(owner, now=None):
    """Expire overdue decisions; apply defaults. Returns changed items."""
    owner = str(owner or "")
    now = float(now or time.time())
    items = _load(owner)
    changed = []
    for item in items:
        if item.get("status") != "pending":
            continue
        if float(item.get("expires") or 0) > now:
            continue
        item["status"] = "expired"
        item["answered"] = now
        if item.get("default") is not None:
            item["answer"] = item["default"]
            note = ("Auto-default: " + str(item.get("question") or "")
                    + " -> " + str(item["answer"]))
            # The principal pre-authorised the default in the question, so the
            # resulting decision is durable rather than system noise.
            origin, session = "owner", "interactive"
        else:
            note = "Expired without decision: " + str(item.get("question") or "")
            origin, session = "system", "system"
        try:
            memory_brain.remember(
                owner, scope="private:" + owner, kind="decision", text=note,
                origin=origin, session=session, importance=7,
                source="decision-expiry")
        except Exception:  # noqa: BLE001
            pass
        changed.append(item)
    if changed:
        _save(owner, items)
    return changed
