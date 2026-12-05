"""Durable Kanban board/store for the Harness sub-agent system.

See docs/kanban-board.md for the contract. Owner-scoped SQLite store with
cards, claims/leases/heartbeats, dependencies, epic decomposition, an
append-only activity log, and a contract/meta table.

This module is pure service code: it must not import FastAPI routes. The
dispatcher (spawn a sub-agent for a card) and capacity function are injected by
routes/assistant.py via set_dispatcher()/set_capacity_fn().
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid

STATUSES = ("backlog", "ready", "in_progress", "review", "done", "blocked", "cancelled")
COLUMNS = ("backlog", "ready", "in_progress", "review", "done", "blocked")
STATUS_ORDER = {s: i for i, s in enumerate(STATUSES)}
PRIORITY_MAX = 3

DEFAULT_SETTINGS = {
    "lease_ttl": 300.0,
    "heartbeat_window": 120.0,
    "max_attempts": 3,
    "max_depth": 3,
    "max_children": 12,
    "max_tool_rounds": 40,
    "max_identical_steps": 6,
    "size_threshold": 6000,
    "auto_ready": True,
    "review_required": False,
    "auto_dispatch": False,
    "worktree_isolation": False,
}

_LOCK = threading.RLock()
_DISPATCHER = None
_CAPACITY = None
_OWNER_DISPATCH = {}

_SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(hf_[A-Za-z0-9]{8,})"),
    re.compile(r"(github_pat_[A-Za-z0-9_]{8,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._\-]{8,})", re.I),
    re.compile(r"((?:password|token|secret|api[_-]?key)\s*[=:]\s*)([^\s,;\"']{4,})", re.I),
]


class BoardError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


def redact(text) -> str:
    s = str(text or "")
    s = _SECRET_PATTERNS[0].sub("sk-***", s)
    s = _SECRET_PATTERNS[1].sub("hf_***", s)
    s = _SECRET_PATTERNS[2].sub("github_pat_***", s)
    s = _SECRET_PATTERNS[3].sub("Bearer ***", s)
    s = _SECRET_PATTERNS[4].sub(lambda m: m.group(1) + "***", s)
    return s


def _db_path() -> str:
    try:
        from farm_addons import config
        base = config.config_dir()
    except Exception:
        base = os.path.join(os.getcwd(), "config", "farm_addons")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "assistant_board.sqlite")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_db_path(), timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=5000")
        c.execute("PRAGMA foreign_keys=ON")
    except Exception:
        pass
    _ensure_schema(c)
    return c


def _ensure_schema(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS cards (
          id TEXT PRIMARY KEY,
          owner TEXT NOT NULL,
          chat_id TEXT NOT NULL DEFAULT '',
          run_id TEXT NOT NULL DEFAULT '',
          parent_id TEXT NOT NULL DEFAULT '',
          title TEXT NOT NULL DEFAULT '',
          body TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'backlog',
          priority INTEGER NOT NULL DEFAULT 1,
          order_idx REAL NOT NULL DEFAULT 0,
          assignee_agent_id TEXT NOT NULL DEFAULT '',
          assignee_model TEXT NOT NULL DEFAULT '',
          depends_on TEXT NOT NULL DEFAULT '[]',
          files TEXT NOT NULL DEFAULT '[]',
          attempts INTEGER NOT NULL DEFAULT 0,
          max_attempts INTEGER NOT NULL DEFAULT 3,
          lease_until REAL NOT NULL DEFAULT 0,
          heartbeat_at REAL NOT NULL DEFAULT 0,
          evidence TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '',
          created_by_type TEXT NOT NULL DEFAULT 'user',
          created_by TEXT NOT NULL DEFAULT '',
          updated_by TEXT NOT NULL DEFAULT '',
          seq INTEGER NOT NULL DEFAULT 0,
          decomposition_depth INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL DEFAULT 0,
          updated_at REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS cards_owner_chat_status
          ON cards(owner, chat_id, status);
        CREATE INDEX IF NOT EXISTS cards_owner_lease ON cards(owner, lease_until);
        CREATE INDEX IF NOT EXISTS cards_owner_parent ON cards(owner, parent_id);

        CREATE TABLE IF NOT EXISTS activity (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          owner TEXT NOT NULL,
          ts REAL NOT NULL,
          actor_type TEXT NOT NULL DEFAULT 'system',
          actor_id TEXT NOT NULL DEFAULT '',
          agent_id TEXT NOT NULL DEFAULT '',
          run_id TEXT NOT NULL DEFAULT '',
          card_id TEXT NOT NULL DEFAULT '',
          action TEXT NOT NULL DEFAULT '',
          details TEXT NOT NULL DEFAULT '{}',
          seq INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS activity_owner_ts ON activity(owner, ts);
        CREATE INDEX IF NOT EXISTS activity_owner_card ON activity(owner, card_id);

        CREATE TABLE IF NOT EXISTS meta (
          owner TEXT NOT NULL,
          chat_id TEXT NOT NULL DEFAULT '',
          key TEXT NOT NULL,
          value TEXT NOT NULL DEFAULT '',
          updated_at REAL NOT NULL DEFAULT 0,
          PRIMARY KEY (owner, chat_id, key)
        );
        """
    )
    c.commit()


