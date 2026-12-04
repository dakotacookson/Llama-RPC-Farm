"""Per-owner Assistant notification inbox."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid

from farm_addons import config

_DB = "assistant_notifications.sqlite"


def _conn():
    p = os.path.join(config.config_dir(), _DB)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS notifications (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, ts REAL NOT NULL,
        name TEXT, status TEXT, outcome TEXT, summary TEXT,
        job_id TEXT, payload TEXT, read INTEGER DEFAULT 0
    )""")
    c.commit()
    return c


def add(owner: str, note: dict) -> dict:
    item = dict(note or {})
    item["id"] = item.get("id") or uuid.uuid4().hex
    item["owner"] = owner
    item["ts"] = float(item.get("ts") or time.time())
    item["read"] = 0
    c = _conn()
    try:
        c.execute("""INSERT OR REPLACE INTO notifications
            (id,owner,ts,name,status,outcome,summary,job_id,payload,read)
            VALUES (?,?,?,?,?,?,?,?,?,0)""", (
            item["id"], owner, item["ts"], str(item.get("name") or "")[:200],
            str(item.get("status") or "")[:40], str(item.get("outcome") or "")[:40],
            str(item.get("summary") or "")[:1000000], str(item.get("job_id") or "")[:80],
            json.dumps({k: v for k, v in item.items() if k != "summary"}, default=str)[:20000]))
        c.commit()
        return item
    finally:
        c.close()


def count(owner: str, cap: int = 100) -> int:
    c = _conn()
    try:
        n = c.execute("SELECT COUNT(*) FROM notifications WHERE owner=?",
                      (owner,)).fetchone()[0]
        return int(min(int(n or 0), max(1, int(cap))))
    finally:
        c.close()


def list_for(owner: str, limit: int = 100) -> list:
    c = _conn()
    try:
        rows = []
        for r in c.execute("""SELECT * FROM notifications WHERE owner=?
            ORDER BY ts DESC LIMIT ?""", (owner, max(1, min(300, limit)))):
            d = dict(r)
            try:
                d.update(json.loads(d.pop("payload") or "{}"))
            except Exception:
                d.pop("payload", None)
            rows.append(d)
        return rows
    finally:
        c.close()


def remove(owner: str, note_id: str) -> bool:
    c = _conn()
    try:
        c.execute("DELETE FROM notifications WHERE owner=? AND id=?",
                  (owner, note_id))
        c.commit()
        return c.total_changes > 0
    finally:
        c.close()


def clear(owner: str) -> None:
    c = _conn()
    try:
        c.execute("DELETE FROM notifications WHERE owner=?", (owner,))
        c.commit()
    finally:
        c.close()
