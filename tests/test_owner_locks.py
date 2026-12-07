"""Concurrent load..modify..save on the per-user JSON stores never loses an
update (budget spend, decisions, ...)."""
import threading

import assistant_budget
import owner_locks


def _hammer(threads=16, calls=10):
    def run():
        for _ in range(calls):
            assistant_budget.record("dana", prompt=1, completion=1)
    ts = [threading.Thread(target=run) for _ in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    day = assistant_budget._day()
    return assistant_budget._load("dana")["days"][day]["calls"]


def test_concurrent_budget_records_all_count():
    assert _hammer() == 160


def test_lock_is_per_owner_and_reentrant():
    a, b = owner_locks.lock_for("x", "u1"), owner_locks.lock_for("x", "u2")
    assert a is owner_locks.lock_for("x", "u1") and a is not b
    with a:
        with a:  # re-entrant
            assert b.acquire(blocking=False), "another user's lock is free"
            b.release()


def test_concurrent_vault_writes_keep_every_key(tmp_path, monkeypatch):
    """Logins (sessions) and saved keys rewrite the same .env at once."""
    import secrets_vault as V
    monkeypatch.setattr(V, "ENV_PATH", str(tmp_path / ".env"))
    def run(i):
        for j in range(10):
            V.set_env_value(f"T_{i}_{j}", "x")
    ts = [threading.Thread(target=run, args=(i,)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    keys = {l.split("=", 1)[0] for l in open(V.ENV_PATH) if "=" in l}
    for i in range(12):
        for j in range(10):
            monkeypatch.delenv(f"T_{i}_{j}", raising=False)
    assert len([k for k in keys if k.startswith("T_")]) == 120