def init_db() -> None:
    with _LOCK:
        c = _conn()
        c.close()


def _now() -> float:
    return time.time()


def _loads(v, fallback):
    try:
        x = json.loads(v) if isinstance(v, str) else v
        return x if isinstance(x, type(fallback)) else fallback
    except Exception:
        return fallback


def _dumps(v) -> str:
    try:
        return json.dumps(v, ensure_ascii=False, default=str)
    except Exception:
        return "[]"


def _row_card(row) -> dict:
    if row is None:
        return {}
    d = dict(row)
    d["depends_on"] = _loads(d.get("depends_on"), [])
    d["files"] = _loads(d.get("files"), [])
    d["evidence"] = _loads(d.get("evidence"), {}) if d.get("evidence") else {}
    return d


def _next_seq(c, owner: str) -> int:
    row = c.execute("SELECT COALESCE(MAX(seq),0) FROM cards WHERE owner=?",
                    (owner,)).fetchone()
    return int(row[0] or 0) + 1


def _next_order(c, owner: str, chat_id: str) -> float:
    row = c.execute(
        "SELECT COALESCE(MAX(order_idx),0) FROM cards WHERE owner=? AND chat_id=?",
        (owner, chat_id)).fetchone()
    return float(row[0] or 0) + 1.0


def _activity(c, owner, action, *, card_id="", details=None,
              actor_type="user", actor_id="", agent_id="", run_id="") -> int:
    seq = int(c.execute("SELECT COALESCE(MAX(seq),0) FROM activity WHERE owner=?",
                        (owner,)).fetchone()[0] or 0) + 1
    c.execute(
        "INSERT INTO activity (owner,ts,actor_type,actor_id,agent_id,run_id,"
        "card_id,action,details,seq) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (owner, _now(), actor_type, str(actor_id or ""), str(agent_id or ""),
         str(run_id or ""), str(card_id or ""), str(action),
         _dumps(details or {}), seq))
    return seq


def _get_row(c, owner, card_id):
    return c.execute("SELECT * FROM cards WHERE id=? AND owner=?",
                     (str(card_id), owner)).fetchone()


def _settings_for(c, owner, chat_id) -> dict:
    row = c.execute("SELECT value FROM meta WHERE owner=? AND chat_id=? AND key='settings'",
                    (owner, chat_id)).fetchone()
    s = dict(DEFAULT_SETTINGS)
    if row and row[0]:
        s.update(_loads(row[0], {}) or {})
    return s


def _contract_for(c, owner, chat_id) -> dict:
    row = c.execute("SELECT value FROM meta WHERE owner=? AND chat_id=? AND key='contract'",
                    (owner, chat_id)).fetchone()
    ver = c.execute("SELECT value FROM meta WHERE owner=? AND chat_id=? AND key='contract_version'",
                    (owner, chat_id)).fetchone()
    return {"text": str(row[0] if row else ""),
            "version": int(_loads(ver[0], 0) if ver else 0)}


