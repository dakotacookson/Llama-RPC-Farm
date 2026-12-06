"""Sync domains for the optional memory stores (spec §9, memory addendum).

* ``notes``: the user's Obsidian memory folder, ``<vault>/Memory/<owner>/``
  (notes the Harness saves and anything the user puts there). Daily
  episode mirrors (``YYYY-MM-DD.md`` at the folder top) are derived from the
  brain, which already syncs, and are regenerated on each side instead.
* ``rag``: Qdrant document collections, as documents (text + chunking) from
  the ``rag_docs`` registry. Vectors never travel: each side re-embeds with
  its own model (memory_reindex), so a laptop's MiniLM and a farm's
  embedding server can both serve the same documents.

Both follow the engine's rules: write-time timestamps, newest wins, the
loser kept as a conflict copy.
"""
from __future__ import annotations

import json
import os
import re
import time

import sync_core

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
_MIRROR = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
NOTE_EXT = (".md", ".markdown", ".txt", ".canvas")
NOTE_MAX = 2_000_000
_TOMB_KEEP = 90 * 86400


def _safe(value) -> str:
    return _SAFE.sub("-", str(value or "")).strip("-_")[:100] or "user"


def _standalone() -> bool:
    try:
        import standalone
        return standalone.enabled()
    except Exception:  # noqa: BLE001
        return False


def notes_vault(create: bool = False) -> str:
    """The Obsidian vault on this side. A standalone profile always has one
    (created on first use); a farm uses its configured vault and never
    creates it (an unmounted network vault must not be replaced)."""
    try:
        from farm_addons import obsidian
        v = str(obsidian.settings().get("vault_dir") or "").strip()
    except Exception:  # noqa: BLE001
        v = ""
    if v and create and _standalone():
        os.makedirs(v, exist_ok=True)
    return v if v and os.path.isdir(v) else ""


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def _valid_rel(rel: str) -> bool:
    parts = str(rel or "").split("/")
    return (bool(rel) and "\\" not in rel and not rel.startswith("/")
            and all(p and p not in (".", "..") and not p.startswith(".")
                    for p in parts)
            and rel.lower().endswith(NOTE_EXT)
            and not (len(parts) == 1 and _MIRROR.match(parts[0])))


class NotesDomain:
    name = "notes"

    def _root(self, ident, create=False) -> str:
        vault = notes_vault(create)
        return os.path.join(vault, "Memory", _safe(ident.owner)) if vault else ""

    def unavailable(self, ident) -> str:
        return "" if notes_vault(create=True) else \
            "no Obsidian vault is configured on the farm"

    def _state_path(self, ident) -> str:
        return sync_core._index_path("notes." + ident.owner)

    def _load(self, ident) -> dict:
        try:
            with open(self._state_path(ident), encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                st.setdefault("seen", {})
                st.setdefault("del", {})
                return st
        except (OSError, ValueError):
            pass
        return {"seen": {}, "del": {}}

    def _save(self, ident, st: dict) -> None:
        p = self._state_path(ident)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(st, f, separators=(",", ":"))
        os.replace(p + ".tmp", p)

    def snapshot(self, ident):
        vault = notes_vault()
        if not vault:  # absent or unmounted: report nothing, delete nothing
            return {}, {}
        root = os.path.join(vault, "Memory", _safe(ident.owner))
        st = self._load(ident)
        seen, dead = st["seen"], st["del"]
        recs, now, changed = {}, time.time(), False
        if os.path.isdir(root):
            for dirpath, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for fn in files:
                    path = os.path.join(dirpath, fn)
                    rel = os.path.relpath(path, root).replace(os.sep, "/")
                    if not _valid_rel(rel):
                        continue
                    try:
                        stt = os.stat(path)
                    except OSError:
                        continue
                    if stt.st_size > NOTE_MAX:
                        continue
                    c = seen.get(rel)
                    if c and c[0] == stt.st_mtime and c[1] == stt.st_size:
                        h = c[2]
                    else:
                        h = sync_core._hash({"text": _read(path)})
                        seen[rel] = [stt.st_mtime, stt.st_size, h]
                        changed = True
                    recs[rel] = (stt.st_mtime, (lambda p=path: {"text": _read(p)}), h)
        for rel in [r for r in seen if r not in recs]:
            seen.pop(rel)
            dead[rel] = now
            changed = True
        for rel in [r for r in dead if r in recs
                    or float(dead[r]) < now - _TOMB_KEEP]:
            dead.pop(rel)
            changed = True
        if changed:
            self._save(ident, st)
        return recs, dict(dead)

    def apply_many(self, ident, items):
        root = self._root(ident, create=True)
        if not root:
            return
        st = self._load(ident)
        for rel, data, u in items:
            if not _valid_rel(rel):
                continue
            path = os.path.join(root, *rel.split("/"))
            if data is None:
                try:
                    os.remove(path)
                except OSError:
                    pass
                st["seen"].pop(rel, None)
                st["del"][rel] = u
                continue
            text = str((data or {}).get("text") or "")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".sync-tmp", "w", encoding="utf-8", newline="") as f:
                f.write(text)
            os.replace(path + ".sync-tmp", path)
            os.utime(path, (u, u))
            stt = os.stat(path)
            st["seen"][rel] = [stt.st_mtime, stt.st_size,
                               sync_core._hash({"text": _read(path)})]
            st["del"].pop(rel, None)
        self._save(ident, st)


