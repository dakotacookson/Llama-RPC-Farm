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
from safe_paths import under

STATUSES = ("backlog", "ready", "in_progress", "review", "done", "blocked", "cancelled")
COLUMNS = ("backlog", "ready", "in_progress", "review", "done", "blocked")
STATUS_ORDER = {s: i for i, s in enumerate(STATUSES)}
COLUMN_LABELS = {
    "backlog": "Backlog", "ready": "Ready", "in_progress": "In progress",
    "review": "Review", "done": "Done", "blocked": "Blocked",
    "cancelled": "Cancelled",
}


def meta() -> dict:
    """Board column/status schema for clients (single source of truth)."""
    return {
        "columns": [{"id": c, "label": COLUMN_LABELS.get(c, c)}
                    for c in COLUMNS],
        "statuses": [{"id": s, "label": COLUMN_LABELS.get(s, s)}
                     for s in STATUSES],
    }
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
    "auto_dispatch": True,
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
    re.compile(r"\bgh([pousr])_[A-Za-z0-9]{8,}"),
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
    s = _SECRET_PATTERNS[5].sub(lambda m: "gh" + m.group(1) + "_***", s)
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
          agent_profile TEXT NOT NULL DEFAULT '',
          workspace_type TEXT NOT NULL DEFAULT 'scratch',
          workspace_path TEXT NOT NULL DEFAULT '',
          depends_on TEXT NOT NULL DEFAULT '[]',
          files TEXT NOT NULL DEFAULT '[]',
          attempts INTEGER NOT NULL DEFAULT 0,
          max_attempts INTEGER NOT NULL DEFAULT 3,
          lease_until REAL NOT NULL DEFAULT 0,
          heartbeat_at REAL NOT NULL DEFAULT 0,
          evidence TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '',
          review_state TEXT NOT NULL DEFAULT '',
          review_verdict TEXT NOT NULL DEFAULT '',
          review_text TEXT NOT NULL DEFAULT '',
          diff_text TEXT NOT NULL DEFAULT '',
          reviewer_agent TEXT NOT NULL DEFAULT '',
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

        CREATE TABLE IF NOT EXISTS card_comments (
          id TEXT PRIMARY KEY,
          owner TEXT NOT NULL,
          card_id TEXT NOT NULL,
          author_type TEXT NOT NULL DEFAULT 'user',
          author_id TEXT NOT NULL DEFAULT '',
          author_name TEXT NOT NULL DEFAULT '',
          body TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS card_comments_owner_card
          ON card_comments(owner, card_id, created_at);

        CREATE TABLE IF NOT EXISTS card_attachments (
          id TEXT PRIMARY KEY,
          owner TEXT NOT NULL,
          card_id TEXT NOT NULL,
          filename TEXT NOT NULL DEFAULT '',
          relpath TEXT NOT NULL DEFAULT '',
          size INTEGER NOT NULL DEFAULT 0,
          content_type TEXT NOT NULL DEFAULT '',
          created_by TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS card_attachments_owner_card
          ON card_attachments(owner, card_id, created_at);

        CREATE TABLE IF NOT EXISTS boards (
          id TEXT NOT NULL,
          owner TEXT NOT NULL,
          name TEXT NOT NULL DEFAULT 'Board',
          created REAL NOT NULL DEFAULT 0,
          updated REAL NOT NULL DEFAULT 0,
          PRIMARY KEY (owner, id)
        );
        """
    )
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(cards)").fetchall()}
        if "agent_profile" not in cols:
            c.execute("ALTER TABLE cards ADD COLUMN "
                      "agent_profile TEXT NOT NULL DEFAULT ''")
        if "workspace_type" not in cols:
            c.execute("ALTER TABLE cards ADD COLUMN "
                      "workspace_type TEXT NOT NULL DEFAULT 'scratch'")
        if "workspace_path" not in cols:
            c.execute("ALTER TABLE cards ADD COLUMN "
                      "workspace_path TEXT NOT NULL DEFAULT ''")
        for col in ("review_state", "review_verdict", "review_text",
                    "diff_text", "reviewer_agent"):
            if col not in cols:
                c.execute("ALTER TABLE cards ADD COLUMN "
                          f"{col} TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass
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


def _episode(owner, card, action, *, extra="") -> None:
    """Best-effort episodic memory for a board event. Never raises.

    Board episodes are evidence, not promoted facts: origin=agent and
    session=run keep them out of durable semantic memory.
    """
    if not card:
        return
    try:
        from farm_addons import memory_brain
    except Exception:  # noqa: BLE001
        return
    try:
        ev = card.get("evidence")
        if isinstance(ev, str):
            ev = _loads(ev, {}) if ev else {}
        summary = ""
        if isinstance(ev, dict):
            summary = str(ev.get("summary") or ev.get("review") or "")
        parts = [
            "card: " + str(card.get("title") or ""),
            "status: " + str(card.get("status") or ""),
            "action: " + str(action or ""),
        ]
        body = str(card.get("body") or "")
        if body:
            parts.append("task: " + body[:1500])
        if summary:
            parts.append("summary: " + summary[:2000])
        if card.get("review_text"):
            parts.append("review: " + str(card.get("review_text"))[:2000])
        if card.get("error"):
            parts.append("error: " + str(card.get("error"))[:1000])
        if extra:
            parts.append("note: " + str(extra)[:1000])
        text = memory_brain.redact("\n".join(parts))[:8000]
        memory_brain.remember(
            owner,
            scope="board:" + str(card.get("chat_id") or "default"),
            kind="episode",
            text=text,
            origin="agent",
            session="run",
            importance=5,
            source="board-" + str(action or "event"),
            card_id=str(card.get("id") or ""),
            run_id=str(card.get("run_id") or ""),
        )
    except Exception:  # noqa: BLE001 - memory must never block a board write
        return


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


# --------------------------------------------------------------------------- boards

def _ensure_default_board(c, owner: str) -> None:
    owner = str(owner or "")
    row = c.execute("SELECT COUNT(*) FROM boards WHERE owner=?",
                    (owner,)).fetchone()
    if row and int(row[0] or 0) > 0:
        return
    marker = c.execute(
        "SELECT value FROM meta WHERE owner=? AND chat_id='' AND key='no_board'",
        (owner,)).fetchone()
    if marker and str(marker[0]) == "1":
        return
    now = _now()
    c.execute(
        "INSERT OR REPLACE INTO boards (id,owner,name,created,updated) "
        "VALUES ('default',?,'Main',?,?)", (owner, now, now))
    c.execute(
        "INSERT OR IGNORE INTO meta (owner,chat_id,key,value,updated_at) "
        "VALUES (?,'default','settings',?,?)",
        (owner, _dumps(dict(DEFAULT_SETTINGS, auto_dispatch=True)), now))
    # Consolidate any pre-multi-board cards onto the default board once.
    c.execute("UPDATE cards SET chat_id='default' WHERE owner=?", (owner,))


def _current_board_conn(c, owner: str) -> str:
    owner = str(owner or "")
    _ensure_default_board(c, owner)
    row = c.execute(
        "SELECT value FROM meta WHERE owner=? AND chat_id='' AND key='current_board'",
        (owner,)).fetchone()
    bid = str(row[0]) if row and row[0] else "default"
    ok = c.execute("SELECT 1 FROM boards WHERE owner=? AND id=?",
                   (owner, bid)).fetchone()
    if ok:
        return bid
    nxt = c.execute("SELECT id FROM boards WHERE owner=? ORDER BY created, id "
                    "LIMIT 1", (owner,)).fetchone()
    return str(nxt[0]) if nxt else ""


def current_board(owner: str) -> str:
    with _LOCK:
        c = _conn()
        try:
            return _current_board_conn(c, str(owner or ""))
        finally:
            c.close()


def set_current_board(owner: str, board_id: str) -> dict:
    owner = str(owner or "")
    bid = str(board_id or "").strip()
    with _LOCK:
        c = _conn()
        try:
            _ensure_default_board(c, owner)
            if bid and not c.execute(
                    "SELECT 1 FROM boards WHERE owner=? AND id=?",
                    (owner, bid)).fetchone():
                raise BoardError("not_found", "board not found")
            _meta_set(c, owner, "", "current_board", bid)
            c.commit()
            return {"id": bid}
        finally:
            c.close()


def _board_row(r) -> dict:
    return {"id": r["id"], "name": r["name"],
            "created": r["created"], "updated": r["updated"],
            "cards": int(r["cards"] or 0) if "cards" in r.keys() else 0}


def _ensure_auto_dispatch_default(c, owner: str) -> None:
    """One-time migration: boards created before default-on become auto-on.

    Users can turn a board's Auto back off afterwards; the marker prevents this
    migration from flipping it on again.
    """
    owner = str(owner or "")
    marker = c.execute(
        "SELECT value FROM meta WHERE owner=? AND chat_id='' "
        "AND key='auto_dispatch_on_v1'", (owner,)).fetchone()
    if marker and str(marker[0]) == "1":
        return
    rows = c.execute(
        "SELECT chat_id,value FROM meta WHERE owner=? AND key='settings' "
        "AND chat_id IN (SELECT id FROM boards)", (owner,)).fetchall()
    for row in rows:
        settings = _loads(row["value"], {}) or {}
        if settings.get("auto_dispatch") is True:
            continue
        settings["auto_dispatch"] = True
        c.execute(
            "UPDATE meta SET value=?, updated_at=? WHERE owner=? AND "
            "chat_id=? AND key='settings'",
            (_dumps(settings), _now(), owner, str(row["chat_id"])))
    _meta_set(c, owner, "", "auto_dispatch_on_v1", "1")


def list_boards(owner: str) -> list:
    owner = str(owner or "")
    with _LOCK:
        c = _conn()
        try:
            _ensure_default_board(c, owner)
            _ensure_auto_dispatch_default(c, owner)
            current = _current_board_conn(c, owner)
            rows = c.execute(
                "SELECT b.id,b.name,b.created,b.updated,"
                "(SELECT COUNT(*) FROM cards x WHERE x.owner=b.owner "
                " AND x.chat_id=b.id) AS cards "
                "FROM boards b WHERE b.owner=? ORDER BY b.created, b.name",
                (owner,)).fetchall()
            out = []
            for r in rows:
                d = _board_row(r)
                d["current"] = d["id"] == current
                out.append(d)
            c.commit()
            return out
        finally:
            c.close()


def ensure_board(owner: str, board_id: str, name: str = "Chat board") -> dict:
    """Get or create the board owned by one chat id."""
    bid = str(board_id or "").strip()[:120]
    if not bid:
        return create_board(owner, name)
    with _LOCK:
        c = _conn()
        try:
            row = c.execute("SELECT * FROM boards WHERE owner=? AND id=?",
                            (str(owner or ""), bid)).fetchone()
            if row is not None:
                return {"id": str(row["id"]), "name": str(row["name"]),
                        "created": row["created"], "updated": row["updated"]}
            now = _now()
            c.execute(
                "INSERT INTO boards (id,owner,name,created,updated) "
                "VALUES (?,?,?,?,?)", (bid, str(owner or ""), name, now, now))
            _meta_set(c, str(owner or ""), bid, "settings",
                      _dumps(dict(DEFAULT_SETTINGS, auto_dispatch=True)))
            _activity(c, str(owner or ""), "board_created",
                      actor_type="system", actor_id="chat",
                      details={"board_id": bid, "name": name, "chat": True})
            c.commit()
            return {"id": bid, "name": name, "created": now,
                    "updated": now, "cards": 0}
        finally:
            c.close()


def create_board(owner: str, name: str, board_id: str = "") -> dict:
    owner = str(owner or "")
    name = str(name or "").strip()[:80] or "Board"
    bid = str(board_id or "").strip()[:120] or uuid.uuid4().hex[:10]
    now = _now()
    with _LOCK:
        c = _conn()
        try:
            _ensure_default_board(c, owner)
            c.execute("DELETE FROM meta WHERE owner=? AND chat_id='' "
                      "AND key='no_board'", (owner,))
            c.execute(
                "INSERT INTO boards (id,owner,name,created,updated) "
                "VALUES (?,?,?,?,?)", (bid, owner, name, now, now))
            _meta_set(c, owner, bid, "settings",
                      _dumps(dict(DEFAULT_SETTINGS, auto_dispatch=True)))
            _activity(c, owner, "board_created", actor_type="user",
                      details={"board_id": bid, "name": name})
            c.commit()
            return {"id": bid, "name": name, "created": now,
                    "updated": now, "cards": 0}
        finally:
            c.close()


def rename_board(owner: str, board_id: str, name: str) -> dict:
    owner = str(owner or "")
    bid = str(board_id or "")
    name = str(name or "").strip()[:80]
    if not name:
        raise BoardError("invalid", "name is required")
    with _LOCK:
        c = _conn()
        try:
            cur = c.execute(
                "UPDATE boards SET name=?, updated=? WHERE owner=? AND id=?",
                (name, _now(), owner, bid))
            if cur.rowcount == 0:
                raise BoardError("not_found", "board not found")
            _activity(c, owner, "board_renamed", actor_type="user",
                      details={"board_id": bid, "name": name})
            c.commit()
            return {"id": bid, "name": name}
        finally:
            c.close()


def delete_board(owner: str, board_id: str) -> bool:
    owner = str(owner or "")
    bid = str(board_id or "")
    if not bid:
        return False
    with _LOCK:
        c = _conn()
        try:
            _ensure_default_board(c, owner)
            if not c.execute("SELECT 1 FROM boards WHERE owner=? AND id=?",
                             (owner, bid)).fetchone():
                return False
            was_current = _current_board_conn(c, owner) == bid
            card_ids = [str(r[0]) for r in c.execute(
                "SELECT id FROM cards WHERE owner=? AND chat_id=?",
                (owner, bid)).fetchall()]
            if card_ids:
                marks = ",".join("?" for _ in card_ids)
                c.execute(f"DELETE FROM card_comments WHERE owner=? AND card_id IN ({marks})",
                          [owner] + card_ids)
                c.execute(f"DELETE FROM card_attachments WHERE owner=? AND card_id IN ({marks})",
                          [owner] + card_ids)
                for cid in card_ids:
                    try:
                        import shutil
                        shutil.rmtree(os.path.join(_attachments_root(), cid),
                                      ignore_errors=True)
                    except Exception:
                        pass
            c.execute(
                "DELETE FROM activity WHERE owner=? AND ("
                "card_id IN (SELECT id FROM cards WHERE owner=? AND chat_id=?) "
                "OR details LIKE ? OR details LIKE ?)",
                (owner, owner, bid, f'%"board_id": "{bid}"%',
                 f'%"chat_id": "{bid}"%'))
            c.execute("DELETE FROM cards WHERE owner=? AND chat_id=?",
                      (owner, bid))
            c.execute("DELETE FROM meta WHERE owner=? AND chat_id=?",
                      (owner, bid))
            c.execute("DELETE FROM boards WHERE owner=? AND id=?", (owner, bid))
            left = c.execute("SELECT COUNT(*) FROM boards WHERE owner=?",
                             (owner,)).fetchone()
            has_left = bool(left and int(left[0] or 0))
            if not has_left:
                _meta_set(c, owner, "", "current_board", "")
                _meta_set(c, owner, "", "no_board", "1")
            elif was_current:
                nxt = c.execute(
                    "SELECT id FROM boards WHERE owner=? ORDER BY created, id "
                    "LIMIT 1", (owner,)).fetchone()
                _meta_set(c, owner, "", "current_board",
                          str(nxt[0]) if nxt else "")
            c.commit()
            return True
        finally:
            c.close()


def set_board_chat(owner: str, board_id: str, chat_id: str) -> None:
    """Tag a board as belonging to a chat so deleting the chat removes it."""
    cid = str(chat_id or "").strip()[:120]
    bid = str(board_id or "").strip()
    if cid and bid:
        with _LOCK:
            c = _conn()
            try:
                _meta_set(c, str(owner or ""), bid, "chat_id", cid)
                c.commit()
            finally:
                c.close()


def purge_chat(owner: str, chat_id: str) -> list:
    """Delete the board(s) tied to a chat: the chat's own board id and any
    board tagged with it (set_board_chat). Returns the deleted board ids."""
    owner = str(owner or "")
    cid = str(chat_id or "").strip()
    if not cid:
        return []
    ids = {cid}
    with _LOCK:
        c = _conn()
        try:
            for r in c.execute(
                    "SELECT chat_id FROM meta WHERE owner=? AND key='chat_id' "
                    "AND value=?", (owner, cid)).fetchall():
                if r and r[0]:
                    ids.add(str(r[0]))
        finally:
            c.close()
    removed = []
    for bid in ids:
        try:
            if delete_board(owner, bid):
                removed.append(bid)
        except Exception:
            pass
    return removed


def close_board(owner: str, board_id: str) -> dict:
    """Fully delete a board (including default) and all of its data.

    After the last board is closed the owner enters an explicit no-board state
    until they create a new board.
    """
    ok = delete_board(owner, board_id)
    return {"id": str(board_id or ""), "deleted": bool(ok), "cleared": False}


# --------------------------------------------------------------------------- CRUD

def create_card(owner, chat_id, title, body="", *, priority=1, model="",
                agent_profile="", workspace_type="scratch", workspace_path="",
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
                "agent_profile,workspace_type,workspace_path,depends_on,files,"
                "attempts,max_attempts,lease_until,heartbeat_at,evidence,error,"
                "created_by_type,created_by,updated_by,seq,decomposition_depth,"
                "created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'',?,?,?,?,?,?,0,?,0,0,'','',?,?,?,?,?,?,?)",
                (cid, owner, chat_id, str(run_id or ""), str(parent_id or ""),
                 title, redact(body)[:20000], status, priority, order,
                 str(model or ""), str(agent_profile or ""),
                 str(workspace_type or "scratch"), str(workspace_path or ""),
                 _dumps(depends_on or []), _dumps(files or []),
                 int(_settings_for(c, owner, chat_id).get("max_attempts") or 3),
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


def _attachments_root() -> str:
    try:
        from farm_addons import config
        base = os.path.join(config.config_dir(), "board_attachments")
    except Exception:
        base = os.path.join(os.getcwd(), "config", "farm_addons", "board_attachments")
    os.makedirs(base, exist_ok=True)
    return base


def _safe_filename(name: str) -> str:
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")[:120]
    return name or "attachment"


def workspace_label(card: dict) -> str:
    wt = str(card.get("workspace_type") or "scratch")
    wp = str(card.get("workspace_path") or "")
    if wt == "scratch":
        return "scratch"
    return f"{wt}:{wp}" if wp else wt


def add_comment(owner, card_id, body, *, author_type="user", author_id="",
                author_name="") -> dict:
    owner, card_id = str(owner or ""), str(card_id or "")
    text = redact(body)[:8000]
    if not text.strip():
        raise BoardError("invalid", "comment body is required")
    cid = uuid.uuid4().hex
    now = _now()
    with _LOCK:
        c = _conn()
        try:
            if _get_row(c, owner, card_id) is None:
                raise BoardError("not_found", "card not found")
            c.execute(
                "INSERT INTO card_comments (id,owner,card_id,author_type,"
                "author_id,author_name,body,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, owner, card_id, str(author_type or "user"),
                 str(author_id or "")[:200], str(author_name or "")[:200],
                 text, now))
            _activity(c, owner, "comment_added", card_id=card_id,
                      actor_type=str(author_type or "user"),
                      actor_id=str(author_id or ""),
                      details={"comment_id": cid, "text": text[:500]})
            c.commit()
            return {"id": cid, "card_id": card_id, "author_type": author_type,
                    "author_id": author_id, "author_name": author_name,
                    "body": text, "created_at": now}
        finally:
            c.close()


def list_comments(owner, card_id) -> list:
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM card_comments WHERE owner=? AND card_id=? "
                "ORDER BY created_at", (str(owner), str(card_id))).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()


def delete_comment(owner, comment_id) -> bool:
    with _LOCK:
        c = _conn()
        try:
            row = c.execute(
                "SELECT card_id FROM card_comments WHERE owner=? AND id=?",
                (str(owner), str(comment_id))).fetchone()
            if row is None:
                return False
            c.execute("DELETE FROM card_comments WHERE owner=? AND id=?",
                      (str(owner), str(comment_id)))
            _activity(c, str(owner), "comment_deleted", card_id=str(row[0]),
                      actor_type="user", details={"comment_id": comment_id})
            c.commit()
            return True
        finally:
            c.close()


def add_attachment(owner, card_id, filename, data, content_type="",
                   created_by="") -> dict:
    owner, card_id = str(owner or ""), str(card_id or "")
    raw = bytes(data or b"")
    if not raw:
        raise BoardError("invalid", "attachment is empty")
    if len(raw) > 50 * 1024 * 1024:
        raise BoardError("invalid", "attachment exceeds 50 MiB")
    aid = uuid.uuid4().hex
    safe = _safe_filename(filename)
    try:
        folder = under(_attachments_root(), card_id)
        path = under(folder, aid + "_" + safe)
    except ValueError:
        raise BoardError("not_found", "card not found") from None
    if folder == os.path.realpath(_attachments_root()):
        raise BoardError("not_found", "card not found")
    os.makedirs(folder, exist_ok=True)
    rel = os.path.join(card_id, aid + "_" + safe)
    with open(path, "wb") as f:
        f.write(raw)
    now = _now()
    with _LOCK:
        c = _conn()
        try:
            if _get_row(c, owner, card_id) is None:
                try: os.remove(path)
                except OSError: pass
                raise BoardError("not_found", "card not found")
            c.execute(
                "INSERT INTO card_attachments (id,owner,card_id,filename,"
                "relpath,size,content_type,created_by,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, owner, card_id, safe, rel, len(raw),
                 str(content_type or "")[:200], str(created_by or "")[:200],
                 now))
            _activity(c, owner, "attachment_added", card_id=card_id,
                      actor_type="user", actor_id=str(created_by or ""),
                      details={"attachment_id": aid, "filename": safe,
                               "size": len(raw)})
            c.commit()
            return {"id": aid, "card_id": card_id, "filename": safe,
                    "size": len(raw), "content_type": content_type,
                    "created_by": created_by, "created_at": now}
        finally:
            c.close()


def list_attachments(owner, card_id) -> list:
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM card_attachments WHERE owner=? AND card_id=? "
                "ORDER BY created_at", (str(owner), str(card_id))).fetchall()
            out = []
            for r in rows:
                d = dict(r); d.pop("relpath", None); out.append(d)
            return out
        finally:
            c.close()


def attachment_path(owner, attachment_id):
    with _LOCK:
        c = _conn()
        try:
            row = c.execute(
                "SELECT * FROM card_attachments WHERE owner=? AND id=?",
                (str(owner), str(attachment_id))).fetchone()
            if row is None:
                return None, None
            path = os.path.join(_attachments_root(), row["relpath"])
            if not os.path.isfile(path):
                return None, None
            return dict(row), path
        finally:
            c.close()


def delete_attachment(owner, attachment_id) -> bool:
    rec, path = attachment_path(owner, attachment_id)
    if not rec:
        return False
    with _LOCK:
        c = _conn()
        try:
            c.execute("DELETE FROM card_attachments WHERE owner=? AND id=?",
                      (str(owner), str(attachment_id)))
            _activity(c, str(owner), "attachment_deleted",
                      card_id=rec.get("card_id") or "", actor_type="user",
                      details={"attachment_id": attachment_id,
                               "filename": rec.get("filename") or ""})
            c.commit()
        finally:
            c.close()
    try: os.remove(path)
    except OSError: pass
    return True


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
                priority=None, model=None, agent_profile=None,
                workspace_type=None, workspace_path=None, depends_on=None,
                parent_id=None, order_idx=None, updated_by="") -> dict:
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
    if agent_profile is not None:
        fields.append("agent_profile=?"); vals.append(str(agent_profile or "")[:100])
    if workspace_type is not None:
        wt = str(workspace_type or "scratch")
        if wt not in ("scratch", "dir", "worktree"):
            raise BoardError("invalid", "workspace_type must be scratch, dir or worktree")
        fields.append("workspace_type=?"); vals.append(wt)
    if workspace_path is not None:
        fields.append("workspace_path=?"); vals.append(str(workspace_path or "")[:1000])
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
            ids = [str(card_id)] + [str(k["id"]) for k in kids]
            marks = ",".join("?" for _ in ids)
            c.execute(f"DELETE FROM card_comments WHERE owner=? AND card_id IN ({marks})",
                      [owner] + ids)
            c.execute(f"DELETE FROM card_attachments WHERE owner=? AND card_id IN ({marks})",
                      [owner] + ids)
            for cid in ids:
                try:
                    import shutil
                    shutil.rmtree(os.path.join(_attachments_root(), cid),
                                  ignore_errors=True)
                except Exception:
                    pass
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
            result = _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()
    _episode(owner, result, "completed")
    return result


def request_review(owner, card_id, *, reviewer_agent="", files=None,
                   diff_text="", actor="") -> dict:
    """Move a completed card into review and bind the final review agent."""
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            file_list = ([str(x)[:300] for x in (files or [])][:200]
                         if files is not None else None)
            sets = ["status='review'", "review_state='pending'",
                    "review_verdict=''", "review_text=''",
                    "reviewer_agent=?", "assignee_agent_id=''",
                    "lease_until=0", "heartbeat_at=0", "updated_at=?"]
            vals = [str(reviewer_agent or ""), _now()]
            if diff_text:
                sets.insert(4, "diff_text=?")
                vals.insert(0, redact(diff_text)[:400000])
            if file_list is not None:
                sets.insert(4, "files=?")
                vals.insert(0, _dumps(file_list))
            vals.extend([str(card_id), str(owner)])
            c.execute("UPDATE cards SET " + ",".join(sets) +
                      " WHERE id=? AND owner=?", vals)
            _activity(c, owner, "review_requested", card_id=str(card_id),
                      actor_type="agent", actor_id=str(actor or ""),
                      agent_id=str(actor or ""),
                      details={"reviewer": str(reviewer_agent or ""),
                               "files": (file_list or [])[:50]})
            c.commit()
            return _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()


def apply_verdict(owner, card_id, verdict, *, text="", actor="",
                  evidence=None) -> dict:
    """Record the final review agent's verdict.

    PASS moves the card to ``done`` (and propagates dependencies). FAIL keeps
    the review findings, then goes through the normal retry path: the card is
    re-queued until ``max_attempts``, then blocked for user direction.
    """
    v = str(verdict or "").strip().lower()
    passed = v in ("pass", "passed", "approve", "approved", "ok", "yes", "true")
    status = "done" if passed else "review"
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            ev = _loads(row["evidence"], {}) if row["evidence"] else {}
            if not isinstance(ev, dict):
                ev = {}
            if isinstance(evidence, dict):
                ev.update(evidence)
            ev["review"] = redact(text)[:12000]
            c.execute(
                "UPDATE cards SET status=?, review_state=?, review_verdict=?, "
                "review_text=?, reviewer_agent='', evidence=?, updated_at=? "
                "WHERE id=? AND owner=?",
                (status, "passed" if passed else "failed",
                 "pass" if passed else "fail", redact(text)[:20000],
                 _dumps(ev), _now(), str(card_id), str(owner)))
            _activity(c, owner, "review_verdict", card_id=str(card_id),
                      actor_type="agent", actor_id=str(actor or ""),
                      agent_id=str(actor or ""),
                      details={"verdict": "pass" if passed else "fail",
                               "status": status,
                               "text": redact(text)[:2000]})
            if passed:
                _propagate(c, owner)
                _check_epic(c, owner, row["parent_id"])
            c.commit()
            result = _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()
    if not passed:
        # Reuse the normal retry/decompose path so a failed review is not a
        # dead-end. fail_card re-queues until max_attempts, then blocks.
        return fail_card(owner, card_id, str(actor or ""),
                         error=redact(text)[:2000], decompose=True)
    _episode(owner, result, "review_pass")
    return result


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
                    result = decompose_card(owner, card_id, mode="auto",
                                            actor_id=str(agent_id or ""))
                except BoardError:
                    result = _row_card(_get_row(c, owner, card_id))
            else:
                c.execute("UPDATE cards SET status='ready' WHERE id=? AND owner=?",
                          (str(card_id), str(owner)))
                c.commit()
                result = _row_card(_get_row(c, owner, card_id))
        finally:
            c.close()
    _episode(owner, result, "failed")
    return result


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
                "lease_until=0, heartbeat_at=0, error='', "
                "review_state='', review_verdict='', review_text='', "
                "reviewer_agent='', updated_at=? "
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
                    "agent_profile,workspace_type,workspace_path,depends_on,files,"
                    "attempts,max_attempts,lease_until,heartbeat_at,evidence,error,"
                    "created_by_type,created_by,updated_by,seq,decomposition_depth,"
                    "created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,'',?,?,?,?,?, '[]',0,?,0,0,'','',"
                    "'system',?, ?,?,?,?,?)",
                    (cid, owner, card["chat_id"], card.get("run_id") or "",
                     str(card_id), str(item.get("title") or f"Part {i+1}")[:300],
                     redact(item.get("body") or "")[:20000],
                     child_status,
                     int(card.get("priority") or 1), _next_order(c, owner, card["chat_id"]) + i,
                     m, str(card.get("agent_profile") or ""),
                     str(card.get("workspace_type") or "scratch"),
                     str(card.get("workspace_path") or ""), _dumps(deps),
                     int(settings.get("max_attempts") or 3),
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
            "(card_id IN (SELECT id FROM cards WHERE owner=? AND chat_id=?) "
            "OR details LIKE ? OR details LIKE ?) "
            "ORDER BY seq DESC LIMIT ?",
            (owner, float(since or 0), owner, chat_id,
             f'%"chat_id": "{chat_id}"%', f'%"board_id": "{chat_id}"%',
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


def set_contract(owner, board_id, text) -> dict:
    owner = str(owner or "")
    with _LOCK:
        c = _conn()
        try:
            bid = str(board_id or "") or _current_board_conn(c, owner)
            cur = c.execute(
                "SELECT value FROM meta WHERE owner=? AND chat_id=? AND key='contract_version'",
                (owner, bid)).fetchone()
            ver = int(_loads(cur[0], 0) if cur else 0) + 1
            _meta_set(c, owner, bid, "contract", redact(text)[:20000])
            _meta_set(c, owner, bid, "contract_version", ver)
            _activity(c, str(owner), "contract_updated", actor_type="user",
                      details={"version": ver, "board_id": bid})
            c.commit()
            return {"text": redact(text)[:20000], "version": ver}
        finally:
            c.close()


def get_contract(owner, board_id="") -> dict:
    owner = str(owner or "")
    with _LOCK:
        c = _conn()
        try:
            bid = str(board_id or "") or _current_board_conn(c, owner)
            return _contract_for(c, owner, bid)
        finally:
            c.close()


def set_setting(owner, board_id, key, value) -> None:
    owner = str(owner or "")
    with _LOCK:
        c = _conn()
        try:
            bid = str(board_id or "") or _current_board_conn(c, owner)
            s = _settings_for(c, owner, bid)
            s[str(key)] = value
            _meta_set(c, owner, bid, "settings", _dumps(s))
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


def get_settings(owner, board_id="") -> dict:
    owner = str(owner or "")
    with _LOCK:
        c = _conn()
        try:
            bid = str(board_id or "") or _current_board_conn(c, owner)
            return _settings_for(c, owner, bid)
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


def resume_in_progress() -> int:
    """Reset cards left in_progress by a previous app process.

    Card agents live inside the Farm process; after a restart no old agent can
    still hold a lease, so those cards are safe to make dispatchable again.
    Called once by the board scheduler on startup.
    """
    now = _now()
    resumed = 0
    with _LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM cards WHERE status='in_progress'").fetchall()
            for r in rows:
                card = _row_card(r)
                st = _gated_status(c, str(card["owner"]), card, "ready")
                c.execute(
                    "UPDATE cards SET status=?, assignee_agent_id='', "
                    "lease_until=0, heartbeat_at=0, updated_at=? "
                    "WHERE id=? AND owner=? AND status='in_progress'",
                    (st, now, card["id"], card["owner"]))
                _activity(c, str(card["owner"]), "resumed_after_restart",
                          card_id=card["id"], actor_type="system",
                          details={"status": st})
                resumed += 1
            c.commit()
            return resumed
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


def clear_owner_dispatcher(owner) -> None:
    _OWNER_DISPATCH.pop(str(owner or ""), None)


def has_owner_dispatcher(owner) -> bool:
    return get_owner_dispatcher(owner) is not None


def land_card(owner, card_id, actor="user") -> dict:
    with _LOCK:
        c = _conn()
        try:
            row = _get_row(c, owner, card_id)
            if row is None:
                raise BoardError("not_found", "card not found")
            if row["status"] == "done":
                return _row_card(row)
            status = str(row["status"] or "")
            if status == "in_progress":
                # Landing an in-progress card is allowed once no agent still
                # holds its lease. If someone is actively working, refuse.
                if float(row["lease_until"] or 0) > time.time():
                    raise BoardError(
                        "invalid", "card is still leased to an active agent; "
                        "wait for it to finish, cancel it, or release the card")
                settings = _settings_for(c, str(owner),
                                          str(row["chat_id"] or ""))
                if settings.get("review_required"):
                    raise BoardError(
                        "invalid", "review is required; request a review "
                        "before landing this card")
            elif status != "review":
                raise BoardError(
                    "invalid",
                    f"card is {status}; use board_update to set status=done "
                    "after verification")
            c.execute(
                "UPDATE cards SET status='done', error='', updated_at=? "
                "WHERE id=? AND owner=?",
                (_now(), str(card_id), str(owner)))
            _activity(c, str(owner), "card_landed", card_id=str(card_id),
                      actor_type="user", actor_id=str(actor or ""),
                      details={"review": status == "review"})
            _propagate(c, str(owner))
            _check_epic(c, str(owner), row["parent_id"])
            c.commit()
            result = _row_card(_get_row(c, str(owner), str(card_id)))
        finally:
            c.close()
    _episode(str(owner), result, "landed")
    return result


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
