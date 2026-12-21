"""File-first agent memory with provenance.

Plain, human-inspectable files are the system of record; the SQLite FTS index
is derived and rebuildable. A structural promotion gate keeps untrusted and
scheduled (cron/heartbeat/run) content out of durable memory. Optional vector
and graph backends (Qdrant/Obsidian) are intentionally not imported here.

Layout per owner::

    <root>/<owner>/core/<label>.md                  curated core blocks
    <root>/<owner>/core/.history/<label>-<ts>.md    pre-image on every set
    <root>/<owner>/episodes/<YYYY-MM-DD>.jsonl      append-only episodes
    <root>/<owner>/index.sqlite3                    derived FTS index
"""
from __future__ import annotations

import json
import os
import shutil
import math
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from safe_paths import under

try:  # pragma: no cover - fallback only when run outside the package
    from . import config
except Exception:  # pragma: no cover
    config = None

ORIGINS = {"owner", "agent", "untrusted", "system"}
SESSIONS = {"interactive", "run", "cron", "heartbeat", "system",
            "consolidation"}
DURABLE_KINDS = {"fact", "preference", "decision"}
EPISODIC_KINDS = {"episode", "note"}
ALL_KINDS = DURABLE_KINDS | EPISODIC_KINDS
PROMOTABLE_ORIGINS = {"owner", "agent"}
PROMOTABLE_SESSIONS = {"interactive", "consolidation"}

CORE_DEFAULT_LIMITS = {
    "charter": 4000,
    "human": 3000,
    "open_loops": 4000,
    "watchlist": 2000,
}
CORE_FALLBACK_LIMIT = 4000
NEAR_DUP_JACCARD = 0.92
MAX_TEXT = 12000
MAX_QUERY_K = 50

_LOCK = threading.RLock()
_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
# Words in any script (\w is Unicode in Python 3). Runs of CJK/kana/hangul
# have no spaces, so they are split into overlapping character pairs.
_TOKEN_RE = re.compile(r"[^\W_]+(?:_[^\W_]+)*")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
                     r"\uac00-\ud7af\uf900-\ufaff]+")
# Common English function words: they match nearly every record and used to
# pull unrelated facts into recall ("is", "the", ...). Content words stay.
STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because
been before being below between both but by can could did do does doing
down during each few for from further had has have having he her here hers
herself him himself his how i if in into is it its itself just me more most
my myself no nor not now of off on once only or other our ours ourselves out
over own same she should so some such than that the their theirs them
themselves then there these they this those through to too under until up
very was we were what when where which while who whom why will with would
you your yours yourself yourselves
""".split())
_SECRET_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
                r"-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[private key redacted]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA***"),
    (re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*\S+"),
     "aws_secret_access_key=***"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "xox-***"),
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"), "AIza***"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
                r"\.[A-Za-z0-9_-]{10,}"), "jwt.***"),
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    (re.compile(r"hf_[A-Za-z0-9_-]{8,}"), "hf_***"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{8,}"), "github_pat_***"),
    (re.compile(r"\bgh([pousr])_[A-Za-z0-9]{8,}"), r"gh\1_***"),
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1***"),
    (re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token)"
                r"\s*[:=]\s*['\"]?[^\s'\"]{6,}"), r"\1=***"),
)



def _track_activity(ids, op):
    try:
        from . import activity
        ids = [str(i) for i in (ids or []) if i]
        if ids:
            activity.record("brain", ids, op)
            activity.bump_data()
    except Exception:
        pass

def _safe_name(value, fallback="user"):
    name = _NAME_RE.sub("-", str(value or "")).strip("-_")[:100]
    return name or fallback


def redact(text) -> str:
    """Strip common secret shapes before anything is persisted."""
    out = str(text or "")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _root() -> str:
    override = os.environ.get("FARM_MEMORY_DIR")
    if override:
        return override
    if config is not None:
        try:
            return os.path.join(config.config_dir(), "memory")
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.getcwd(), "config", "farm_addons", "memory")


def _dirs(owner) -> dict:
    base = os.path.join(_root(), _safe_name(owner))
    return {
        "base": base,
        "core": os.path.join(base, "core"),
        "history": os.path.join(base, "core", ".history"),
        "episodes": os.path.join(base, "episodes"),
        "db": os.path.join(base, "index.sqlite3"),
    }


def init(owner) -> dict:
    paths = _dirs(owner)
    with _LOCK:
        for key in ("base", "core", "history", "episodes"):
            os.makedirs(paths[key], exist_ok=True)
    return paths


def wipe(owner) -> dict:
    """Delete this owner's entire file brain: core, episodes, and index."""
    paths = init(owner)
    base = paths["base"]
    try:
        shutil.rmtree(base)
    except FileNotFoundError:
        pass
    init(owner)
    return {"ok": True, "dir": base}


def state_dir(owner) -> str:
    """Private per-owner scratch dir for the Chief's small bookkeeping."""
    d = os.path.join(_dirs(owner)["base"], "chief")
    os.makedirs(d, exist_ok=True)
    return d


