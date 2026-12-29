"""Always Loaded: serve-group rules, never-evict run plan, key re-check, gate."""
import asyncio
import time
from datetime import datetime

import pytest
from fastapi import HTTPException

import always_loaded as AL
from routes import always_loaded as R

GROUPS = {
    "aibox1-only": {"swap": True, "exclusive": False, "persistent": False,
                    "members": ["big-a", "big-b"]},
    "aibox2": {"swap": False, "exclusive": False, "persistent": True,
               "members": ["embed", "small"]},
    "solo": {"swap": True, "exclusive": True, "persistent": False,
             "members": ["hog"]},
    "other": {"swap": True, "exclusive": False, "persistent": False,
              "members": ["side"]},
}


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(AL, "STORE", str(tmp_path / "always_loaded.json"))
    monkeypatch.setattr(AL, "serve_groups", lambda: GROUPS)
    monkeypatch.setattr(AL, "deployments", lambda: {
        m for g in GROUPS.values() for m in g["members"]})
    import secrets_vault
    monkeypatch.setattr(secrets_vault, "encrypt_value", lambda v: "enc:" + v[::-1])
    monkeypatch.setattr(secrets_vault, "decrypt_value",
                        lambda t: t[4:][::-1] if t.startswith("enc:") else "")
    AL._RUNNING.clear()


# ---------------- serve-group conflicts ----------------
def test_two_members_of_take_turns_group_conflict():
    c = AL.conflicts(["big-a", "big-b"], GROUPS)
    assert len(c) == 1 and "takes turns" in c[0]


def test_co_serve_group_members_are_fine():
    assert AL.conflicts(["embed", "small", "big-a"], GROUPS) == []


def test_exclusive_member_with_other_groups_conflicts_but_not_persistent():
    c = AL.conflicts(["hog", "side"], GROUPS)
    assert any("exclusive" in x and "side" in x for x in c)
    # persistent groups can't be unloaded by an exclusive group
    assert AL.conflicts(["hog", "embed"], GROUPS) == []


# ---------------- run plan never evicts ----------------
def test_plan_skips_loaded_and_never_unloads():
    steps = AL.plan(["embed", "big-a", "hog"], {"embed", "big-b"}, GROUPS)
    by = {s["model"]: s for s in steps}
    assert by["embed"]["reason"] == "already loaded"
    assert by["big-a"]["action"] == "skip" and "big-b" in by["big-a"]["reason"]
    # hog is exclusive: would clear big-b (non-persistent), never embed
    assert by["hog"]["action"] == "skip" and "big-b" in by["hog"]["reason"]
    assert "embed" not in by["hog"]["reason"]


def test_plan_loads_when_free():
    steps = AL.plan(["big-a", "embed"], set(), GROUPS)
    assert [s["action"] for s in steps] == ["load", "load"]


# ---------------- schedule ----------------
def test_cron_and_next_run_default_2am_every_day():
    job = {"hour": 2, "minute": 0, "days": []}
    assert AL.cron_of(job) == "0 2 * * *"
    nxt = datetime.fromtimestamp(AL.next_run(job))
    assert (nxt.hour, nxt.minute) == (2, 0)


def test_cron_days_subset():
    assert AL.cron_of({"hour": 3, "minute": 30, "days": [1, 3, 5]}) == "30 3 * * 1,3,5"
    assert AL.cron_of({"hour": 3, "minute": 30, "days": list(range(7))}) == "30 3 * * *"


# ---------------- save / storage ----------------
def test_save_validates_and_encrypts_key(tmp_path):
    with pytest.raises(ValueError):
        AL.save_job({"models": []}, "k1", "admin")
    with pytest.raises(ValueError, match="takes turns"):
        AL.save_job({"models": ["big-a", "big-b"]}, "k1", "admin")
    with pytest.raises(ValueError, match="access key"):
        AL.save_job({"models": ["big-a"]}, "", "admin")
    job = AL.save_job({"models": ["big-a", "embed"], "name": "night"}, "sk-secret", "admin")
    raw = open(AL.STORE).read()
    assert "sk-secret" not in raw and job["key_enc"]
    assert "key_enc" not in AL.public(job) and AL.public(job)["key_set"]
    assert job["next_run"] > time.time()
    assert AL.delete_job(job["id"]) and AL.list_jobs() == []