def _meta_set(c, owner, chat_id, key, value):
    c.execute(
        "INSERT INTO meta (owner,chat_id,key,value,updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(owner,chat_id,key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (owner, chat_id, key, str(value), _now()))


# --------------------------------------------------------------------------- CRUD

def create_card(owner, chat_id, title, body="", *, priority=1, model="",
                depends_on=None, parent_id="", files=None, status="backlog",
                created_by_type="user", created_by="", run_id="") -> dict:
    owner = str(owner or "")
    chat_id = str(chat_id or "")
    title = str(title or "").strip()[:300]
    if not title:
        raise BoardError("invalid", "title is required")
    status = str(status or "backlog")
    if status not in STATUSES:
        status = "backlog"
    try:
        priority = max(0, min(PRIORITY_MAX, int(priority)))
    except Exception:
        priority = 1
    cid = uuid.uuid4().hex
    now = _now()
    with _LOCK:
        c = _conn()
        try:
            seq = _next_seq(c, owner)
            order = _next_order(c, owner, chat_id)
            # A card with unmet dependencies must never start out dispatchable.
            status = _gated_status(
                c, owner, {"depends_on": list(depends_on or [])}, status)
            c.execute(
                "INSERT INTO cards (id,owner,chat_id,run_id,parent_id,title,body,"
                "status,priority,order_idx,assignee_agent_id,assignee_model,"
                "depends_on,files,attempts,max_attempts,lease_until,heartbeat_at,"
                "evidence,error,created_by_type,created_by,updated_by,seq,"
                "decomposition_depth,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'',?,?,?,0,?,0,0,'','',?,?,?,?,?,?,?)",
                (cid, owner, chat_id, str(run_id or ""), str(parent_id or ""),
                 title, redact(body)[:20000], status, priority, order,
                 str(model or ""), _dumps(depends_on or []),
                 _dumps(files or []), int(_settings_for(c, owner, chat_id).get("max_attempts") or 3),
                 str(created_by_type or "user"), str(created_by or ""),
                 str(created_by or ""), seq, 0, now, now))
            _activity(c, owner, "card_created", card_id=cid,
                      actor_type=created_by_type, actor_id=created_by,
                      details={"title": title, "status": status,
                               "parent_id": str(parent_id or "")})
            c.commit()
            return _row_card(_get_row(c, owner, cid))
        finally:
            c.close()


def get_card(owner, card_id) -> dict:
    with _LOCK:
        c = _conn()
        try:
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def get_board(owner, chat_id="", include_activity=50) -> dict:
    owner = str(owner or "")
    chat_id = str(chat_id or "")
    with _LOCK:
        c = _conn()
        try:
            if chat_id:
                rows = c.execute(
                    "SELECT * FROM cards WHERE owner=? AND chat_id=?",
                    (owner, chat_id)).fetchall()
            else:
                rows = c.execute("SELECT * FROM cards WHERE owner=?",
                                 (owner,)).fetchall()
            cards = [_row_card(r) for r in rows]
            cards.sort(key=lambda x: (STATUS_ORDER.get(x.get("status"), 99),
                                      -(x.get("priority") or 0),
                                      x.get("order_idx") or 0,
                                      x.get("created_at") or 0))
            try:
                limit = max(1, min(int(include_activity), 500))
            except Exception:
                limit = 50
            acts = _activity_rows(c, owner, chat_id, 0, limit)
            return {"cards": cards, "activity": acts,
                    "settings": _settings_for(c, owner, chat_id),
                    "contract": _contract_for(c, owner, chat_id),
                    "columns": list(COLUMNS)}
        finally:
            c.close()


def update_card(owner, card_id, *, title=None, body=None, status=None,
                priority=None, model=None, depends_on=None, parent_id=None,
                order_idx=None, updated_by="") -> dict:
    fields, vals = [], []
    if title is not None:
        fields.append("title=?"); vals.append(str(title).strip()[:300])
    if body is not None:
        fields.append("body=?"); vals.append(redact(body)[:20000])
    if status is not None:
        st = str(status)
        if st not in STATUSES:
            raise BoardError("invalid", "unknown status")
        fields.append("status=?"); vals.append(st)
    if priority is not None:
        fields.append("priority=?")
        vals.append(max(0, min(PRIORITY_MAX, int(priority))))
    if model is not None:
        fields.append("assignee_model=?"); vals.append(str(model or "")[:200])
    if depends_on is not None:
        fields.append("depends_on=?"); vals.append(_dumps(depends_on or []))
    if parent_id is not None:
        fields.append("parent_id=?"); vals.append(str(parent_id or ""))
    if order_idx is not None:
        fields.append("order_idx=?"); vals.append(float(order_idx))
    if not fields:
        return get_card(owner, card_id)
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            if status is not None:
                # Re-gate: a manual status bump must not skip dependencies.
                merged = _row_card(row)
                merged["depends_on"] = (
                    list(depends_on or []) if depends_on is not None
                    else merged.get("depends_on") or [])
                gated = _gated_status(c, owner, merged, status)
                if gated != status:
                    vals[fields.index("status=?")] = gated
            fields.append("updated_at=?"); vals.append(_now())
            fields.append("updated_by=?"); vals.append(str(updated_by or ""))
            vals.extend([str(card_id), str(owner)])
            c.execute("UPDATE cards SET " + ",".join(fields) +
                      " WHERE id=? AND owner=?", vals)
            _activity(c, owner, "card_updated", card_id=str(card_id),
                      actor_type="user", actor_id=str(updated_by or ""),
                      details={k: v for k, v in (("status", status),
                                                 ("priority", priority),
                                                 ("model", model)) if v is not None})
            if status == "done":
                _propagate(c, owner)
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def delete_card(owner, card_id, *, updated_by="") -> bool:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                return False
            kids = c.execute("SELECT id FROM cards WHERE owner=? AND parent_id=?",
                             (owner, str(card_id))).fetchall()
            for k in kids:
                c.execute("DELETE FROM cards WHERE id=? AND owner=?",
                          (k["id"], owner))
            c.execute("DELETE FROM cards WHERE id=? AND owner=?",
                      (str(card_id), str(owner)))
            _activity(c, owner, "card_deleted", card_id=str(card_id),
                      actor_type="user", actor_id=str(updated_by or ""),
                      details={"children": len(kids)})
            c.commit()
            return True
        finally:
            c.close()


# --------------------------------------------------------------------------- claims

def claim_card(owner, card_id, agent_id="", ttl=None) -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            _require_deps(c, owner, _row_card(row))
            settings = _settings_for(c, owner, row["chat_id"])
            ttl = float(ttl or settings.get("lease_ttl") or 300)
            now = _now()
            cur = c.execute(
                "UPDATE cards SET status='in_progress', assignee_agent_id=?, "
                "lease_until=?, heartbeat_at=?, updated_at=? "
                "WHERE id=? AND owner=? AND status IN ('backlog','ready','blocked') "
                "AND (assignee_agent_id='' OR lease_until<?)",
                (str(agent_id or ""), now + ttl, now, now,
                 str(card_id), str(owner), now))
            if cur.rowcount == 0:
                c.rollback()
                raise BoardError("busy", "card is already claimed")
            _activity(c, owner, "card_claimed", card_id=str(card_id),
                      actor_type="agent", actor_id=str(agent_id or ""),
                      agent_id=str(agent_id or ""),
                      details={"lease_until": now + ttl})
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def heartbeat(owner, card_id, agent_id="") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            settings = _settings_for(c, owner, row["chat_id"])
            ttl = float(settings.get("lease_ttl") or 300)
            now = _now()
            cur = c.execute(
                "UPDATE cards SET heartbeat_at=?, lease_until=?, updated_at=? "
                "WHERE id=? AND owner=? AND (assignee_agent_id=? OR ?='')",
                (now, now + ttl, now, str(card_id), str(owner),
                 str(agent_id or ""), str(agent_id or "")))
            if cur.rowcount == 0:
                raise BoardError("not_owner", "not the card assignee")
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def release_card(owner, card_id, agent_id="", reason="") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            c.execute(
                "UPDATE cards SET status='ready', assignee_agent_id='', "
                "lease_until=0, heartbeat_at=0, updated_at=? "
                "WHERE id=? AND owner=?",
                (_now(), str(card_id), str(owner)))
            _activity(c, owner, "card_released", card_id=str(card_id),
                      actor_type="agent", actor_id=str(agent_id or ""),
                      details={"reason": redact(reason)[:300]})
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def complete_card(owner, card_id, agent_id="", summary="", evidence=None,
                  files=None, review_required=False) -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            settings = _settings_for(c, owner, row["chat_id"])
            review = bool(review_required or settings.get("review_required"))
            status = "review" if review else "done"
            ev = dict(evidence or {})
            ev.setdefault("summary", redact(summary)[:12000])
            if files:
                ev["files"] = [str(x)[:300] for x in files][:200]
            c.execute(
                "UPDATE cards SET status=?, evidence=?, assignee_agent_id='', "
                "lease_until=0, heartbeat_at=0, error='', updated_at=? "
                "WHERE id=? AND owner=?",
                (status, _dumps(ev), _now(), str(card_id), str(owner)))
            _activity(c, owner, "card_completed", card_id=str(card_id),
                      actor_type="agent", actor_id=str(agent_id or ""),
                      agent_id=str(agent_id or ""),
                      details={"status": status, "summary": ev.get("summary", "")[:2000]})
            if status == "done":
                _propagate(c, owner)
            _check_epic(c, owner, row["parent_id"])
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def fail_card(owner, card_id, agent_id="", error="", decompose=True) -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            settings = _settings_for(c, owner, row["chat_id"])
            attempts = int(row["attempts"] or 0) + 1
            max_attempts = int(row["max_attempts"] or settings.get("max_attempts") or 3)
            err = redact(error)[:2000]
            c.execute(
                "UPDATE cards SET attempts=?, error=?, assignee_agent_id='', "
                "lease_until=0, heartbeat_at=0, updated_at=? "
                "WHERE id=? AND owner=?",
                (attempts, err, _now(), str(card_id), str(owner)))
            _activity(c, owner, "card_failed", card_id=str(card_id),
                      actor_type="agent", actor_id=str(agent_id or ""),
                      agent_id=str(agent_id or ""),
                      details={"attempts": attempts, "error": err[:1000]})
            trigger = None
            if decompose and attempts >= max_attempts:
                trigger = "max_attempts"
            if decompose and not trigger and len(row["body"] or "") >= int(
                    settings.get("size_threshold") or 6000):
                trigger = "too_large"
            if trigger:
                c.execute("UPDATE cards SET status='blocked' WHERE id=? AND owner=?",
                          (str(card_id), str(owner)))
                c.commit()
                try:
                    return decompose_card(owner, card_id, mode="auto",
                                          actor_id=str(agent_id or ""))
                except BoardError:
                    return _row_card(_get_row(c, owner, card_id))
            c.execute("UPDATE cards SET status='ready' WHERE id=? AND owner=?",
                      (str(card_id), str(owner)))
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def retry_card(owner, card_id, updated_by="") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            st = _gated_status(c, owner, _row_card(row), "ready")
            c.execute(
                "UPDATE cards SET status=?, assignee_agent_id='', "
                "lease_until=0, heartbeat_at=0, error='', updated_at=? "
                "WHERE id=? AND owner=?",
                (st, _now(), str(card_id), str(owner)))
            _activity(c, owner, "card_retried", card_id=str(card_id),
                      actor_type="user", actor_id=str(updated_by or ""),
                      details={"status": st})
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


# --------------------------------------------------------------------------- deps / epics

def _deps_done(c, owner, card) -> bool:
    deps = card.get("depends_on") or []
    if not deps:
        return True
    for dep in deps:
        r = _get_row(c, owner, dep)
        if r is None or r["status"] != "done":
            return False
    return True


def _gated_status(c, owner, card, want) -> str:
    """Downgrade `want` to 'backlog' when the card's dependencies are unmet.

    Every entry point that can make a card dispatchable (create, update,
    retry, lease reclaim) funnels through here so a dependent card can never
    be picked up while a prerequisite is still open.
    """
    if str(want) in ("ready", "in_progress") and not _deps_done(c, owner, card):
        return "backlog"
    return want


def _require_deps(c, owner, card) -> None:
    """Raise if `card` is still gated by an unfinished dependency."""
    if not _deps_done(c, owner, card):
        raise BoardError("dependencies_unmet",
                         "card is waiting on unfinished dependencies")


def _propagate(c, owner) -> None:
    rows = c.execute(
        "SELECT * FROM cards WHERE owner=? AND status='backlog'", (owner,)).fetchall()
    for r in rows:
        card = _row_card(r)
        if card.get("depends_on") and _deps_done(c, owner, card):
            c.execute("UPDATE cards SET status='ready', updated_at=? WHERE id=? AND owner=?",
                      (_now(), card["id"], owner))
            _activity(c, owner, "card_ready", card_id=card["id"],
                      actor_type="system", details={"reason": "dependencies_done"})


def _check_epic(c, owner, parent_id) -> None:
    if not parent_id:
        return
    row = _get_row(c, owner, parent_id)
    if row is None:
        return
    kids = c.execute("SELECT status FROM cards WHERE owner=? AND parent_id=?",
                     (owner, str(parent_id))).fetchall()
    if not kids:
        return
    statuses = [k["status"] for k in kids]
    if all(s == "done" for s in statuses):
        c.execute("UPDATE cards SET status='done', updated_at=? WHERE id=? AND owner=?",
                  (_now(), str(parent_id), owner))
        _activity(c, owner, "epic_done", card_id=str(parent_id),
                  actor_type="system", details={"children": len(statuses)})
    elif any(s in ("blocked", "cancelled") for s in statuses):
        c.execute("UPDATE cards SET status='blocked', updated_at=? WHERE id=? AND owner=?",
                  (_now(), str(parent_id), owner))
        _activity(c, owner, "epic_blocked", card_id=str(parent_id),
                  actor_type="system", details={"statuses": statuses[:50]})


def children(owner, parent_id) -> list:
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM cards WHERE owner=? AND parent_id=? ORDER BY order_idx, created_at",
                (str(owner), str(parent_id))).fetchall()
            return [_row_card(r) for r in rows]
        finally:
            c.close()