def _ensure_schema(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS mem (
          id TEXT PRIMARY KEY,
          owner TEXT NOT NULL,
          scope TEXT NOT NULL,
          kind TEXT NOT NULL,
          text TEXT NOT NULL,
          origin TEXT NOT NULL,
          session TEXT NOT NULL,
          importance INTEGER NOT NULL DEFAULT 5,
          source TEXT NOT NULL DEFAULT '',
          card_id TEXT NOT NULL DEFAULT '',
          run_id TEXT NOT NULL DEFAULT '',
          chat_id TEXT NOT NULL DEFAULT '',
          created REAL NOT NULL,
          ttl REAL,
          supersedes TEXT,
          superseded_by TEXT,
          origin_rank INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS mem_owner_scope ON mem(owner, scope);
        CREATE INDEX IF NOT EXISTS mem_owner_kind ON mem(owner, kind);
        """
    )
    try:
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts "
                  "USING fts5(id UNINDEXED, owner UNINDEXED, text)")
    except sqlite3.Error:  # pragma: no cover - FTS5 is present on supported builds
        pass
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS entities (
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
          canonical TEXT NOT NULL, scope TEXT NOT NULL,
          created REAL, updated REAL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ent_owner_scope_canon
          ON entities(owner, scope, canonical);
        CREATE TABLE IF NOT EXISTS entity_aliases (
          owner TEXT NOT NULL, alias TEXT NOT NULL, entity_id TEXT NOT NULL,
          PRIMARY KEY (owner, alias)
        );
        CREATE TABLE IF NOT EXISTS fact_edges (
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, scope TEXT NOT NULL,
          fact_id TEXT NOT NULL, src TEXT NOT NULL, relation TEXT NOT NULL,
          dst TEXT NOT NULL, dst_literal TEXT DEFAULT '',
          statement TEXT DEFAULT '', valid_from REAL NOT NULL,
          valid_to REAL, recorded_at REAL, superseded_by TEXT,
          origin TEXT DEFAULT '', source TEXT DEFAULT '',
          confidence REAL DEFAULT 0.5
        );
        CREATE INDEX IF NOT EXISTS edge_owner_src ON fact_edges(owner, src);
        CREATE INDEX IF NOT EXISTS edge_owner_dst ON fact_edges(owner, dst);
        CREATE INDEX IF NOT EXISTS edge_owner_scope ON fact_edges(owner, scope);
        """
    )
    cols = {row[1] for row in c.execute("PRAGMA table_info(mem)").fetchall()}
    for name, decl in (("subject", "TEXT DEFAULT ''"),
                       ("predicate", "TEXT DEFAULT ''"),
                       ("object", "TEXT DEFAULT ''"),
                       ("valid_from", "REAL"), ("valid_to", "REAL")):
        if name not in cols:
            c.execute(f"ALTER TABLE mem ADD COLUMN {name} {decl}")
    # Derived embedding index (see vector_recall). Keyed by record id and
    # model; record text never changes under an id, so vectors stay valid
    # across reindexing and are simply ignored once a record is inactive.
    c.execute("CREATE TABLE IF NOT EXISTS mem_vec ("
              "id TEXT NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL, "
              "vec TEXT NOT NULL, PRIMARY KEY (id, model))")


def _conn(owner) -> sqlite3.Connection:
    path = _dirs(owner)["db"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=5000")
    except sqlite3.Error:  # pragma: no cover
        pass
    _ensure_schema(c)
    return c


def _scope_match(scope, patterns) -> bool:
    """True when a scope matches None/all or exact/prefix patterns."""
    if patterns is None:
        return True
    s = str(scope or "")
    for pat in patterns:
        pat = str(pat or "")
        if pat in ("*", "") or pat == s:
            return True
        if pat.endswith("*") and s.startswith(pat[:-1]):
            return True
    return False


def _scope_where(scopes):
    """SQL fragment + params for exact and prefix scope grants."""
    if scopes is None:
        return "", []
    parts, params = [], []
    for pat in scopes:
        pat = str(pat or "")
        if pat.endswith("*"):
            parts.append("scope LIKE ?")
            params.append(pat[:-1] + "%")
        else:
            parts.append("scope = ?")
            params.append(pat)
    return ("(" + " OR ".join(parts) + ")", params) if parts else ("0", [])


def _tokens(text) -> set:
    """Search tokens: Unicode words (2+ chars), CJK character pairs, minus
    stopwords. A text made only of stopwords keeps them, so a query like
    "who is it" still matches something."""
    out = set()
    low = str(text or "").casefold()
    for word in _TOKEN_RE.findall(low):
        if _CJK_RE.search(word):
            for part in re.split(r"([\u3040-\u30ff\u3400-\u4dbf"
                                 r"\u4e00-\u9fff\uac00-\ud7af"
                                 r"\uf900-\ufaff]+)", word):
                if not part:
                    continue
                if _CJK_RE.fullmatch(part):
                    if len(part) == 1:
                        out.add(part)
                    else:
                        out.update(part[i:i + 2]
                                   for i in range(len(part) - 1))
                elif len(part) >= 2:
                    out.add(part)
        elif len(word) >= 2:
            out.add(word)
    content = {t for t in out if t not in STOPWORDS}
    return content or out


def _has_cjk(text) -> bool:
    return bool(_CJK_RE.search(str(text or "")))


def _decay(kind, age_days) -> float:
    """Episodes and notes fade (30-day half-life). Facts, preferences and
    decisions hold until they are superseded or expire."""
    if kind in DURABLE_KINDS:
        return 1.0
    return 0.5 ** (max(0.0, float(age_days)) / 30.0)


def _norm(text) -> str:
    return " ".join(str(text or "").split()).lower()[:4000]


def _jaccard(a, b) -> float:
    sa, sb = _tokens(a), _tokens(b)
    if not sa and not sb:
        # Nothing tokenizable (symbols, emoji): equal only if the text is.
        return 1.0 if _norm(a) == _norm(b) and _norm(a) else 0.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def _eligible(origin, session, kind) -> bool:
    if kind in EPISODIC_KINDS:
        return True
    return (kind in DURABLE_KINDS
            and origin in PROMOTABLE_ORIGINS
            and session in PROMOTABLE_SESSIONS)


def _row(row) -> dict:
    return {k: row[k] for k in row.keys()}


def _append_jsonl(owner, rec: dict) -> str:
    path = _dirs(owner)["episodes"]
    os.makedirs(path, exist_ok=True)
    day = datetime.fromtimestamp(float(rec.get("created") or time.time()),
                                 tz=timezone.utc).strftime("%Y-%m-%d")
    out = os.path.join(path, day + ".jsonl")
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    if str(os.environ.get("FARM_MEMORY_OBSIDIAN", "")).strip().lower() in (
            "1", "true", "on", "yes"):
        try:  # optional human-editable graph mirror
            from . import memory_backends
            memory_backends.obsidian_write(owner, rec)
        except Exception:  # noqa: BLE001
            pass
    return out


def _index_row(c: sqlite3.Connection, rec: dict) -> None:
    c.execute(
        "INSERT OR REPLACE INTO mem (id, owner, scope, kind, text, origin, "
        "session, importance, source, card_id, run_id, chat_id, created, ttl, "
        "supersedes, superseded_by, origin_rank, subject, predicate, object, "
        "valid_from, valid_to) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rec["id"], rec["owner"], rec["scope"], rec["kind"], rec["text"],
         rec["origin"], rec["session"], int(rec["importance"]),
         rec.get("source") or "", rec.get("card_id") or "",
         rec.get("run_id") or "", rec.get("chat_id") or "",
         float(rec["created"]), rec.get("ttl"),
         rec.get("supersedes"), rec.get("superseded_by"),
         int(rec.get("origin_rank") or 0),
         str(rec.get("subject") or ""), str(rec.get("predicate") or ""),
         str(rec.get("object") or ""), rec.get("valid_from"),
         rec.get("valid_to")),
    )
    try:
        c.execute("DELETE FROM mem_fts WHERE id = ?", (rec["id"],))
        c.execute("INSERT INTO mem_fts (id, owner, text) VALUES (?, ?, ?)",
                  (rec["id"], rec["owner"], rec["text"]))
    except sqlite3.Error:  # pragma: no cover - FTS optional
        pass


def remember(owner, *, scope, kind, text, origin="agent",
             session="interactive", importance=5, source="", card_id="",
             run_id="", chat_id="", ttl=None, supersedes=None,
             created=None, unique=False, subject="", predicate="", object="",
             valid_from=None, valid_to=None) -> dict:
    """Append one memory. Returns a dict; never raises for a gated write.

    Durable kinds (fact/preference/decision) are indexed only for trusted
    interactive content. Everything else is still written as an episode so it
    remains auditable, but it is not recallable as durable memory.
    """
    owner = _safe_name(owner)
    if origin not in ORIGINS:
        raise ValueError(f"unknown origin: {origin}")
    if session not in SESSIONS:
        raise ValueError(f"unknown session: {session}")
    if kind not in ALL_KINDS:
        raise ValueError(f"unknown kind: {kind}")
    body = redact(str(text or "")).strip()[:MAX_TEXT]
    if not body:
        raise ValueError("text is required")
    scope = str(scope or "org").strip() or "org"
    try:
        now = float(created) if created else time.time()
    except (TypeError, ValueError):
        now = time.time()
    try:
        imp = max(1, min(10, int(importance)))
    except (TypeError, ValueError):
        imp = 5
    norm = _norm(body)
    seed = f"farm:{owner}|{scope}|{kind}|{norm}"
    if unique:  # eval/import: identical text in different sessions must not collapse
        seed += "|" + uuid.uuid4().hex
    mid = str(uuid.uuid5(uuid.NAMESPACE_URL, seed))
    _track_activity([mid], "WRITE")
    eligible = _eligible(origin, session, kind)
    rec = {
        "id": mid,
        "owner": owner,
        "scope": scope,
        "kind": kind,
        "text": body,
        "origin": origin,
        "session": session,
        "importance": imp,
        "source": str(source or "")[:400],
        "card_id": str(card_id or "")[:200],
        "run_id": str(run_id or "")[:200],
        "chat_id": str(chat_id or "")[:200],
        "created": now,
        "ttl": float(ttl) if ttl else None,
        "supersedes": str(supersedes or "") or None,
        "promotable": bool(eligible),
        "origin_rank": {"owner": 3, "agent": 2, "untrusted": 0,
                        "system": 1}.get(origin, 0),
        "subject": str(subject or "")[:300],
        "predicate": str(predicate or "")[:120],
        "object": str(object or "")[:300],
        "valid_from": float(valid_from) if valid_from is not None else now,
        "valid_to": float(valid_to) if valid_to is not None else None,
    }
    with _LOCK:
        init(owner)
        if not eligible:
            _append_jsonl(owner, rec)
            return {"stored": False, "id": mid, "duplicate": False,
                    "reason": ("ineligible_origin"
                               if origin not in PROMOTABLE_ORIGINS
                               else "ineligible_session")}
        c = _conn(owner)
        try:
            existing = c.execute("SELECT id, superseded_by FROM mem "
                                 "WHERE id = ?", (mid,)).fetchone()
            if existing is not None:
                return {"stored": True, "id": mid, "duplicate": True,
                        "supersedes": rec.get("supersedes")}
            if not rec["supersedes"] and not unique:
                best, best_score = None, 0.0
                rows = c.execute(
                    "SELECT id, text FROM mem WHERE owner=? AND scope=? "
                    "AND kind=? AND superseded_by IS NULL "
                    "AND (ttl IS NULL OR ttl > ?)",
                    (owner, scope, kind, now)).fetchall()
                for row in rows:
                    score = _jaccard(norm, _norm(row["text"]))
                    if score > best_score:
                        best, best_score = row["id"], score
                if best and best_score >= NEAR_DUP_JACCARD:
                    rec["supersedes"] = best
            if rec.get("supersedes"):
                c.execute("UPDATE mem SET superseded_by=? WHERE id=? "
                          "AND superseded_by IS NULL",
                          (mid, rec["supersedes"]))
            _index_row(c, rec)
            _graph_upsert(c, rec)
            c.commit()
            _append_jsonl(owner, rec)
        finally:
            c.close()
    return {"stored": True, "id": mid, "duplicate": False,
            "supersedes": rec.get("supersedes")}


def _active(c, owner, scopes, kinds, now, as_of=None):
    clauses = ["owner = ?", "superseded_by IS NULL",
               "(ttl IS NULL OR ttl > ?)"]
    params = [owner, now]
    if as_of is not None:
        clauses.append("(valid_from IS NULL OR valid_from <= ?)")
        params.append(float(as_of))
        clauses.append("(valid_to IS NULL OR valid_to > ?)")
        params.append(float(as_of))
    if scopes is not None:
        where, scope_params = _scope_where(scopes)
        clauses.append(where)
        params.extend(scope_params)
    if kinds:
        clauses.append("kind IN (%s)" % ",".join("?" for _ in kinds))
        params.extend(list(kinds))
    sql = "SELECT * FROM mem WHERE " + " AND ".join(clauses)
    return c.execute(sql, params).fetchall()


def _fts_ids(c, owner, query):
    words = sorted(_tokens(query))
    if not words or _has_cjk(query):
        # FTS5's unicode61 tokenizer keeps a CJK run as one token, so the
        # pair tokens would never match; let the caller scan instead.
        return None
    match = " OR ".join('"' + w.replace('"', '""') + '"' for w in words[:24])
    try:
        rows = c.execute(
            "SELECT id FROM mem_fts WHERE mem_fts MATCH ? AND owner = ?",
            (match, owner)).fetchall()
        return [r["id"] for r in rows]
    except sqlite3.Error:  # pragma: no cover - FTS optional
        return None


def recall(owner, *, scopes, query, k=4, kinds=None, now=None,
           as_of=None) -> list:
    """Scope-filtered recall. Zero model calls; deterministic ranking."""
    owner = _safe_name(owner)
    now = float(now or time.time())
    k = max(1, min(int(k or 4), MAX_QUERY_K))
    if not os.path.isdir(_dirs(owner)["base"]):
        return []
    all_scopes = scopes is None or "*" in set(scopes or ())
    scope_list = None if all_scopes else sorted(set(scopes or ()))
    kind_list = sorted(set(kinds)) if kinds else None
    if not all_scopes and not scope_list:
        return []
    query = str(query or "").strip()
    q_tokens = _tokens(query)
    c = _conn(owner)
    try:
        rows = _active(c, owner, scope_list, kind_list, now, as_of)
        if not rows:
            return []
        if query:
            by_id = {r["id"]: r for r in rows}
            ids = _fts_ids(c, owner, query)
            if ids is None:
                ids = [r["id"] for r in rows
                       if any(w in r["text"].casefold() for w in q_tokens)]
            if not ids:
                ids = [r["id"] for r in rows
                       if any(w in r["text"].casefold() for w in q_tokens)]
            rows = [by_id[i] for i in ids if i in by_id]
        scored = []
        for row in rows:
            rel = 1.0
            if q_tokens:
                seen = _tokens(row["text"])
                rel = (len(q_tokens & seen) / float(len(q_tokens))
                       if q_tokens else 1.0)
                if rel <= 0:
                    continue
            age_days = max(0.0, (now - float(row["created"])) / 86400.0)
            decay = _decay(row["kind"], age_days)
            imp = 0.5 + (int(row["importance"] or 5) / 10.0)
            scored.append((rel * decay * imp, row))
        scored.sort(key=lambda pair: (-pair[0], -float(pair[1]["created"]),
                                      pair[1]["id"]))
        out = []
        for score, row in scored[:k]:
            item = _row(row)
            item["score"] = round(score, 6)
            out.append(item)
        _track_activity([item["id"] for item in out], "GET")
        return out
    finally:
        c.close()


def iter_records(owner, *, scopes=None, kinds=None) -> list:
    """All episode records from the raw files, newest first, deduped by id."""
    owner = _safe_name(owner)
    paths = _dirs(owner)
    records = {}
    try:
        names = sorted(os.listdir(paths["episodes"]), reverse=True)
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        try:
            with open(os.path.join(paths["episodes"], name),
                      encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("id") and rec["id"] not in records:
                        records[rec["id"]] = rec
        except OSError:
            continue
    scope_set = (None if scopes is None or "*" in set(scopes or ())
                 else list(scopes or ()))
    kind_set = set(kinds) if kinds else None
    out = []
    for rec in records.values():
        if not _scope_match(rec.get("scope"), scope_set):
            continue
        if kind_set is not None and rec.get("kind") not in kind_set:
            continue
        out.append(rec)
    out.sort(key=lambda r: -float(r.get("created") or 0))
    return out


def deep_recall(owner, *, scopes, query, k=4, now=None) -> list:
    """Lane 2: scan the raw episode files, not just the derived FTS index."""
    query = str(query or "").strip()
    if not query:
        return []
    now = float(now or time.time())
    q = _tokens(query)
    if not q:
        return []
    scored = []
    for rec in iter_records(owner, scopes=scopes):
        seen = _tokens(rec.get("text"))
        if not seen:
            continue
        rel = len(q & seen) / float(len(q))
        if rel <= 0:
            continue
        age = max(0.0, (now - float(rec.get("created") or now)) / 86400.0)
        decay = _decay(rec.get("kind"), age)
        try:
            imp = 0.5 + (int(rec.get("importance") or 5) / 10.0)
        except (TypeError, ValueError):
            imp = 1.0
        scored.append((rel * decay * imp, rec))
    scored.sort(key=lambda pair: (-pair[0],
                                  -float(pair[1].get("created") or 0)))
    out = []
    for score, rec in scored[:max(1, min(int(k or 4), MAX_QUERY_K))]:
        item = dict(rec)
        item["score"] = round(score, 6)
        out.append(item)
    return out


def vectors_missing(owner, model, *, scopes=None, limit=32, now=None,
                    as_of=None) -> list:
    """Active records with no stored vector for ``model``, newest first:
    [{"id", "text"}]. Recall embeds a few of these per query."""
    owner = _safe_name(owner)
    model = str(model or "")
    if not model or not os.path.isdir(_dirs(owner)["base"]):
        return []
    now = float(now or time.time())
    scope_list = (None if scopes is None or "*" in set(scopes or ())
                  else sorted(set(scopes or ())))
    c = _conn(owner)
    try:
        rows = _active(c, owner, scope_list, None, now, as_of)
        have = {r["id"] for r in c.execute(
            "SELECT id FROM mem_vec WHERE model=?", (model,)).fetchall()}
        todo = [r for r in rows if r["id"] not in have]
        todo.sort(key=lambda r: -float(r["created"] or 0))
        return [{"id": r["id"], "text": r["text"]}
                for r in todo[:max(0, int(limit or 0))]]
    finally:
        c.close()


def store_vectors(owner, model, pairs) -> int:
    """Save (id, vector) pairs for ``model``. Returns how many were kept."""
    owner = _safe_name(owner)
    model = str(model or "")
    rows = []
    for rid, vec in (pairs or []):
        try:
            v = [float(x) for x in (vec or [])]
        except (TypeError, ValueError):
            continue
        if rid and v:
            rows.append((str(rid), model, len(v), json.dumps(v)))
    if not model or not rows:
        return 0
    with _LOCK:
        c = _conn(owner)
        try:
            c.executemany("INSERT OR REPLACE INTO mem_vec(id, model, dim, vec) "
                          "VALUES (?, ?, ?, ?)", rows)
            c.commit()
        finally:
            c.close()
    return len(rows)


def vector_recall(owner, *, scopes, model, vector, k=4, now=None,
                  as_of=None, min_score=0.2) -> list:
    """Cosine recall over the brain's stored vectors for ``model``. Same
    scope, validity and fading rules as ``recall``; it is fused with the
    word search by the caller."""
    owner = _safe_name(owner)
    try:
        q = [float(x) for x in (vector or [])]
    except (TypeError, ValueError):
        return []
    qn = math.sqrt(sum(x * x for x in q))
    if not q or not qn or not model or not os.path.isdir(_dirs(owner)["base"]):
        return []
    now = float(now or time.time())
    k = max(1, min(int(k or 4), MAX_QUERY_K))
    all_scopes = scopes is None or "*" in set(scopes or ())
    scope_list = None if all_scopes else sorted(set(scopes or ()))
    if not all_scopes and not scope_list:
        return []
    c = _conn(owner)
    try:
        rows = {r["id"]: r for r in _active(c, owner, scope_list, None, now,
                                            as_of)}
        if not rows:
            return []
        scored = []
        for v in c.execute("SELECT id, dim, vec FROM mem_vec WHERE model=?",
                           (str(model),)).fetchall():
            row = rows.get(v["id"])
            if row is None or int(v["dim"] or 0) != len(q):
                continue
            try:
                vec = json.loads(v["vec"])
            except ValueError:
                continue
            vn = math.sqrt(sum(x * x for x in vec))
            if not vn:
                continue
            cos = sum(a * b for a, b in zip(q, vec)) / (qn * vn)
            if cos < min_score:
                continue
            age = max(0.0, (now - float(row["created"])) / 86400.0)
            imp = 0.5 + (int(row["importance"] or 5) / 10.0)
            scored.append((cos * _decay(row["kind"], age) * imp, cos, row))
        scored.sort(key=lambda t: (-t[0], -float(t[2]["created"]), t[2]["id"]))
        out = []
        for score, cos, row in scored[:k]:
            item = _row(row)
            item["score"] = round(score, 6)
            item["similarity"] = round(cos, 6)
            out.append(item)
        return out
    finally:
        c.close()


def active_records(owner, *, scopes=None, kinds=None, now=None,
                   as_of=None) -> list:
    """Active, non-expired records from the index (the derived truth)."""
    owner = _safe_name(owner)
    now = float(now or time.time())
    scope_list = (None if scopes is None or "*" in set(scopes or ())
                  else sorted(set(scopes or ())))
    kind_list = sorted(set(kinds)) if kinds else None
    if not os.path.isdir(_dirs(owner)["base"]):
        return []
    c = _conn(owner)
    try:
        rows = _active(c, owner, scope_list, kind_list, now, as_of)
        return [_row(r) for r in rows]
    finally:
        c.close()


def inactive_ids(owner, *, scopes=None, kinds=None, now=None) -> list:
    """Ids that are superseded or expired, for pruning a derived index."""
    owner = _safe_name(owner)
    now = float(now or time.time())
    scope_list = (None if scopes is None or "*" in set(scopes or ())
                  else sorted(set(scopes or ())))
    kind_list = sorted(set(kinds)) if kinds else None
    if not os.path.isdir(_dirs(owner)["base"]):
        return []
    c = _conn(owner)
    try:
        clauses = ["owner = ?", "(superseded_by IS NOT NULL "
                   "OR (ttl IS NOT NULL AND ttl <= ?))"]
        params = [owner, now]
        if scope_list is not None:
            where, scope_params = _scope_where(scope_list)
            clauses.append(where)
            params.extend(scope_params)
        if kind_list:
            clauses.append("kind IN (%s)" % ",".join("?" for _ in kind_list))
            params.extend(kind_list)
        rows = c.execute("SELECT id FROM mem WHERE " + " AND ".join(clauses),
                         params).fetchall()
        return [r["id"] for r in rows]
    finally:
        c.close()


def _canonical(value):
    return " ".join(str(value or "").strip().lower().split())[:300]


def _entity_id(owner, scope, canonical):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          f"entity:{owner}|{scope}|{canonical}"))