# --------------------------------------------------------------------------
# Qdrant documents

_DERIVED = ("-assistant-farm",)


def _rag():
    from farm_addons import rag_docs
    return rag_docs


def _derived(name: str) -> bool:
    if name.endswith(_DERIVED):
        return True  # brain index: rebuilt from synced memory records
    try:  # code indexes: built from a local checkout, not synced
        from farm_addons import memory_code
        st = memory_code._load()
        for v in (st.values() if isinstance(st, dict) else []):
            if isinstance(v, dict) and v.get("collection") == name:
                return True
    except Exception:  # noqa: BLE001
        pass
    return name.startswith("code-")


def _doc_hash(meta: dict) -> str:
    return sync_core._hash({k: meta.get(k) for k in (
        "title", "source", "content_hash", "chunk_size", "overlap")})


class RagDomain:
    name = "rag"
    may_refuse = True  # shared farm collections are read-only for non-admins

    def _visible(self, ident) -> list:
        """[(local name, wire)] this identity syncs."""
        rd = _rag()
        if _standalone():
            return [(c["name"], c["wire"]) for c in rd.colls()
                    if not _derived(c["name"])]
        out = [(c["name"], c["wire"]) for c in rd.colls()
               if c["owner"] == ident.owner]
        personal_any = {c["name"] for c in rd.colls() if c["owner"]}
        try:
            from farm_addons import qdrant
            live = qdrant.collections()
        except Exception:  # noqa: BLE001
            live = []
        known = {c["name"] for c in rd.colls() if not c["owner"]}
        for name in sorted(set(live) | known):
            if name in personal_any or _derived(name):
                continue
            if ident.qallow is not None and name not in ident.qallow:
                continue
            if name in live and name not in known:
                rd.ensure_coll(name, wire=name, owner="", backfilled=False)
            if name in live:
                try:
                    rd.backfill(name)
                except Exception:  # noqa: BLE001
                    pass
            out.append((name, name))
        return out

    def snapshot(self, ident):
        rd = _rag()
        recs, tombs = {}, {}
        for name, wire in self._visible(ident):
            for r in rd.rows(name):
                rid = f"{wire}/{r['doc_id']}"
                if r["deleted"]:
                    tombs[rid] = float(r["updated"])
                    continue
                meta = dict(r)

                def load(n=name, m=meta):
                    return {"title": m["title"], "source": m["source"],
                            "content_hash": m["content_hash"],
                            "chunk_size": m["chunk_size"],
                            "overlap": m["overlap"],
                            "text": rd.text_of(n, m["doc_id"])}
                recs[rid] = (float(r["updated"]), load, _doc_hash(meta))
        return recs, tombs

    def _local(self, ident, wire: str) -> str:
        """Local collection for a wire name, created on first use; '' when
        this identity may not write it."""
        rd = _rag()
        from farm_addons import ingest
        for c in rd.colls():
            if c["wire"] != wire:
                continue
            if _standalone() or not wire.startswith("~") or c["owner"] == ident.owner:
                return c["name"]
        base = wire[1:] if wire.startswith("~") else wire
        if _standalone():
            taken = {c["name"] for c in rd.colls()}
            name = base if base not in taken else (
                ("farm-" + base) if not wire.startswith("~") else base + "-mine")
            owner = ""
        elif wire.startswith("~"):
            name = (_safe(ident.login or ident.owner) + "-" + base)[:128]
            if rd.coll(name):  # someone else's
                return ""
            owner = ident.owner
        else:  # a shared farm collection: only admins write those
            if not ident.admin:
                return ""
            name, owner = base, ""
        try:
            ingest._valid_name(name)
        except ValueError:
            return ""
        rd.ensure_coll(name, wire=wire, owner=owner)
        return name

    def apply_many(self, ident, items):
        rd = _rag()
        for rid, data, u in items:
            wire, _, doc_id = rid.partition("/")
            if not wire or not doc_id:
                continue
            if not _standalone() and not wire.startswith("~") and not ident.admin:
                continue  # read-only shared collection for this user
            name = self._local(ident, wire)
            if not name:
                continue
            if data is None:
                rd.delete(name, doc_id, u)
            else:
                rd.put(name, doc_id, data, u)


def domains():
    return [NotesDomain(), RagDomain()]