def decompose_card(owner, card_id, subtasks=None, mode="parallel",
                   model="", delete_original=False, actor_id="") -> dict:
    try:
        import assistant_board_decompose as dec
    except Exception as e:  # pragma: no cover
        raise BoardError("decomposer_unavailable", str(e))
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            card = _row_card(row)
            settings = _settings_for(c, owner, card["chat_id"])
            cfg = dec.DecomposeConfig(
                max_attempts=int(settings.get("max_attempts") or 3),
                max_depth=int(settings.get("max_depth") or 3),
                max_children=int(settings.get("max_children") or 12),
                max_tool_rounds=int(settings.get("max_tool_rounds") or 40),
                max_identical_steps=int(settings.get("max_identical_steps") or 6),
                size_threshold=int(settings.get("size_threshold") or 6000))
            existing = c.execute(
                "SELECT COUNT(*) FROM cards WHERE owner=? AND parent_id=?",
                (owner, str(card_id))).fetchone()[0]
            if existing:
                raise BoardError("already_decomposed", "card already has children")
            depth = int(card.get("decomposition_depth") or 0)
            if depth >= cfg.max_depth:
                raise BoardError("decomposition_limit", "max decomposition depth reached")
            items = subtasks
            if not items:
                items = dec.fallback_subtasks(card)
            items = dec.validate_subtasks(items, cfg)
            if not items:
                raise BoardError("invalid", "no subtasks produced")
            if str(mode) == "sequential":
                items = dec.chain_sequential(items)
            now = _now()
            c.execute(
                "UPDATE cards SET status='in_progress', assignee_agent_id='', "
                "lease_until=0, heartbeat_at=0, error='', decomposition_depth=?, "
                "updated_at=? WHERE id=? AND owner=?",
                (depth + 1, now, str(card_id), str(owner)))
            created = []
            prev_id = ""
            for i, item in enumerate(items):
                cid = uuid.uuid4().hex
                deps = item.get("depends_on") or []
                if str(mode) == "sequential":
                    deps = [prev_id] if prev_id else []
                elif deps and all(isinstance(x, int) for x in deps):
                    pass
                m = str(item.get("model") or model or card.get("assignee_model") or "")
                # Chained children depend on siblings that are not done yet, so
                # they must be created gated (backlog) or they dispatch early.
                child_status = "ready" if not deps else "backlog"
                c.execute(
                    "INSERT INTO cards (id,owner,chat_id,run_id,parent_id,title,body,"
                    "status,priority,order_idx,assignee_agent_id,assignee_model,"
                    "depends_on,files,attempts,max_attempts,lease_until,heartbeat_at,"
                    "evidence,error,created_by_type,created_by,updated_by,seq,"
                    "decomposition_depth,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,'',?,?, '[]',0,?,0,0,'','',"
                    "'system',?, ?,?,?,?,?)",
                    (cid, owner, card["chat_id"], card.get("run_id") or "",
                     str(card_id), str(item.get("title") or f"Part {i+1}")[:300],
                     redact(item.get("body") or "")[:20000],
                     child_status,
                     int(card.get("priority") or 1), _next_order(c, owner, card["chat_id"]) + i,
                     m, _dumps(deps), int(settings.get("max_attempts") or 3),
                     str(actor_id or ""), str(actor_id or ""),
                     _next_seq(c, owner), depth + 1, now, now))
                created.append(cid)
                prev_id = cid
            _activity(c, owner, "decomposed", card_id=str(card_id),
                      actor_type="agent", actor_id=str(actor_id or ""),
                      details={"mode": mode, "children": len(created)})
            _activity(c, owner, "epic_created", card_id=str(card_id),
                      actor_type="system", details={"children": len(created)})
            if delete_original:
                c.execute("DELETE FROM cards WHERE id=? AND owner=?",
                          (str(card_id), str(owner)))
                _activity(c, owner, "original_deleted", card_id=str(card_id),
                          actor_type="user", actor_id=str(actor_id or ""))
            c.commit()
            if delete_original:
                return {"ok": True, "epic": card_id, "deleted": True,
                        "children": created}
            return {"ok": True, "epic": _row_card(_get_row(c, owner, card_id)),
                    "children": children(owner, card_id)}
        finally:
            c.close()