# ---------------- run ----------------
def test_run_refuses_when_key_no_longer_unrestricted_admin(monkeypatch):
    import access
    job = AL.save_job({"models": ["big-a"]}, "sk-1", "admin")
    monkeypatch.setattr(access, "key_record",
                        lambda t: {"admin": True, "unrestricted": False})
    called = []
    import routes.swap as S
    monkeypatch.setattr(S, "warm_through_gateway", lambda *a: called.append(a))
    out = AL.run_job(job["id"])
    assert not out["ok"] and "unrestricted admin" in out["error"] and not called


def test_run_loads_only_free_models_with_saved_key(monkeypatch):
    import access
    import routes.swap as S
    job = AL.save_job({"models": ["embed", "big-a", "side"]}, "sk-1", "admin")
    monkeypatch.setattr(access, "key_record",
                        lambda t: {"admin": True, "unrestricted": True} if t == "sk-1" else None)
    state = {"loaded": {"embed", "big-b"}}
    monkeypatch.setattr(AL, "loaded_models", lambda: set(state["loaded"]))
    calls = []

    def warm(mid, headers):
        calls.append((mid, headers["Authorization"]))
        state["loaded"].add(mid)
    monkeypatch.setattr(S, "warm_through_gateway", warm)
    out = AL.run_job(job["id"], "manual")
    st = {r["model"]: r["status"] for r in out["results"]}
    assert st == {"embed": "skipped", "big-a": "skipped", "side": "loaded"}
    assert calls == [("side", "Bearer sk-1")]
    saved = AL.get_job(job["id"])
    assert saved["last_status"] == "ok" and saved["last_trigger"] == "manual"


def test_tick_skips_long_missed_runs(monkeypatch):
    job = AL.save_job({"models": ["big-a"]}, "sk-1", "admin")
    AL._set(job["id"], next_run=time.time() - 3 * 3600)
    ran = []
    monkeypatch.setattr(AL, "run_job", lambda *a: ran.append(a))
    asyncio.run(AL._tick())
    assert ran == [] and AL.get_job(job["id"])["next_run"] > time.time()


# ---------------- gate ----------------
def test_routes_hidden_from_everyone_but_unrestricted_admins(monkeypatch):
    import access
    monkeypatch.setattr(access, "admin_sees_everything", lambda: False)
    with pytest.raises(HTTPException) as e:
        R._require_unrestricted_admin()
    assert e.value.status_code == 404
    monkeypatch.setattr(access, "admin_sees_everything", lambda: True)
    R._require_unrestricted_admin()


def test_auth_me_reports_unrestricted_admin_flag():
    src = open("src/routes/auth.py", encoding="utf-8").read()
    assert '"unrestricted_admin": bool(access.admin_sees_everything())' in src


def test_time_zone_makes_2am_local_not_server_time():
    from zoneinfo import ZoneInfo
    job = {"hour": 2, "minute": 0, "days": [], "tz": "America/Chicago"}
    nxt = datetime.fromtimestamp(AL.next_run(job), ZoneInfo("America/Chicago"))
    assert (nxt.hour, nxt.minute) == (2, 0)
    with pytest.raises(ValueError):
        AL.valid_tz("Mars/Olympus")


def test_queues_parallel_per_box_sequential_within():
    boxes = {"big-a": {"aibox1"}, "dad": {"aibox3"}, "embed": {"Aibox2"},
             "small": {"Aibox2"}, "laya": {"HP"}, "nomic": {"jetson"}}
    q = AL.load_queues(["big-a", "dad", "small", "embed", "laya", "nomic"],
                       GROUPS, machines=lambda m: boxes[m])
    assert sorted(map(tuple, q)) == sorted([("big-a",), ("dad",), ("small", "embed"),
                                            ("laya",), ("nomic",)])


