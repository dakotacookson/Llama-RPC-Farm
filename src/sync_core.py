"""Record-level sync between a standalone profile and a farm user (phase 8).

SPEC-COMPANION-STANDALONE-MODE-001 §9/§9.1. Both sides run this module on
their own storage; the farm serves ``POST /api/assistant/sync`` and the
standalone sidecar's worker (standalone_sync) calls it.

Model
-----
* Every synced thing is a record ``"<domain>/<id>"`` with a write-time
  timestamp ``u`` (native ``updated`` fields, store stamps taken in
  ``_write_store``, SQLite tombstone triggers), a content hash and data.
  Timestamps come from write time, never from sync time, so an edit made on
  an offline laptop keeps its real age when it is uploaded days later.
* Newest ``u`` wins, for every domain and for deletes (user decision, spec
  §9.1). The losing side's version is kept as a conflict copy, never lost.
* Each side keeps an index ``{key: {h, u, rev, del}}`` of what it last agreed
  with the other. A record whose current hash differs from the index is a
  change: the client's outbox is derived from it, so it survives restarts and
  any length of disconnect without a separate queue. The farm stamps every
  record it accepts or sees change with a monotonic receive revision; clients
  pull "everything after my cursor", which also delivers records other
  devices uploaded with old timestamps.
* Clock skew: the client sends its clock, the farm normalizes incoming ``u``
  by the difference and converts outgoing ``u`` back.
* First join is just a sync with an empty index: everything local is pushed
  (auth items, i.e. providers and their keys, included), everything on the
  farm is pulled, newest wins per record.

Credentials stay inside the encrypted Harness store on both sides; they are
never logged or written to the index (which holds only keys and hashes).
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import threading
import time

OWNER_TOKEN = "@owner"
# per-device: a farm embedding model or collection name means nothing on a
# laptop (and the reverse); each side indexes with its own. Model picks are
# per device too: the farm and this computer offer different models (farm
# serving vs. Local/loopback providers), so each keeps its own choices.
DEVICE_LOCAL_SETTINGS = {"terminal_target", "desktop_harness",
                         "embedding_model", "collection",
                         "chat_model", "vision_model", "audio_model",
                         "decision_model", "planner_model", "extract_model",
                         "harness_backend", "harness_model", "agent_models",
                         "board_unified_model", "memory_rerank",
                         # addons are installed per machine (an MCP server or
                         # plugin on the laptop is a process on the laptop), so
                         # which ones are switched on is per machine too
                         "skills", "mcp_servers", "plugin_tools", "prompts",
                         # safety choices about the machine tools run on:
                         # "skip approvals on my laptop" must not become
                         # "skip approvals on the farm"
                         "bypass_permissions", "terminal"}
# providers that only exist on one machine: the Local card, and anything on
# loopback (127.0.0.1 on the laptop is not 127.0.0.1 on the farm)
DEVICE_LOCAL_PROVIDERS = {"local-omni"}
_LOOPBACK = re.compile(r"^https?://(127\.\d+\.\d+\.\d+|localhost|\[::1\])(:|/|$)", re.I)


def device_local_provider(p) -> bool:
    if not isinstance(p, dict):
        return False
    if str(p.get("id") or "") in DEVICE_LOCAL_PROVIDERS or \
            str(p.get("kind") or "") in DEVICE_LOCAL_PROVIDERS:
        return True
    return bool(_LOOPBACK.match(str(p.get("base_url") or "").strip()))
_STORE_LISTS = ("providers", "agent_profiles", "commands")
_TOMB_KEEP = 90 * 86400
_SKEW_MIN = 2.0
PAGE_ITEMS = 200
PAGE_BYTES = 4_000_000


def _hash(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


def device_id() -> str:
    try:
        import standalone
        if standalone.enabled():
            return "local-" + str(standalone.profile_info().get("profile_id") or "")
    except Exception:  # noqa: BLE001
        pass
    return "farm"


class Ident:
    """Who is syncing. ``login`` (human name, for per-user collection
    names), ``qallow`` (Qdrant collections this identity may read; None =
    all) and ``admin`` are set by the farm endpoint; a standalone profile is
    its own admin."""

    def __init__(self, owner: str, key: str, login: str = "",
                 qallow=None, admin: bool = True):
        self.owner, self.key = owner, key
        self.login, self.qallow, self.admin = login, qallow, admin


def _resolve(data):
    """Domains may return data as a zero-arg callable (large records are
    only read when they are actually sent)."""
    return data() if callable(data) else data


# --------------------------------------------------------------------------
# Binary blobs (card attachments). Records carry ``"_blob": sha256``; the
# bytes travel separately (PUT/GET /api/assistant/sync/blobs/{sha}) and are
# staged here until the record is applied.

BLOB_MAX = 50 * 1024 * 1024
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def blob_dir(owner: str) -> str:
    from farm_addons import config
    d = os.path.join(config.config_dir(), "sync", "blobs",
                     re.sub(r"[^A-Za-z0-9_-]", "_", owner)[:64])
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blob_file(ident, sha: str) -> str:
    """A local file with these bytes: a staged upload/download, or a record
    that already holds them. '' when absent."""
    if not _SHA_RE.match(str(sha or "")):
        return ""
    p = os.path.join(blob_dir(ident.owner), sha)
    if os.path.isfile(p):
        return p
    for dom in DOMAINS.values():
        find = getattr(dom, "blob_lookup", None)
        if find:
            try:
                got = find(ident, sha)
            except Exception:  # noqa: BLE001
                got = ""
            if got and os.path.isfile(got):
                return got
    return ""


def stage_blob(ident, sha: str, chunks) -> str:
    """Write bytes (an iterable of chunks) to staging, verifying the hash."""
    if not _SHA_RE.match(str(sha or "")):
        raise ValueError("bad blob id")
    d = blob_dir(ident.owner)
    tmp = os.path.join(d, sha + ".part")
    h, n = hashlib.sha256(), 0
    with open(tmp, "wb") as f:
        for chunk in chunks:
            n += len(chunk)
            if n > BLOB_MAX:
                f.close()
                os.remove(tmp)
                raise ValueError("blob too large")
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != sha:
        os.remove(tmp)
        raise ValueError("blob content does not match its id")
    os.replace(tmp, os.path.join(d, sha))
    return os.path.join(d, sha)


def prune_blobs(owner: str, keep: float = 7 * 86400) -> None:
    cutoff = time.time() - keep
    for p in glob.glob(os.path.join(blob_dir(owner), "*")):
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
        except OSError:
            pass


def _A():
    from routes import assistant
    return assistant


# --------------------------------------------------------------------------
# Harness store (chats + small keyed items). Stamps are taken on every write.

def _store_items(d: dict) -> dict:
    out = {}
    s = d.get("settings")
    if isinstance(s, dict):  # per field: an edit to one never clobbers others
        for k, v in s.items():
            if k not in DEVICE_LOCAL_SETTINGS:
                out[f"settings/{k}"] = v
    if isinstance(d.get("permissions"), list):
        out["permissions"] = d["permissions"]
    for name in _STORE_LISTS:
        for item in d.get(name) or []:
            if name == "providers" and device_local_provider(item):
                continue
            if isinstance(item, dict):
                iid = str(item.get("id") or item.get("name") or "").strip()
                if iid:
                    out[f"{name}/{iid}"] = item
    todos = d.get("todos")
    if isinstance(todos, dict):
        for chat, val in todos.items():
            if isinstance(val, list):
                out[f"todos/{chat}"] = val
    return out


def stamp_store(d: dict, now: float | None = None) -> None:
    """Called by _write_store: record when each store item last changed and
    when one disappeared. Cheap: only small keys are hashed."""
    now = float(now or time.time())
    h = d.get("_sync_h") if isinstance(d.get("_sync_h"), dict) else {}
    t = d.get("_sync_t") if isinstance(d.get("_sync_t"), dict) else {}
    dead = d.get("_sync_del") if isinstance(d.get("_sync_del"), dict) else {}
    cur = _store_items(d)
    for k, v in cur.items():
        hv = _hash(v)
        if h.get(k) != hv:
            h[k], t[k] = hv, now
        dead.pop(k, None)
    for k in [k for k in h if k not in cur]:
        dead[k] = now
        h.pop(k, None)
        t.pop(k, None)
    cutoff = now - _TOMB_KEEP
    d["_sync_h"], d["_sync_t"] = h, t
    d["_sync_del"] = {k: v for k, v in dead.items() if float(v or 0) >= cutoff}


class StoreDomain:
    name = "store"

    def snapshot(self, ident):
        d = _A()._read_store(ident.owner, ident.key)
        t = d.get("_sync_t") or {}
        upd = float(d.get("updated") or 0)
        recs = {k: (float(t.get(k) or upd), v)
                for k, v in _store_items(d).items()}
        return recs, dict(d.get("_sync_del") or {})

    def apply_many(self, ident, items):
        A = _A()
        with A._store_lock:
            d = A._read_store(ident.owner, ident.key)
            h = d.setdefault("_sync_h", {})
            t = d.setdefault("_sync_t", {})
            dead = d.setdefault("_sync_del", {})
            for iid, data, u in items:
                if iid.startswith("settings/"):
                    field = iid.split("/", 1)[1]
                    if field not in A._SETTINGS_KEYS or field in DEVICE_LOCAL_SETTINGS:
                        continue
                    cur_s = d.get("settings") if isinstance(d.get("settings"), dict) else {}
                    if data is None:
                        cur_s.pop(field, None)
                    else:
                        cur_s[field] = data
                    d["settings"] = cur_s
                elif iid == "permissions":
                    d["permissions"] = data if isinstance(data, list) else []
                elif iid.startswith("todos/"):
                    todos = d.get("todos") if isinstance(d.get("todos"), dict) else {}
                    chat = iid.split("/", 1)[1]
                    if data is None:
                        todos.pop(chat, None)
                    else:
                        todos[chat] = data
                    d["todos"] = todos
                else:
                    name, _, key = iid.partition("/")
                    if name not in _STORE_LISTS:
                        continue
                    if name == "providers" and (key in DEVICE_LOCAL_PROVIDERS
                                                or device_local_provider(data)):
                        continue   # never take another machine's local provider
                    if name == "providers" and data is not None and not (
                            isinstance(data, dict)
                            and str(data.get("base_url") or "").strip().lower()
                            .startswith(("http://", "https://"))):
                        continue   # same rule as saving one by hand: http(s) only
                    keep_local = [v for v in (d.get(name) or []) if name == "providers"
                                  and isinstance(v, dict) and device_local_provider(v)
                                  and str(v.get("id") or "") == key]
                    if keep_local:
                        continue   # same id is a machine-local provider here
                    vals = [v for v in (d.get(name) or []) if isinstance(v, dict)
                            and str(v.get("id") or v.get("name") or "") != key]
                    if data is not None:
                        vals.append(data)
                    d[name] = vals
                cur = _store_items(d)
                if data is None:
                    h.pop(iid, None)
                    t.pop(iid, None)
                    dead[iid] = u
                elif iid in cur:
                    h[iid], t[iid] = _hash(cur[iid]), u
                    dead.pop(iid, None)
            A._write_store(ident.owner, d, ident.key)


class ChatsDomain:
    name = "chats"

    def snapshot(self, ident):
        d = _A()._read_store(ident.owner, ident.key)
        recs = {c["id"]: (float(c.get("updated") or 0), c)
                for c in d.get("conversations") or [] if c.get("id")}
        return recs, {k: float(v or 0) for k, v in
                      (d.get("deleted_chats") or {}).items()}

    def apply_many(self, ident, items):
        A = _A()
        with A._store_lock:
            d = A._read_store(ident.owner, ident.key)
            convs = d.get("conversations") or []
            dead = d.get("deleted_chats") if isinstance(d.get("deleted_chats"), dict) else {}
            for cid, data, u in items:
                convs = [c for c in convs if c.get("id") != cid]
                if data is None:
                    dead[cid] = u
                else:
                    data = dict(data, id=cid, updated=u)
                    convs.append(data)
                    dead.pop(cid, None)
            d["conversations"] = convs
            d["deleted_chats"] = dead
            d = A._normalize_store(d)
            A._write_store(ident.owner, d, ident.key)


# --------------------------------------------------------------------------
# Memory brain: immutable episodes (union by id) + core blocks (mtime).

def _scope_out(scope: str, owner: str) -> str:
    return str(scope or "").replace(str(owner), OWNER_TOKEN) if owner else scope


def _scope_in(scope: str, owner: str) -> str:
    return str(scope or "").replace(OWNER_TOKEN, str(owner))


class MemoryDomain:
    name = "memory"

    def _mb(self):
        from farm_addons import memory_brain
        return memory_brain

    def snapshot(self, ident):
        mb = self._mb()
        owner = mb._safe_name(ident.owner)
        paths = mb._dirs(owner)
        recs = {}
        for path in sorted(glob.glob(os.path.join(paths["episodes"], "*.jsonl"))):
            try:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        if not rec.get("id"):
                            continue
                        rec = dict(rec)
                        rec.pop("owner", None)
                        rec["scope"] = _scope_out(rec.get("scope"), ident.owner)
                        recs["ep/" + str(rec["id"])] = (
                            float(rec.get("created") or 0), rec)
            except OSError:
                continue
        for label in mb.core_labels(owner):
            p = os.path.join(paths["core"], label + ".md")
            try:
                recs["core/" + label] = (os.path.getmtime(p),
                                         {"text": mb.core_get(owner, label)})
            except OSError:
                pass
        return recs, {}

    def apply_many(self, ident, items):
        mb = self._mb()
        owner = mb._safe_name(ident.owner)
        mb.init(owner)
        have = set(self.snapshot(ident)[0])
        new_eps = []
        for iid, data, u in items:
            if data is None:
                continue  # episodes are immutable; supersession is a record
            if iid.startswith("core/"):
                label = iid.split("/", 1)[1]
                mb.core_set(owner, label, str(data.get("text") or ""),
                            limit=10_000_000)
                p = os.path.join(mb._dirs(owner)["core"], mb._label(label) + ".md")
                try:
                    os.utime(p, (u, u))
                except OSError:
                    pass
            elif iid.startswith("ep/") and iid not in have:
                rec = dict(data, owner=owner,
                           scope=_scope_in(data.get("scope"), ident.owner))
                mb._append_jsonl(owner, rec)
                new_eps.append(rec)
        if new_eps:
            c = mb._conn(owner)
            try:
                for rec in sorted(new_eps, key=lambda r: float(r.get("created") or 0)):
                    if not mb._eligible(rec.get("origin"), rec.get("session"),
                                        rec.get("kind")):
                        continue
                    if rec.get("supersedes"):
                        c.execute("UPDATE mem SET superseded_by=? WHERE id=? "
                                  "AND superseded_by IS NULL",
                                  (rec["id"], rec["supersedes"]))
                    mb._index_row(c, rec)
                    try:
                        mb._graph_upsert(c, rec)
                    except Exception:  # noqa: BLE001
                        pass
                c.commit()
            finally:
                c.close()


# --------------------------------------------------------------------------
# SQLite-backed domains (boards, automations). Deletes leave tombstones via
# triggers created by the owning modules' schema code.

TOMBSTONE_SQL = """
CREATE TABLE IF NOT EXISTS sync_tombstones (
  owner TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL,
  t REAL NOT NULL, PRIMARY KEY (owner, kind, id));