def _ensure_entity(c, owner, scope, name):
    canonical = _canonical(name)
    if not canonical:
        return ""
    eid = _entity_id(owner, scope, canonical)
    now = time.time()
    c.execute("INSERT OR IGNORE INTO entities "
              "(id,owner,name,canonical,scope,created,updated) "
              "VALUES (?,?,?,?,?,?,?)",
              (eid, owner, str(name or "")[:300], canonical, scope, now, now))
    c.execute("INSERT OR REPLACE INTO entity_aliases "
              "(owner,alias,entity_id) VALUES (?,?,?)",
              (owner, canonical, eid))
    return eid


def _graph_upsert(c, rec):
    subject = _canonical(rec.get("subject"))
    predicate = _canonical(rec.get("predicate"))
    obj = rec.get("object")
    if not subject or not predicate or not _canonical(obj):
        return
    owner, scope, fact_id = rec["owner"], rec["scope"], rec["id"]
    vf = float(rec.get("valid_from") or rec.get("created") or time.time())
    vt = rec.get("valid_to")
    vt = float(vt) if vt is not None else None
    src = _ensure_entity(c, owner, scope, rec.get("subject"))
    dst = _ensure_entity(c, owner, scope, obj)
    prior = c.execute(
        "SELECT id, fact_id FROM fact_edges WHERE owner=? AND scope=? "
        "AND src=? AND relation=? AND valid_to IS NULL AND id<>?",
        (owner, scope, src, predicate, "edge:" + fact_id)).fetchall()
    for row in prior:
        c.execute("UPDATE fact_edges SET valid_to=?, superseded_by=? "
                  "WHERE id=?", (vf, fact_id, row["id"]))
        if row["fact_id"]:
            c.execute("UPDATE mem SET valid_to=? WHERE id=? AND owner=?",
                      (vf, row["fact_id"], owner))
    c.execute(
        "INSERT OR REPLACE INTO fact_edges (id,owner,scope,fact_id,src,"
        "relation,dst,dst_literal,statement,valid_from,valid_to,recorded_at,"
        "superseded_by,origin,source,confidence) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("edge:" + fact_id, owner, scope, fact_id, src, predicate, dst,
         str(obj or "")[:300], rec.get("text") or "", vf, vt,
         float(rec.get("created") or vf), None,
         rec.get("origin") or "", rec.get("source") or "",
         max(0.0, min(1.0, int(rec.get("importance") or 5) / 10.0))))