# --------------------------------------------------------------------------- dispatch

def set_dispatcher(fn) -> None:
    global _DISPATCHER
    _DISPATCHER = fn


def set_capacity_fn(fn) -> None:
    global _CAPACITY
    _CAPACITY = fn


def dispatch_card(owner, card_id, model="", agent_id="") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            card = _row_card(row)
            if card.get("status") in ("done", "cancelled"):
                raise BoardError("invalid", "card is closed")
            if card.get("depends_on") and not _deps_done(c, owner, card):
                raise BoardError("blocked", "dependencies are not done")
        finally:
            c.close()
    if _DISPATCHER is None:
        raise BoardError("no_dispatcher", "board dispatcher is not registered")
    m = str(model or card.get("assignee_model") or "")
    if _CAPACITY is not None:
        try:
            spare = int(_CAPACITY(owner, m))
        except Exception as e:
            raise BoardError("no_capacity", str(e))
        if spare <= 0:
            raise BoardError("no_capacity", "no spare sub-agent slots for this model")
    aid = str(_DISPATCHER(card, m, owner, card.get("chat_id") or "") or agent_id or "")
    if not aid:
        raise BoardError("dispatch_failed", "dispatcher returned no agent id")
    return claim_card(owner, card_id, agent_id=aid)


# --------------------------------------------------------------------------- activity / meta