"""
_NOW_SQL = "((julianday('now') - 2440587.5) * 86400.0)"


def tombstone_trigger(table: str, kind: str, owner_col: str = "owner") -> str:
    return (f"CREATE TRIGGER IF NOT EXISTS sync_tomb_{table} AFTER DELETE ON "
            f"{table} BEGIN INSERT OR REPLACE INTO sync_tombstones "
            f"(owner, kind, id, t) VALUES (old.{owner_col}, '{kind}', old.id, "
            f"{_NOW_SQL}); END;")


class _SqlDomain:
    # kind -> (table, updated column or None, excluded columns)
    tables: dict = {}

    def _conn(self):
        raise NotImplementedError

    def _row_out(self, kind, row, ident):
        return {k: row[k] for k in row.keys()
                if k not in self.tables[kind][2] and k != "owner"}

    def snapshot(self, ident):
        recs, tombs = {}, {}
        c = self._conn()
        try:
            for kind, (table, ucol, _ex) in self.tables.items():
                for row in c.execute(self._select(kind, table), (ident.owner,)):
                    u = float(row[ucol] or 0) if ucol else 0.0
                    recs[f"{kind}/{row['id']}"] = (u, self._row_out(kind, row, ident))
            for row in c.execute("SELECT kind, id, t FROM sync_tombstones "
                                 "WHERE owner=?", (ident.owner,)):
                if row["kind"] in self.tables:
                    tombs[f"{row['kind']}/{row['id']}"] = float(row["t"])
        finally:
            c.close()
        return recs, tombs

    def _select(self, kind, table):
        return f"SELECT * FROM {table} WHERE owner=?"

    def _upsert(self, c, kind, rid, data, u, ident):
        table, ucol, _ex = self.tables[kind]
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        row = {k: v for k, v in data.items() if k in cols}
        row.update(id=rid, owner=ident.owner)
        if ucol:
            row[ucol] = u
        exists = c.execute(f"SELECT 1 FROM {table} WHERE id=? AND owner=?",
                           (rid, ident.owner)).fetchone()
        if exists:
            sets = ",".join(f"{k}=?" for k in row if k not in ("id", "owner"))
            c.execute(f"UPDATE {table} SET {sets} WHERE id=? AND owner=?",
                      [row[k] for k in row if k not in ("id", "owner")]
                      + [rid, ident.owner])
        else:
            keys = list(row)
            c.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES "
                      f"({','.join('?' for _ in keys)})", [row[k] for k in keys])

    def apply_many(self, ident, items):
        c = self._conn()
        try:
            for iid, data, u in items:
                kind, _, rid = iid.partition("/")
                if kind not in self.tables:
                    continue
                table = self.tables[kind][0]
                if data is None:
                    c.execute(f"DELETE FROM {table} WHERE id=? AND owner=?",
                              (rid, ident.owner))
                    c.execute("INSERT OR REPLACE INTO sync_tombstones "
                              "(owner, kind, id, t) VALUES (?,?,?,?)",
                              (ident.owner, kind, rid, u))
                else:
                    try:
                        self._upsert(c, kind, rid, data, u, ident)
                    except BlobMissing:
                        continue  # not stored: the engine retries it
                    c.execute("DELETE FROM sync_tombstones WHERE owner=? AND "
                              "kind=? AND id=?", (ident.owner, kind, rid))
            c.commit()
        finally:
            c.close()


class BlobMissing(Exception):
    pass


class BoardsDomain(_SqlDomain):
    name = "boards"
    tables = {
        "board": ("boards", "updated", set()),
        "card": ("cards", "updated_at", {"lease_until", "heartbeat_at"}),
        "comment": ("card_comments", "created_at", set()),
        # bytes travel as a blob; the path is per side
        "attachment": ("card_attachments", "created_at", {"relpath", "sha256"}),
    }

    def _conn(self):
        import assistant_board
        return assistant_board._conn()

    def _att_path(self, relpath: str) -> str:
        import assistant_board
        root = assistant_board._attachments_root()
        p = os.path.normpath(os.path.join(root, relpath or ""))
        return p if relpath and p.startswith(os.path.normpath(root) + os.sep) else ""

    def _row_out(self, kind, row, ident):
        out = super()._row_out(kind, row, ident)
        if kind == "card":  # claim owner travels with the card
            out["runs_on"] = out.get("runs_on") or device_id()
        if kind == "attachment":
            sha = row["sha256"]
            if not sha:  # attachment from before hashing: hash once, keep it
                p = self._att_path(row["relpath"])
                sha = file_sha256(p) if p and os.path.isfile(p) else ""
                if sha:
                    c = self._conn()
                    try:
                        c.execute("UPDATE card_attachments SET sha256=? WHERE "
                                  "id=? AND owner=?", (sha, row["id"], ident.owner))
                        c.commit()
                    finally:
                        c.close()
            out["_blob"] = sha
        return out

    def snapshot(self, ident):
        recs, tombs = super().snapshot(ident)
        # an attachment whose file is gone cannot be sent
        return ({k: v for k, v in recs.items()
                 if not k.startswith("attachment/") or v[1].get("_blob")}, tombs)

    def blob_lookup(self, ident, sha):
        c = self._conn()
        try:
            r = c.execute("SELECT relpath FROM card_attachments WHERE owner=? "
                          "AND sha256=? LIMIT 1", (ident.owner, sha)).fetchone()
        finally:
            c.close()
        return self._att_path(r[0]) if r else ""

    def _upsert(self, c, kind, rid, data, u, ident):
        if kind != "attachment":
            return super()._upsert(c, kind, rid, data, u, ident)
        import shutil

        import assistant_board
        sha = str(data.get("_blob") or "")
        src = blob_file(ident, sha)
        if not src:
            raise BlobMissing(sha)
        card = str(data.get("card_id") or "")
        rel = os.path.join(card, rid + "_" + assistant_board._safe_filename(
            data.get("filename") or "attachment"))
        dest = self._att_path(rel)
        if not dest:
            raise BlobMissing(sha)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.abspath(src) != os.path.abspath(dest):
            shutil.copyfile(src, dest + ".sync-tmp")
            os.replace(dest + ".sync-tmp", dest)
        row = {k: v for k, v in data.items() if k != "_blob"}
        super()._upsert(c, kind, rid, row, u, ident)
        c.execute("UPDATE card_attachments SET relpath=?, sha256=? WHERE id=? "
                  "AND owner=?", (rel, sha, rid, ident.owner))

    def apply_many(self, ident, items):
        import assistant_board
        with assistant_board._LOCK:
            gone, keep = [], []
            for iid, data, u in items:
                if iid.startswith("attachment/") and data is None:
                    c = self._conn()
                    try:
                        r = c.execute("SELECT relpath FROM card_attachments WHERE "
                                      "id=? AND owner=?", (iid.split("/", 1)[1],
                                                           ident.owner)).fetchone()
                    finally:
                        c.close()
                    if r:
                        gone.append(self._att_path(r[0]))
                keep.append((iid, data, u))
            super().apply_many(ident, keep)
            for p in gone:
                try:
                    if p:
                        os.remove(p)
                except OSError:
                    pass


_JOB_VOLATILE = {"key_enc", "base", "user", "next_run", "last_run",
                 "last_status", "last_output", "last_outcome", "state_json"}


class AutomationsDomain(_SqlDomain):
    name = "automations"
    tables = {
        "job": ("jobs", "updated", _JOB_VOLATILE),
        "run": ("runs", "started", set()),
    }

    def _conn(self):
        import assistant_automation
        return assistant_automation._conn()

    def _select(self, kind, table):
        if kind == "run":  # history is a ledger; recent runs are enough
            return (f"SELECT * FROM {table} WHERE owner=? AND started >= "
                    f"{time.time() - 30 * 86400}")
        return super()._select(kind, table)

    def _row_out(self, kind, row, ident):
        out = super()._row_out(kind, row, ident)
        if kind == "job":
            import assistant_automation
            out["runs_on"] = assistant_automation.runs_on(dict(row))
        return out

    def _upsert(self, c, kind, rid, data, u, ident):
        if kind == "job":
            # the run key is bound to this side's identity, set just below
            data = dict(data, key_enc="")
        super()._upsert(c, kind, rid, data, u, ident)
        if kind != "job":
            return
        import assistant_automation
        import secrets_vault
        row = c.execute("SELECT key_enc, cron, trigger_type FROM jobs WHERE id=? "
                        "AND owner=?", (rid, ident.owner)).fetchone()
        fields = {}
        if not row["key_enc"]:
            fields["key_enc"] = secrets_vault.encrypt_value(ident.key)
        nr = 0.0
        try:
            if row["trigger_type"] == "cron":
                nr = assistant_automation.next_run(row["cron"])
            elif row["trigger_type"] == "once":
                from datetime import datetime
                nr = datetime.fromisoformat(row["cron"]).timestamp()
        except Exception:  # noqa: BLE001
            nr = 0.0
        fields["next_run"] = nr
        c.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in fields)
                  + " WHERE id=? AND owner=?", list(fields.values()) + [rid, ident.owner])


DOMAINS = {d.name: d for d in (ChatsDomain(), StoreDomain(), MemoryDomain(),
                               BoardsDomain(), AutomationsDomain())}


def _register_memory_domains():
    import sync_memory  # notes (Obsidian) + rag (Qdrant documents)
    for d in sync_memory.domains():
        DOMAINS[d.name] = d


_register_memory_domains()


# --------------------------------------------------------------------------
# Snapshot / index

def snapshot(ident) -> dict:
    """{key: {"u", "h", "data", "del"}} for every domain."""
    out = {}
    for name, dom in DOMAINS.items():
        try:
            recs, tombs = dom.snapshot(ident)
        except Exception:  # noqa: BLE001 - a broken domain must not block others
            continue
        for rid, rec in recs.items():
            u, data = rec[0], rec[1]
            h = rec[2] if len(rec) > 2 and rec[2] else ""
            if not h:
                data = _resolve(data)
                h = _hash(data)
            out[f"{name}/{rid}"] = {"u": u, "h": h, "data": data,
                                    "del": False}
        for rid, t in tombs.items():
            k = f"{name}/{rid}"
            if k not in out:
                out[k] = {"u": float(t), "h": "", "data": None, "del": True}
    return out


def apply(ident, recs: list) -> None:
    """Apply [(key, data|None, u)] grouped by domain."""
    groups = {}
    for key, data, u in recs:
        dom, _, rid = key.partition("/")
        if dom in DOMAINS and rid:
            groups.setdefault(dom, []).append((rid, data, float(u)))
    for dom, items in groups.items():
        DOMAINS[dom].apply_many(ident, items)
    if any(d in groups for d in ("memory", "rag", "notes")):
        try:
            import memory_reindex
            memory_reindex.kick(ident)
        except Exception:  # noqa: BLE001 - indexing never blocks sync
            pass


def available(ident, dom: str) -> str:
    """'' when this side can store ``dom`` records, else why not."""
    fn = getattr(DOMAINS.get(dom), "unavailable", None)
    try:
        return fn(ident) if fn else ""
    except Exception as e:  # noqa: BLE001
        return str(e)[:200]


_LOCKS: dict = {}
_LOCKS_GUARD = threading.Lock()


def owner_lock(owner: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(owner, threading.Lock())


def _index_path(owner: str, base: str | None = None) -> str:
    if base is None:
        from farm_addons import config
        base = config.config_dir()
    d = os.path.join(base, "sync")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, re.sub(r"[^A-Za-z0-9_-]", "_", owner)[:64] + ".json")


def load_index(owner: str) -> dict:
    try:
        with open(_index_path(owner), encoding="utf-8") as f:
            idx = json.load(f)
        if isinstance(idx, dict):
            idx.setdefault("records", {})
            return idx
    except (OSError, ValueError):
        pass
    return {"records": {}, "seq": 0.0}


def save_index(owner: str, idx: dict) -> None:
    path = _index_path(owner)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, separators=(",", ":"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def save_conflicts(ident, lost: list) -> None:
    """Keep the losing versions (encrypted, in the Harness store)."""
    if not lost:
        return
    A = _A()
    with A._store_lock:
        d = A._read_store(ident.owner, ident.key)
        cur = d.get("sync_conflicts") if isinstance(d.get("sync_conflicts"), list) else []
        cur.extend(lost)
        d["sync_conflicts"] = cur[-200:]
        A._write_store(ident.owner, d, ident.key)


def conflicts(ident) -> list:
    d = _A()._read_store(ident.owner, ident.key)
    return list(reversed(d.get("sync_conflicts") or []))


def _lost(key, rec, side, why) -> dict:
    return {"key": key, "u": rec.get("u"), "data": _resolve(rec.get("data")),
            "deleted": bool(rec.get("del")), "side": side, "reason": why,
            "at": time.time()}


# --------------------------------------------------------------------------
# Farm side

def serve(ident, req: dict) -> dict:
    """Handle one sync round from a device (push, then pull a page)."""
    now = time.time()
    try:
        offset = now - float(req.get("now") or now)
    except (TypeError, ValueError):
        offset = 0.0
    if abs(offset) < _SKEW_MIN:
        offset = 0.0
    device = str(req.get("device") or "")[:120]
    cursor = float(req.get("cursor") or 0)
    with owner_lock(ident.owner):
        idx = load_index(ident.owner)
        recs = idx["records"]

        def bump():
            idx["seq"] = max(time.time(), float(idx.get("seq") or 0) + 1e-6)
            return idx["seq"]

        snap = snapshot(ident)
        # farm-side edits since the last round (made in the farm UI)
        for k, r in snap.items():
            e = recs.get(k)
            if r["del"]:
                if e and not e.get("del"):
                    recs[k] = {"h": "", "u": r["u"], "del": True, "rev": bump()}
            elif not e or e.get("h") != r["h"]:
                recs[k] = {"h": r["h"], "u": r["u"], "del": False, "rev": bump()}

        acks, forced, lost, to_apply = [], set(), [], []
        why_not: dict = {}
        pushed_h: dict = {}
        for ch in req.get("changes") or []:
            k = str(ch.get("k") or "")
            if "/" not in k or k.split("/", 1)[0] not in DOMAINS:
                acks.append({"k": k, "ok": False, "error": "unknown domain"})
                continue
            dom = k.split("/", 1)[0]
            if dom not in why_not:
                why_not[dom] = available(ident, dom)
            if why_not[dom]:
                acks.append({"k": k, "ok": False, "error": why_not[dom]})
                continue
            u = float(ch.get("u") or 0) + offset
            deleted = bool(ch.get("del"))
            data = ch.get("data")
            if not deleted and isinstance(data, dict) and data.get("_blob") \
                    and not blob_file(ident, data["_blob"]):
                acks.append({"k": k, "ok": False, "error": "blob missing"})
                continue
            e = recs.get(k)
            if e and e.get("h") == (ch.get("h") or "") and bool(e.get("del")) == deleted:
                acks.append({"k": k, "ok": True})
                continue
            if e and float(e.get("u") or 0) >= u:  # ties go to the farm (§9.1)
                acks.append({"k": k, "ok": False, "conflict": True})
                forced.add(k)
                continue
            if e and not e.get("del") and k in snap:
                lost.append(_lost(k, snap[k], "farm", f"newer from {device}"))
            to_apply.append((k, None if deleted else ch.get("data"), u))
            pushed_h[k] = ch.get("h") or ""
            acks.append({"k": k, "ok": True})
        if to_apply:
            apply(ident, to_apply)
            snap = snapshot(ident)
            failed, refused = set(), set()
            for k, data, u in to_apply:
                r = snap.get(k)
                stored = bool(r and not r["del"])
                if data is not None and not stored:
                    failed.add(k)  # this side could not store it: not a delete
                    continue
                if getattr(DOMAINS[k.split("/", 1)[0]], "may_refuse", False) and \
                        (data is None and stored or
                         data is not None and r["h"] != pushed_h.get(k)):
                    refused.add(k)  # read-only here: the farm copy stands
                    continue
                recs[k] = {"h": r["h"] if r and not r["del"] else "",
                           "u": u, "del": not r or r["del"], "rev": bump(),
                           "src": device}
            for a in acks:
                if a["k"] in failed:
                    a.update(ok=False, error="not stored")
                elif a["k"] in refused:
                    a.update(ok=False, conflict=True)
                    forced.add(a["k"])
            if refused:
                lost = [x for x in lost if x["key"] not in refused]
        save_conflicts(ident, lost)

        # pull page
        ordered = sorted(((e["rev"], k) for k, e in recs.items()
                          if e.get("rev", 0) > cursor or k in forced))
        out, size, last = [], 0, cursor
        more = False
        for rev, k in ordered:
            e = recs[k]
            r = snap.get(k) or {}
            item = {"k": k, "u": float(e["u"]) - offset, "h": e.get("h", ""),
                    "del": bool(e.get("del")),
                    "data": None if e.get("del") else _resolve(r.get("data"))}
            blob = len(json.dumps(item, default=str))
            if out and (len(out) >= PAGE_ITEMS or size + blob > PAGE_BYTES):
                more = True
                break
            out.append(item)
            size += blob
            if rev > cursor:
                last = max(last, rev)
        save_index(ident.owner, idx)
    return {"acks": acks, "pull": out, "cursor": last, "more": more,
            "now": time.time(), "farm": device_id()}


# --------------------------------------------------------------------------
# Client side

def outbox(ident, idx: dict | None = None) -> list:
    idx = idx or load_index(ident.owner)
    recs = idx["records"]
    out = []
    for k, r in snapshot(ident).items():
        e = recs.get(k)
        if r["del"]:
            if e and not e.get("del"):
                out.append({"k": k, "u": r["u"], "h": "", "del": True, "data": None})
        elif not e or e.get("h") != r["h"]:
            out.append({"k": k, "u": r["u"], "h": r["h"], "del": False,
                        "data": _resolve(r["data"])})
    return sorted(out, key=lambda c: c["u"])


def _pages(changes: list):
    page, size = [], 0
    for ch in changes:
        blob = len(json.dumps(ch, default=str))
        if page and (len(page) >= PAGE_ITEMS or size + blob > PAGE_BYTES):
            yield page
            page, size = [], 0
        page.append(ch)
        size += blob
    yield page


def _push_blobs(ident, page, blobs) -> None:
    for ch in page:
        sha = (ch.get("data") or {}).get("_blob") if isinstance(ch.get("data"), dict) else ""
        if sha and blobs is not None and not blobs.has(sha):
            path = blob_file(ident, sha)
            if path:
                blobs.put(sha, path)


def _pull_blobs(ident, items, blobs) -> None:
    for p in items:
        data = p.get("data")
        sha = data.get("_blob") if isinstance(data, dict) else ""
        if sha and not p.get("del") and not blob_file(ident, sha):
            if blobs is None:
                raise RuntimeError("blob transport unavailable")
            stage_blob(ident, sha, blobs.get(sha))


def run_client(ident, post, max_rounds: int = 1000, blobs=None) -> dict:
    """One full sync: push the outbox in pages, pull until caught up.

    ``post(body) -> dict`` sends one round to the farm (raises when offline;
    the index is only advanced for what the farm acknowledged). ``blobs``
    moves attachment bytes: ``has(sha)``, ``put(sha, path)``, ``get(sha)``
    (an iterable of byte chunks)."""
    stats = {"pushed": 0, "pulled": 0, "conflicts": 0, "rounds": 0}
    with owner_lock(ident.owner):
        idx = load_index(ident.owner)
        recs = idx["records"]
        pending = outbox(ident, idx)
        pages = list(_pages(pending)) if pending else [[]]
        rounds = 0
        while rounds < max_rounds:
            page = pages.pop(0) if pages else []
            _push_blobs(ident, page, blobs)
            sent = {c["k"]: c for c in page}
            resp = post({"device": device_id(), "cursor": idx.get("cursor", 0),
                         "now": time.time(), "changes": page})
            rounds += 1
            lost, conflicted = [], set()
            for a in resp.get("acks") or []:
                c = sent.get(a.get("k"))
                if not c:
                    continue
                if a.get("ok"):
                    recs[c["k"]] = {"h": c["h"], "u": c["u"], "del": c["del"]}
                    stats["pushed"] += 1
                elif a.get("conflict"):
                    lost.append(_lost(c["k"], c, "local", "farm copy is newer"))
                    conflicted.add(c["k"])
                elif a.get("error"):
                    stats.setdefault("waiting", {})[c["k"].split("/", 1)[0]] = a["error"]
            pulled = resp.get("pull") or []
            if pulled:
                local = snapshot(ident)
                to_apply = []
                for p in pulled:
                    k = p["k"]
                    e = recs.get(k) or {}
                    if k not in conflicted and e.get("h", None) == p.get("h") \
                            and bool(e.get("del")) == bool(p.get("del")):
                        continue  # (a refused push must still be reset)
                    mine = local.get(k)
                    dirty = mine and (mine["h"] != e.get("h") or
                                      bool(mine["del"]) != bool(e.get("del")))
                    if dirty and k not in sent and float(mine["u"]) > float(p["u"]):
                        continue  # local is newer and goes up next round
                    if mine and not mine["del"] and mine["h"] != p.get("h") and dirty \
                            and k not in sent:
                        lost.append(_lost(k, mine, "local", "farm copy is newer"))
                    if p.get("del") and (not mine or mine["del"]):
                        recs[k] = {"h": "", "u": p["u"], "del": True}
                        continue
                    to_apply.append((k, None if p.get("del") else p.get("data"),
                                     p["u"]))
                if to_apply:
                    _pull_blobs(ident, [{"data": d, "del": d is None}
                                        for _k, d, _u in to_apply], blobs)
                    apply(ident, to_apply)
                    after = snapshot(ident)
                    for k, d, u in to_apply:
                        r = after.get(k)
                        if d is not None and (not r or r["del"]):
                            stats["unstored"] = stats.get("unstored", 0) + 1
                            continue  # could not store here; never a delete
                        recs[k] = {"h": r["h"] if r and not r["del"] else "",
                                   "u": u, "del": not r or r["del"]}
                    stats["pulled"] += len(to_apply)
            if lost:
                save_conflicts(ident, lost)
                stats["conflicts"] += len(lost)
            idx["cursor"] = resp.get("cursor", idx.get("cursor", 0))
            idx["farm"] = resp.get("farm", "")
            save_index(ident.owner, idx)
            if not pages and not resp.get("more"):
                break
    stats["rounds"] = rounds
    return stats
