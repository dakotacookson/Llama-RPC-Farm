"""Phase 9 of SPEC-COMPANION-STANDALONE-MODE-001: boards, agents and
automations never double-run because of sync (one device runs each job or
card; scheduled runs carry idempotency keys; replayed rounds are no-ops)."""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import sync_core  # noqa: E402
from test_sync import env as _env  # noqa: E402,F401

env = _env


@pytest.fixture
def two(env, monkeypatch):
    """env + a device id per side ("local-test" on the laptop, "farm")."""
    A, farm, local, post, net = env
    dev = {"id": "local-test"}
    monkeypatch.setattr(sync_core, "device_id", lambda: dev["id"])
    real_on = A.on_farm

    def on_farm(fn, *a, **k):
        dev["id"] = "farm"
        try:
            return real_on(fn, *a, **k)
        finally:
            dev["id"] = "local-test"

    def post2(body):
        dev["id"] = "farm"
        try:
            return post(body)
        finally:
            dev["id"] = "local-test"
    A.on_farm = on_farm
    return A, farm, local, post2, net


def _job(owner, **kw):
    import assistant_automation as Au
    return Au.save_job(owner, {"name": "Digest", "cron": "*/5 * * * *",
                               "target": "agent", "prompt": "go",
                               "key_enc": "x", **kw})


def test_a_synced_job_runs_only_on_the_device_that_owns_it(two, monkeypatch):
    A, farm, local, post, _ = two
    import assistant_automation as Au
    job = _job(local.owner)
    assert Au.runs_on(job) == "local-test"
    sync_core.run_client(local, post)
    ran = []
    monkeypatch.setattr(Au, "run_job", lambda j: ran.append(j["id"]))
    farm_job = A.on_farm(Au.get_job, farm.owner, job["id"])
    assert farm_job["runs_on"] == "local-test"
    A.on_farm(Au._schedule, farm_job)
    assert ran == [] and job["id"] not in Au._SCHEDULED


def test_moving_a_job_to_the_farm_changes_where_it_runs(two):
    A, farm, local, post, _ = two
    import assistant_automation as Au
    job = _job(local.owner)
    Au.save_job(local.owner, {**job, "runs_on": "farm"}, job["id"])
    assert Au.runs_on(Au.get_job(local.owner, job["id"])) == "farm"
    sync_core.run_client(local, post)
    assert A.on_farm(lambda: Au.runs_on(Au.get_job(farm.owner, job["id"]))) == "farm"


def test_a_slot_that_already_ran_is_skipped(two):
    A, farm, local, post, _ = two
    import assistant_automation as Au
    job = Au.get_job(local.owner, _job(local.owner)["id"])
    idem = Au.slot_key(job)
    assert idem.endswith(str(int(job["next_run"])))
    # the slot ran on the farm before the job moved; the runs ledger synced
    Au._record(dict(job, _idem=idem), time.time(), "ok", "done")
    c = Au._conn()
    c.execute("UPDATE jobs SET next_run=? WHERE id=?", (job["next_run"], job["id"]))
    c.commit()
    c.close()
    assert Au._slot_done(job, idem) is True
    after = Au.get_job(local.owner, job["id"])
    assert after["next_run"] > job["next_run"], "moved on to the next slot"


def test_runs_ledger_syncs_with_idempotency_keys(two):
    A, farm, local, post, _ = two
    import assistant_automation as Au
    job = Au.get_job(local.owner, _job(local.owner)["id"])
    Au._record(dict(job, _idem=Au.slot_key(job)), time.time(), "ok", "done")
    sync_core.run_client(local, post)
    rows = A.on_farm(Au.list_runs, farm.owner, job["id"])
    assert len(rows) == 1 and rows[0]["idem"] == Au.slot_key(job)


def test_replayed_rounds_do_not_duplicate_anything(two):
    A, farm, local, post, net = two
    import assistant_automation as Au
    import assistant_board as B
    _job(local.owner)
    B.ensure_board(local.owner, "b1", "Board")
    B.create_card(local.owner, "b1", "Card")
    A._save_chat(local.owner, "c1", [{"role": "user", "content": "x"}], key=local.key)
    sync_core.run_client(local, post)
    first = json.loads(json.dumps(net["rounds"][0]))
    for _ in range(3):  # a retried request after a lost response
        post(json.loads(json.dumps(first)))
    assert len(A.on_farm(Au.list_jobs, farm.owner)) == 1
    cards = A.on_farm(B.get_board, farm.owner, "b1")["cards"]
    assert len(cards) == 1
    store = A.on_farm(A._read_store, farm.owner, farm.key)
    assert [c["id"] for c in store["conversations"]] == ["c1"]


def test_farm_cards_in_progress_are_not_reset_or_dispatched_locally(two):
    A, farm, local, post, _ = two
    import assistant_board as B

    def farm_work():
        B.ensure_board(farm.owner, "fb", "Farm board")
        card = B.create_card(farm.owner, "fb", "Farm task")
        B.update_card(farm.owner, card["id"], status="ready")
        B.claim_card(farm.owner, card["id"], agent_id="farm-agent")
        ready = B.create_card(farm.owner, "fb", "Waiting on the farm")
        B.update_card(farm.owner, ready["id"], status="ready")
        return card, ready
    card, ready = A.on_farm(farm_work)
    sync_core.run_client(local, post)
    mine = B.get_card(local.owner, card["id"])
    assert mine["status"] == "in_progress" and mine["runs_on"] == "farm"
    assert mine["lease_until"] == 0, "leases are not synced"
    assert B.reclaim_stale(local.owner) == []
    assert B.resume_in_progress() == 0
    assert B.get_card(local.owner, card["id"])["status"] == "in_progress"
    assert [c["id"] for c in B.ready_cards(local.owner, "fb")] == []
    # nothing changed locally, so nothing goes back up
    assert sync_core.outbox(local) == []


def test_claiming_a_card_moves_it_to_the_claiming_device(two):
    A, farm, local, post, _ = two
    import assistant_board as B

    def farm_card():
        B.ensure_board(farm.owner, "fb", "Farm board")
        c = B.create_card(farm.owner, "fb", "Do it")
        B.update_card(farm.owner, c["id"], status="ready")
        return c
    card = A.on_farm(farm_card)
    sync_core.run_client(local, post)
    B.claim_card(local.owner, card["id"], agent_id="laptop-agent")
    assert B.get_card(local.owner, card["id"])["runs_on"] == "local-test"
    sync_core.run_client(local, post)
    got = A.on_farm(B.get_card, farm.owner, card["id"])
    assert got["status"] == "in_progress" and got["runs_on"] == "local-test"
    assert A.on_farm(B.ready_cards, farm.owner, "fb") == []