def test_queues_merge_serve_group_across_boxes():
    boxes = {"big-a": {"aibox1"}, "big-b": {"aibox3"}}
    q = AL.load_queues(["big-a", "big-b"], GROUPS, machines=lambda m: boxes[m])
    assert q == [["big-a", "big-b"]]   # same take-turns group: one queue


def test_run_loads_queues_in_parallel(monkeypatch):
    import threading, access
    import routes.swap as S
    job = AL.save_job({"models": ["big-a", "side"]}, "sk-1", "admin")
    monkeypatch.setattr(access, "key_record", lambda t: {"admin": True, "unrestricted": True})
    monkeypatch.setattr(AL, "loaded_models", lambda: set())
    monkeypatch.setattr(AL, "machines_of", lambda m: {"big-a": {"b1"}, "side": {"b2"}}[m])
    barrier = threading.Barrier(2, timeout=5)
    monkeypatch.setattr(S, "warm_through_gateway", lambda m, h: barrier.wait())
    out = AL.run_job(job["id"])
    assert [r["status"] for r in out["results"]] == ["loaded", "loaded"]


# ---------------- renames / deletes ----------------
def test_remap_rename_delete_and_removed_variant():
    ids = ["a", "a--x", "a--y", "b", "b--x"]
    assert AL._remap(ids, "a", "a2", {"x", "y"}) == ["a2", "a2--x", "a2--y", "b", "b--x"]
    assert AL._remap(ids, "a", "a", {"x"}) == ["a", "a--x", "b", "b--x"]      # y removed
    assert AL._remap(ids, "a", None) == ["b", "b--x"]                          # deleted
    assert AL._remap(ids, "a", "a", None) == ids                               # labels unknown: untouched


def test_model_changed_updates_jobs_and_serve_groups(monkeypatch):
    import config_loader as cfg
    groups = [{"name": "g1", "members": ["a", "a--x", "c"]}, {"name": "g2", "members": ["c"]}]
    updates = {}
    monkeypatch.setattr(cfg.swap_groups, "all", lambda: groups)
    monkeypatch.setattr(cfg.swap_groups, "update", lambda n, u: updates.__setitem__(n, u))
    monkeypatch.setattr(AL, "conflicts", lambda models, groups=None: [])
    j1 = AL.save_job({"models": ["a", "c"]}, "sk", "admin")
    j2 = AL.save_job({"models": ["a--x"]}, "sk", "admin")
    rep = AL.model_changed("a", "a2", {"x"})
    assert AL.get_job(j1["id"])["models"] == ["a2", "c"]
    assert AL.get_job(j2["id"])["models"] == ["a2--x"]
    assert updates == {"g1": {"members": ["a2", "a2--x", "c"]}}
    AL.model_changed("a2", None)
    assert AL.get_job(j1["id"])["models"] == ["c"]
    gone = AL.get_job(j2["id"])
    assert gone["models"] == [] and gone["enabled"] is False
    assert set(rep["jobs"]) and rep["groups"] == ["g1"]


def test_run_skips_models_that_no_longer_exist(monkeypatch):
    import access
    import routes.swap as S
    job = AL.save_job({"models": ["side"]}, "sk-1", "admin")
    AL._set(job["id"], models=["side", "ghost"])
    monkeypatch.setattr(access, "key_record", lambda t: {"admin": True, "unrestricted": True})
    monkeypatch.setattr(AL, "loaded_models", lambda: set())
    monkeypatch.setattr(AL, "deployments", lambda: {"side"})
    monkeypatch.setattr(S, "warm_through_gateway", lambda m, h: None)
    out = AL.run_job(job["id"])
    st = {r["model"]: (r["status"], r.get("reason", "")) for r in out["results"]}
    assert st["side"][0] == "loaded" and st["ghost"][0] == "skipped"
    assert "no longer exists" in st["ghost"][1]
