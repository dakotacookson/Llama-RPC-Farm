"""Per-owner locks for the small JSON stores (budget, decisions, learning,
chief, memory extraction).

Each of those loads a user's file, changes it and writes it back. Without a
lock, two at once (concurrent chats recording spend, agents asking
decisions, a background sweep) both read the old file and the later write
silently drops the earlier change: budget limits under-count, answered
decisions come back. Locks are per store and per owner, so one user's slow
extraction never blocks another user, and re-entrant, so a locked function
may call another one in the same store.
"""
from __future__ import annotations

import functools
import threading

_GUARD = threading.Lock()
_LOCKS: dict = {}


def lock_for(store: str, owner) -> threading.RLock:
    k = (store, str(owner or ""))
    with _GUARD:
        lk = _LOCKS.get(k)
        if lk is None:
            lk = _LOCKS[k] = threading.RLock()
        return lk


def by_owner(store: str):
    """Decorator: hold the (store, owner) lock for the whole call. The owner
    is the first positional argument (or owner=...)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            owner = args[0] if args else kwargs.get("owner")
            with lock_for(store, owner):
                return fn(*args, **kwargs)
        return wrapper
    return deco