def _activity_rows(c, owner, chat_id, since, limit):
    if chat_id:
        rows = c.execute(
            "SELECT * FROM activity WHERE owner=? AND ts>=? AND "
            "(card_id IN (SELECT id FROM cards WHERE owner=? AND chat_id=?) OR details LIKE ?) "
            "ORDER BY seq DESC LIMIT ?",
            (owner, float(since or 0), owner, chat_id, f'%"chat_id": "{chat_id}"%',
             int(limit))).fetchall()
    else:
        rows = c.execute(
            "SELECT * FROM activity WHERE owner=? AND seq>=? ORDER BY seq DESC LIMIT ?",
            (owner, int(since or 0), int(limit))).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["details"] = _loads(d.get("details"), {})
        out.append(d)
    out.reverse()
    return out


def list_activity(owner, chat_id="", since=0, limit=100) -> list:
    with _LOCK:
        c = _conn()
        try:
            return _activity_rows(c, str(owner or ""), str(chat_id or ""),
                                  since, max(1, min(int(limit or 100), 500)))
        finally:
            c.close()


def set_contract(owner, chat_id, text) -> dict:
    with _LOCK:
        c = _conn()
        try:
            cur = c.execute(
                "SELECT value FROM meta WHERE owner=? AND chat_id=? AND key='contract_version'",
                (str(owner), str(chat_id))).fetchone()
            ver = int(_loads(cur[0], 0) if cur else 0) + 1
            _meta_set(c, str(owner), str(chat_id), "contract", redact(text)[:20000])
            _meta_set(c, str(owner), str(chat_id), "contract_version", ver)
            _activity(c, str(owner), "contract_updated", actor_type="user",
                      details={"version": ver})
            c.commit()
            return {"text": redact(text)[:20000], "version": ver}
        finally:
            c.close()