def _graph_rebuild(c, owner):
    c.execute("DELETE FROM fact_edges WHERE owner=?", (owner,))
    c.execute("DELETE FROM entity_aliases WHERE owner=?", (owner,))
    c.execute("DELETE FROM entities WHERE owner=?", (owner,))
    rows = c.execute(
        "SELECT * FROM mem WHERE owner=? AND subject<>'' AND "
        "predicate<>'' AND object<>'' ORDER BY created", (owner,)).fetchall()
    for row in rows:
        _graph_upsert(c, _row(row))


def graph_recall(owner, *, query, scopes=None, as_of=None, hops=1, k=8,
                 now=None) -> list:
    """Temporal entity-graph recall. Facts are edges with validity windows."""
    owner = _safe_name(owner)
    as_of = float(as_of if as_of is not None else (now or time.time()))
    k = max(1, min(int(k or 8), MAX_QUERY_K))
    q = _tokens(query)
    if not q or not os.path.isdir(_dirs(owner)["base"]):
        return []
    scope_set = (None if scopes is None or "*" in set(scopes or ())
                 else list(scopes or ()))
    c = _conn(owner)
    try:
        erows = c.execute(
            "SELECT e.*, s.name AS src_name, d.name AS dst_name "
            "FROM fact_edges e "
            "LEFT JOIN entities s ON s.id=e.src "
            "LEFT JOIN entities d ON d.id=e.dst "
            "WHERE e.owner=? AND e.valid_from<=? "
            "AND (e.valid_to IS NULL OR e.valid_to>?) "
            "ORDER BY e.recorded_at DESC LIMIT 5000",
            (owner, as_of, as_of)).fetchall()
        entrows = c.execute(
            "SELECT id, canonical, scope FROM entities WHERE owner=?",
            (owner,)).fetchall()
        if scope_set is not None:
            erows = [e for e in erows if _scope_match(e["scope"], scope_set)]
            entrows = [e for e in entrows
                       if _scope_match(e["scope"], scope_set)]
        seed_ids = {e["id"] for e in entrows
                    if any(t in str(e["canonical"] or "") for t in q)}
        selected = {}
        for edge in erows:
            text = str(edge["statement"] or "").lower()
            if (edge["src"] in seed_ids or edge["dst"] in seed_ids
                    or any(t in text for t in q)):
                selected[edge["id"]] = edge
        frontier = set(seed_ids)
        visited = set(seed_ids)
        for _ in range(max(0, min(int(hops or 0), 3))):
            nxt = set()
            for edge in erows:
                if edge["id"] in selected:
                    continue
                if edge["src"] in frontier or edge["dst"] in frontier:
                    selected[edge["id"]] = edge
                    nxt.add(edge["src"])
                    nxt.add(edge["dst"])
                    if len(selected) >= 200:
                        break
            frontier = nxt - visited
            visited |= nxt
            if len(selected) >= 200:
                break
        out = []
        for edge in selected.values():
            seen = _tokens(edge["statement"])
            rel = len(q & seen) / float(len(q))
            score = rel + (0.15 if (edge["src"] in seed_ids
                                    or edge["dst"] in seed_ids) else 0.0)
            out.append({
                "id": edge["fact_id"], "text": edge["statement"],
                "source": edge["source"] or "", "scope": edge["scope"],
                "kind": "fact", "origin": edge["origin"] or "",
                "valid_from": edge["valid_from"], "valid_to": edge["valid_to"],
                "subject": edge["src_name"] or "",
                "predicate": edge["relation"] or "",
                "object": edge["dst_literal"] or edge["dst_name"] or "",
                "score": round(score, 6), "via": "graph",
            })
        out.sort(key=lambda h: (-h["score"], -float(h.get("valid_from") or 0)))
        return out[:k]
    finally:
        c.close()


