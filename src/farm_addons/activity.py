"""Qdrant/Obsidian activity tracker for the memory visualizer.

The proxy and the indexing worker can run in different processes, so the
hot window is kept in an append-only JSONL file (plus a small in-memory
fallback). ``recent()`` reads only the tail; the 30s window is small.
"""
import json
import os
import threading
import time

_LOCK = threading.Lock()
_EVENTS = []          # fallback only (ts, collection, ids tuple, op)
_MAX = 2000
_WINDOW = 30.0
_DATA_REV = 0
_DIR = os.path.expanduser("~/.llama-rpc-farm")
_PATH = os.path.join(_DIR, "activity.jsonl")
_REV_PATH = os.path.join(_DIR, "activity.rev")
_TAIL = 256 * 1024


def _ensure_dir():
    try:
        os.makedirs(_DIR, exist_ok=True)
    except OSError:
        pass


def bump_data():
    global _DATA_REV
    try:
        _ensure_dir()
        with open(_REV_PATH, "a+", encoding="utf-8") as f:
            try:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)
            except Exception:
                pass
            f.seek(0)
            n = int((f.read() or "0").strip() or 0) + 1
            f.seek(0)
            f.truncate()
            f.write(str(n))
            f.flush()
            try:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_UN)
            except Exception:
                pass
        return
    except Exception:
        with _LOCK:
            _DATA_REV += 1


def data_rev():
    try:
        with open(_REV_PATH, encoding="utf-8") as f:
            return int((f.read() or "0").strip() or 0)
    except Exception:
        return _DATA_REV


def record(collection: str, ids, op: str = ""):
    now = time.time()
    try:
        ids = tuple(str(i) for i in (ids or []))
    except Exception:
        ids = ()
    item = (now, str(collection or ""), ids, str(op or ""))
    try:
        _ensure_dir()
        line = json.dumps({"ts": now, "collection": item[1],
                           "ids": list(ids), "op": item[3]}) + "\n"
        fd = os.open(_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND |
                     getattr(os, "O_CLOEXEC", 0), 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:
        with _LOCK:
            _EVENTS.append(item)
            if len(_EVENTS) > _MAX:
                del _EVENTS[:len(_EVENTS) - _MAX]


def _tail_events(now):
    out = []
    try:
        size = os.path.getsize(_PATH)
        with open(_PATH, "rb") as f:
            if size > _TAIL:
                f.seek(size - _TAIL)
                f.readline()  # drop partial line
            for raw in f:
                try:
                    e = json.loads(raw.decode("utf-8"))
                except Exception:
                    continue
                ts = float(e.get("ts") or 0)
                if now - ts <= _WINDOW:
                    out.append((ts, str(e.get("collection") or ""),
                                tuple(e.get("ids") or []),
                                str(e.get("op") or "")))
    except Exception:
        pass
    return out


def recent(window: float = _WINDOW, allow=None, allow_obsidian=None):
    now = time.time()
    with _LOCK:
        evs = [e for e in _EVENTS if now - e[0] <= window]
    evs.extend(_tail_events(now))
    ids, colls, max_ts = set(), set(), 0.0
    for ts, coll, ev_ids, _op in evs:
        if ts > max_ts:
            max_ts = ts
        if coll.startswith("obsidian:"):
            # allow_obsidian: None = every note, else the caller's own vault
            # space ("People/<person>"); notes outside it are dropped.
            if allow_obsidian is not None:
                pre = str(allow_obsidian or "").rstrip("/")
                if not pre:
                    continue
                ev_ids = [i for i in ev_ids
                          if str(i).startswith(pre + "/")]
                if not ev_ids:
                    continue
                for i in ev_ids:
                    ids.add(str(i))
                continue
        else:
            if allow is not None and coll and coll not in allow:
                continue
        if coll and not ev_ids:
            colls.add(coll)
        for i in ev_ids:
            ids.add(str(i))
    return {"now": int(now * 1000), "last": int(max_ts * 1000),
            "window": window, "ids": list(ids),
            "collections": list(colls), "data_rev": data_rev()}


def reset():
    global _DATA_REV
    with _LOCK:
        _EVENTS.clear()
        _DATA_REV = 0
    for path in (_PATH, _REV_PATH):
        try:
            os.remove(path)
        except OSError:
            pass