def get_contract(owner, chat_id) -> dict:
    with _LOCK:
        c = _conn()
        try:
            return _contract_for(c, str(owner), str(chat_id))
        finally:
            c.close()


def set_setting(owner, chat_id, key, value) -> None:
    with _LOCK:
        c = _conn()
        try:
            s = _settings_for(c, str(owner), str(chat_id))
            s[str(key)] = value
            _meta_set(c, str(owner), str(chat_id), "settings", _dumps(s))
            c.commit()
        finally:
            c.close()


def reclaim_stale(owner) -> list:
    out = []
    now = _now()
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM cards WHERE owner=? AND status='in_progress' "
                "AND lease_until>0 AND lease_until<?",
                (str(owner), now)).fetchall()
            for r in rows:
                st = _gated_status(c, str(owner), _row_card(r), "ready")
                c.execute(
                    "UPDATE cards SET status=?, assignee_agent_id='', "
                    "lease_until=0, heartbeat_at=0, updated_at=? "
                    "WHERE id=? AND owner=?",
                    (st, now, r["id"], str(owner)))
                _activity(c, str(owner), "lease_expired", card_id=r["id"],
                          actor_type="system",
                          details={"agent_id": r["assignee_agent_id"],
                                   "status": st})
                out.append(_row_card(_get_row(c, str(owner), r["id"])))
            c.commit()
        finally:
            c.close()
    return out