def _label(value) -> str:
    return _safe_name(value, "block")


def core_get(owner, label) -> str:
    path = under(_dirs(owner)["core"], _label(label) + ".md")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def core_labels(owner) -> list:
    d = _dirs(owner)["core"]
    try:
        return sorted(os.path.splitext(n)[0] for n in os.listdir(d)
                      if n.endswith(".md"))
    except OSError:
        return []


def core_set(owner, label, value, *, limit=None) -> dict:
    owner = _safe_name(owner)
    name = _label(label)
    text = str(value or "")
    cap = int(limit) if limit else CORE_DEFAULT_LIMITS.get(
        name, CORE_FALLBACK_LIMIT)
    if len(text) > cap:
        raise ValueError(f"core block exceeds limit ({len(text)} > {cap})")
    paths = init(owner)
    path = os.path.join(paths["core"], name + ".md")
    history = ""
    with _LOCK:
        if os.path.exists(path):
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            history = os.path.join(paths["history"], f"{name}-{stamp}.md")
            try:
                with open(path, "rb") as src, open(history, "wb") as dst:
                    dst.write(src.read())
            except OSError:  # pragma: no cover
                history = ""
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    _track_activity(["core:" + name], "WRITE")
    return {"label": name, "chars": len(text), "limit": cap,
            "history": history}


