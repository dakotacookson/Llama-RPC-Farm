"""In-memory Qdrant activity tracker for the memory visualizer.

The :8090/:8199 Qdrant proxy records which collections/point ids a request
touched. The visualiser polls ``recent()`` and highlights those points so
you can see what memory is actively being read.
"""
import threading
import time

_LOCK = threading.Lock()
_EVENTS = []          # (ts, collection, ids tuple, op)
_MAX = 2000
_WINDOW = 30.0        # seconds activity stays "hot"
_DATA_REV = 0


def bump_data():
    global _DATA_REV
    with _LOCK:
        _DATA_REV += 1


def data_rev():
    return _DATA_REV


def record(collection: str, ids, op: str = ""):
    now = time.time()
    try:
        ids = tuple(ids or [])
    except Exception:
        ids = ()
    with _LOCK:
        _EVENTS.append((now, str(collection or ""), ids, str(op or "")))
        if len(_EVENTS) > _MAX:
            del _EVENTS[:len(_EVENTS) - _MAX]


def recent(window: float = _WINDOW, allow=None, allow_obsidian=None):
    now = time.time()
    ids, colls, max_ts = set(), set(), 0.0
    with _LOCK:
        evs = [e for e in _EVENTS if now - e[0] <= window]
    for _ts, coll, ev_ids, _op in evs:
        if _ts > max_ts:
            max_ts = _ts
        if coll.startswith("obsidian:"):
            if allow_obsidian is not None and not allow_obsidian:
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
            "collections": list(colls), "data_rev": _DATA_REV}