def stats(owner, card_id) -> dict:
    card = get_card(owner, card_id)
    if not card:
        raise BoardError("not_found", "card not found")
    kids = children(owner, card_id)
    return {"attempts": card.get("attempts") or 0,
            "max_attempts": card.get("max_attempts") or 3,
            "status": card.get("status") or "",
            "error": card.get("error") or "",
            "body_len": len(card.get("body") or ""),
            "depth": card.get("decomposition_depth") or 0,
            "children": len(kids),
            "children_done": sum(1 for k in kids if k.get("status") == "done")}


def get_settings(owner, chat_id="") -> dict:
    with _LOCK:
        c = _conn()
        try:
            return _settings_for(c, str(owner or ""), str(chat_id or ""))
        finally:
            c.close()


def auto_targets() -> list:
    out = []
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT owner, chat_id, value FROM meta WHERE key='settings'").fetchall()
            for r in rows:
                s = dict(DEFAULT_SETTINGS)
                s.update(_loads(r["value"], {}) or {})
                if s.get("auto_dispatch"):
                    out.append({"owner": r["owner"], "chat_id": r["chat_id"]})
        finally:
            c.close()
    return out


def ready_cards(owner, chat_id="", limit=8) -> list:
    owner = str(owner or "")
    chat_id = str(chat_id or "")
    with _LOCK:
        c = _conn()
        try:
            if chat_id:
                rows = c.execute(
                    "SELECT * FROM cards WHERE owner=? AND chat_id=? AND status='ready'",
                    (owner, chat_id)).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM cards WHERE owner=? AND status='ready'",
                    (owner,)).fetchall()
            cards = [_row_card(r) for r in rows]
            cards = [x for x in cards if _deps_done(c, owner, x)]
            cards.sort(key=lambda x: (-(x.get("priority") or 0),
                                      x.get("order_idx") or 0,
                                      x.get("created_at") or 0))
            return cards[:max(1, min(int(limit or 8), 64))]
        finally:
            c.close()


def set_owner_dispatcher(owner, fn, ttl=3600.0) -> None:
    _OWNER_DISPATCH[str(owner or "")] = (fn, time.time() + float(ttl))


def get_owner_dispatcher(owner):
    ent = _OWNER_DISPATCH.get(str(owner or ""))
    if not ent:
        return None
    fn, exp = ent
    if exp < time.time():
        _OWNER_DISPATCH.pop(str(owner or ""), None)
        return None
    return fn


def land_card(owner, card_id, actor="user") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            if row["status"] != "review":
                raise BoardError("invalid", "card is not awaiting review")
            c.execute(
                "UPDATE cards SET status='done', error='', updated_at=? "
                "WHERE id=? AND owner=?",
                (_now(), str(card_id), str(owner)))
            _activity(c, str(owner), "card_landed", card_id=str(card_id),
                      actor_type="user", actor_id=str(actor or ""),
                      details={"review": True})
            _propagate(c, str(owner))
            _check_epic(c, str(owner), row["parent_id"])
            c.commit()
            return _row_card(_get_row(c, str(owner), str(card_id)))
        finally:
            c.close()


def add_note(owner, chat_id, agent, note_type="progress", text="",
             files=None) -> dict:
    """Append a free-form agent note to the board activity feed."""
    typ = str(note_type or "progress").strip().lower()[:24]
    txt = redact(text)[:4000]
    fl = [str(x)[:300] for x in (files or [])][:50]
    with _LOCK:
        c = _conn()
        try:
            seq = _activity(c, str(owner or ""), "note:" + typ,
                            actor_type="agent", actor_id=str(agent or ""),
                            details={"chat_id": str(chat_id or ""),
                                     "type": typ, "text": txt, "files": fl})
            c.commit()
            return {"seq": seq, "type": typ, "text": txt, "files": fl}
        finally:
            c.close()