def reset_sources(owner, sources) -> int:
    """Supersede all active memories whose source is one of ``sources``."""
    owner = _safe_name(owner)
    srcs = {str(s) for s in (sources or [])}
    if not srcs:
        return 0
    c = _conn(owner)
    try:
        rows = c.execute(
            "SELECT id, source FROM mem WHERE owner=? AND superseded_by IS NULL",
            (owner,)).fetchall()
        ids = [r["id"] for r in rows if str(r["source"] or "") in srcs]
        for i in ids:
            c.execute("UPDATE mem SET superseded_by='dream-reset' "
                      "WHERE id=? AND owner=?", (i, owner))
        c.commit()
        return len(ids)
    finally:
        c.close()


def forget_chat(owner, chat_id) -> int:
    """Supersede memories whose chat_id contains this chat (cascade delete)."""
    owner = _safe_name(owner)
    cid = str(chat_id or "").strip()
    if not cid:
        return 0
    c = _conn(owner)
    try:
        rows = c.execute(
            "SELECT id, chat_id, source FROM mem WHERE owner=? "
            "AND superseded_by IS NULL", (owner,)).fetchall()
        ids = []
        for r in rows:
            parts = {p.strip() for p in str(r["chat_id"] or "").split(",")
                     if p.strip()}
            src = str(r["source"] or "")
            # Provenance-carrying facts, plus older facts whose source still
            # embeds the chat id (chat:<id>, conversation:<id>, …).
            if cid in parts or (src and cid in src):
                ids.append(r["id"])
        for i in ids:
            c.execute("UPDATE mem SET superseded_by='chat-deleted' "
                      "WHERE id=? AND owner=?", (i, owner))
        c.commit()
        return len(ids)
    finally:
        c.close()


def forget(owner, rec_id) -> bool:
    """Delete one memory (the Memory search page): superseded, not erased,
    so the audit history in the episode files stays intact."""
    return supersede(owner, rec_id, "user-deleted")


def supersede(owner, old_id, by_id) -> bool:
    """Mark one memory as superseded by another (keeps audit history)."""
    owner = _safe_name(owner)
    c = _conn(owner)
    try:
        cur = c.execute(
            "UPDATE mem SET superseded_by=? WHERE id=? AND owner=? "
            "AND superseded_by IS NULL", (str(by_id), str(old_id), owner))
        c.commit()
        return cur.rowcount > 0
    finally:
        c.close()


def consolidate(owner, *, scope=None, kinds=None) -> dict:
    owner = _safe_name(owner)
    now = time.time()
    kind_list = sorted(set(kinds)) if kinds else None
    scopes = [scope] if scope else None
    c = _conn(owner)
    scanned = superseded = 0
    try:
        rows = _active(c, owner, scopes, kind_list, now)
        groups = {}
        for row in rows:
            groups.setdefault((row["scope"], row["kind"]), []).append(row)
        for rows_g in groups.values():
            rows_g.sort(key=lambda r: (-float(r["created"]), r["id"]))
            kept = []
            for row in rows_g:
                scanned += 1
                dup = next((k for k in kept
                            if _jaccard(row["text"], k["text"])
                            >= NEAR_DUP_JACCARD), None)
                if dup is not None:
                    c.execute("UPDATE mem SET superseded_by=? WHERE id=?",
                              (dup["id"], row["id"]))
                    superseded += 1
                else:
                    kept.append(row)
        c.commit()
    finally:
        c.close()
    return {"scanned": scanned, "superseded": superseded}


def rebuild_index(owner) -> dict:
    owner = _safe_name(owner)
    paths = init(owner)
    records = {}
    try:
        names = sorted(n for n in os.listdir(paths["episodes"])
                       if n.endswith(".jsonl"))
    except OSError:
        names = []
    for name in names:
        try:
            with open(os.path.join(paths["episodes"], name),
                      encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("id"):
                        records[rec["id"]] = rec
        except OSError:
            continue
    ordered = sorted(records.values(), key=lambda r: float(r.get("created") or 0))
    c = _conn(owner)
    indexed = 0
    try:
        c.execute("DELETE FROM mem")
        try:
            c.execute("DELETE FROM mem_fts")
        except sqlite3.Error:  # pragma: no cover
            pass
        for rec in ordered:
            rec.setdefault("owner", owner)
            if not _eligible(rec.get("origin"), rec.get("session"),
                             rec.get("kind")):
                continue
            sup = rec.get("supersedes")
            if sup:
                c.execute("UPDATE mem SET superseded_by=? WHERE id=? "
                          "AND superseded_by IS NULL", (rec["id"], sup))
            _index_row(c, rec)
            indexed += 1
        _graph_rebuild(c, owner)
        c.commit()
    finally:
        c.close()
    return {"records": len(records), "indexed": indexed}


def stats(owner) -> dict:
    owner = _safe_name(owner)
    paths = init(owner)
    episodes = 0
    try:
        for name in os.listdir(paths["episodes"]):
            if not name.endswith(".jsonl"):
                continue
            with open(os.path.join(paths["episodes"], name),
                      encoding="utf-8") as f:
                episodes += sum(1 for line in f if line.strip())
    except OSError:
        pass
    active = superseded = entities = edges = 0
    try:
        c = _conn(owner)
        try:
            try:
                entities = c.execute(
                    "SELECT COUNT(*) FROM entities WHERE owner=?",
                    (owner,)).fetchone()[0]
                edges = c.execute(
                    "SELECT COUNT(*) FROM fact_edges WHERE owner=?",
                    (owner,)).fetchone()[0]
            except sqlite3.Error:  # pragma: no cover
                pass
            active = c.execute(
                "SELECT COUNT(*) FROM mem WHERE owner=? AND "
                "superseded_by IS NULL AND (ttl IS NULL OR ttl > ?)",
                (owner, time.time())).fetchone()[0]
            superseded = c.execute(
                "SELECT COUNT(*) FROM mem WHERE owner=? AND "
                "superseded_by IS NOT NULL", (owner,)).fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:  # pragma: no cover
        pass
    core = {label: len(core_get(owner, label))
            for label in core_labels(owner)}
    return {"episodes": episodes, "active": active, "superseded": superseded,
            "entities": entities, "edges": edges,
            "core": core, "db": paths["db"]}
