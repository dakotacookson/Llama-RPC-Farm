"""Tune on an additional config (variant), stock and Cascade.

Pure logic: the variant job, the winner written back as overrides of the base,
a variant's own Cascade plan at launch and on save. No GPU, probe or bench runs.
"""
import pytest

import cascade_tune
import rpc_manager
import tuner

CASCADE = "/opt/c/llama-cascade-server"


def _base(**kw):
    m = {"model_id": "m", "base_path": "/x.gguf", "servers": ["box-a"], "device_order": "box-a-CUDA0",
         "llama_bin": "~/llama.cpp/build/bin/llama-server",
         "flags": {"ctx-size": 65536, "cache-type-k": "q8_0", "spec-type": "draft-mtp", "jinja": True},
         "variants": [{"label": "big", "servers": ["box-a", "box-b"],
                       "device_order": "box-a-CUDA0,box-b-CUDA0", "flags": {"ctx-size": 262144},
                       "ttl": 600}]}
    m.update(kw)
    return m


def test_variant_override_keeps_only_what_differs_and_drops_removed_flags():
    base = _base()
    tuned = {"servers": ["box-a", "box-b"], "device_order": "box-b-CUDA0,box-a-CUDA0",
             "tensor_split_mode": "fit", "fit_margin": 1024,
             "flags": {"ctx-size": 262144, "cache-type-k": "q8_0", "jinja": True, "ubatch-size": 512}}
    out = tuner.variant_override(base, tuned, base["variants"][0], tuner.STOCK_VARIANT_FIELDS)
    assert out["label"] == "big" and out["ttl"] == 600            # untouched fields stay
    assert out["device_order"] == "box-b-CUDA0,box-a-CUDA0"
    assert out["servers"] == ["box-a", "box-b"]                  # always explicit
    assert out["flags"] == {"ctx-size": 262144, "ubatch-size": 512, "spec-type": False}
    # a flag equal to the base is inherited, not copied
    same = tuner.variant_override(base, {"flags": dict(base["flags"])}, {"label": "x"}, ("flags",))
    assert same["flags"] is None


def test_variant_tune_runs_on_a_scratch_copy_and_writes_the_winner_back(monkeypatch):
    store = {"m": _base()}
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: (dict(store[mid]) if mid in store else None))
    monkeypatch.setattr(tuner.cfg, "save_model", lambda mid, d: store.__setitem__(mid, dict(d, model_id=mid)))
    monkeypatch.setattr(tuner.cfg, "delete_model", lambda mid: store.pop(mid, None))
    monkeypatch.setattr(rpc_manager, "_split_servers",
                        lambda servers, master_name=None: ({"name": "box-a"}, [{"name": "box-b"}]))
    started = {}
    monkeypatch.setattr(tuner.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.update(target=target, args=args)})())
    out = tuner.start_tune("m", port=18502, variant="big")
    job = tuner.variant_job_id("m", "big")
    assert out["job_id"] == job and out["state"] == "running" and out["title"] == "m (big)"
    scratch = store[job]
    assert scratch["servers"] == ["box-a", "box-b"] and scratch["flags"]["ctx-size"] == 262144
    assert "variants" not in scratch
    assert started["target"] is tuner._variant_tune_worker

    def fake_worker(mid, target, port, mtp):   # the stock tune: its winner lands in the scratch config
        s = store[mid]
        s["flags"] = {k: v for k, v in s["flags"].items() if k != "spec-type"}
        s["flags"]["ubatch-size"] = 512
        s["tensor_split_mode"] = "fit"
        with tuner._JOB_LOCK:
            tuner._JOBS[mid].update(winner={"tps": 30})
    monkeypatch.setattr(tuner, "_tune_worker", fake_worker)
    import swap_manager
    monkeypatch.setattr(swap_manager, "push_scripts", lambda: {"written": []})
    tuner._variant_tune_worker(*started["args"])
    v = store["m"]["variants"][0]
    assert v["label"] == "big" and v["ttl"] == 600
    assert v["flags"] == {"ctx-size": 262144, "ubatch-size": 512, "spec-type": False}
    assert v["tensor_split_mode"] == "fit"
    assert store["m"]["flags"]["spec-type"] == "draft-mtp"       # the base is untouched
    assert job not in store                                       # scratch removed
    st = tuner.job_status(job)
    assert st["state"] == "done"
    tuner._JOBS.pop(job, None)


def test_a_config_tuned_from_its_editor_hands_the_result_back_and_saves_nothing(monkeypatch):
    """Tune inside the config editor: the editor's unsaved values are tuned, the result comes back for its
    fields, and the saved model is not touched"""
    saved = _base()
    store = {"m": saved}
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: (dict(store[mid]) if mid in store else None))
    monkeypatch.setattr(tuner.cfg, "save_model", lambda mid, d: store.__setitem__(mid, dict(d, model_id=mid)))
    monkeypatch.setattr(tuner.cfg, "delete_model", lambda mid: store.pop(mid, None))
    monkeypatch.setattr(rpc_manager, "_split_servers",
                        lambda servers, master_name=None: ({"name": "box-a"}, [{"name": "box-b"}]))
    started = {}
    monkeypatch.setattr(tuner.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.update(target=target, args=args)})())
    form = _base()
    form["variants"][0]["flags"] = {"ctx-size": 131072}            # edited in the editor, not saved
    tuner.start_tune("m", port=18503, form_model=form, variant="big")
    job = tuner.variant_job_id("m", "big")
    assert store[job]["flags"]["ctx-size"] == 131072               # the editor's values are what is tuned
    assert "form_base" not in tuner.job_status(job)

    def fake_worker(mid, target, port, mtp):
        store[mid]["flags"]["ubatch-size"] = 512
        with tuner._JOB_LOCK:
            tuner._JOBS[mid].update(winner={"tps": 30})
    monkeypatch.setattr(tuner, "_tune_worker", fake_worker)
    import swap_manager
    monkeypatch.setattr(swap_manager, "push_scripts", lambda: pytest.fail("pushed an unsaved result"))
    tuner._variant_tune_worker(*started["args"])
    st = tuner.job_status(job)
    assert st["state"] == "done"
    assert st["winner"]["apply"]["flags"] == {"ctx-size": 131072, "ubatch-size": 512}
    assert st["winner"]["apply"]["label"] == "big"
    assert store["m"] == saved                                      # nothing saved
    assert job not in store
    tuner._JOBS.pop(job, None)


def test_variant_job_stays_running_until_the_winner_is_saved(monkeypatch):
    job = "m__tune_tmp_v_x"
    tuner._JOBS[job] = {"model_id": job, "state": "running", "writeback": True, "log": [],
                        "progress": {"items": {}}}
    # the stock worker's finish() on a variant job keeps it running
    import threading
    monkeypatch.setattr(tuner, "_TUNE_SERIAL", threading.Lock())
    monkeypatch.setattr(tuner, "_code_rev", lambda: "x")
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: None)   # worker fails early -> finish("done")
    tuner._tune_worker(job, 20, 18503, True)
    assert tuner._JOBS[job]["state"] == "running"
    tuner._JOBS.pop(job, None)


def test_unknown_variant_is_refused(monkeypatch):
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: _base())
    with pytest.raises(ValueError, match="not found"):
        tuner.start_tune("m", variant="nope")


def test_cascade_variant_tunes_the_resolved_config_and_hands_back_its_entry(monkeypatch):
    base = _base(llama_bin=CASCADE)
    seen = {}
    monkeypatch.setattr(cascade_tune, "start", lambda mid, port, force, model=None, variant=None, **k: seen.update(
        mid=mid, model=model, variant=variant) or {"model_id": mid, "state": "running"})
    out = tuner.start_tune("m", form_model=base, variant="big")
    assert seen["mid"] == tuner.variant_job_id("m", "big") == out["job_id"]
    assert seen["model"]["flags"]["ctx-size"] == 262144 and seen["model"]["servers"] == ["box-a", "box-b"]
    assert seen["variant"]["label"] == "big" and seen["variant"]["base"]["model_id"] == "m"
    # the worker's result for the form is the config's entry, not a whole model
    planned = dict(seen["model"], device_order="box-a-CUDA0,box-b-CUDA0", tensor_split="30,34",
                   tensor_split_mode="split", cascade_plan={"layout": [1], "placement": {}},
                   flags=dict(seen["model"]["flags"], **{"cascade-gpu-layers": "CUDA0=0-29"}))
    entry = tuner.variant_override(base, planned, seen["variant"]["prev"], cascade_tune.APPLY_FIELDS)
    assert entry["label"] == "big" and entry["tensor_split"] == "30,34"
    assert entry["cascade_plan"]["layout"] == [1]
    assert entry["flags"] == {"ctx-size": 262144, "cascade-gpu-layers": "CUDA0=0-29"}


def test_a_variant_launches_with_its_own_plan_or_a_base_plan_that_still_fits():
    placed = {"model_id": "m", "llama_bin": CASCADE, "servers": ["box-a", "box-b"],
              "device_order": "box-a-CUDA0,box-b-CUDA0", "tensor_split": "30,34",
              "flags": {"ctx-size": 65536, "cascade-gpu-layers": "CUDA0=0-29"}}
    base_plan = {"layout": ["base"], "ot_rules": [], "placement": cascade_tune.placement_of(placed)}
    own = {"layout": ["own"]}
    m = dict(placed, cascade_plan=base_plan, variants=[
        {"label": "own", "flags": {"ctx-size": 262144}, "cascade_plan": own},
        {"label": "same", "pinned": True},
        {"label": "moved", "servers": ["box-a"], "device_order": "box-a-CUDA0"},
    ])
    assert rpc_manager._resolve_variant(m, "own")["cascade_plan"] is own
    assert rpc_manager._resolve_variant(m, "same")["cascade_plan"] is base_plan
    moved = rpc_manager._resolve_variant(m, "moved")
    assert "cascade_plan" not in moved and "cascade-gpu-layers" not in moved["flags"]


def test_save_keeps_a_variant_plan_only_while_its_placement_holds(monkeypatch):
    from routes import models as routes_models
    monkeypatch.setattr(routes_models.cfg, "get_model", lambda mid: None)
    data = {"model_id": "m", "llama_bin": CASCADE, "servers": ["box-a"], "device_order": "box-a-CUDA0",
            "flags": {"ctx-size": 65536}}
    v = {"label": "big", "servers": ["box-a", "box-b"], "device_order": "box-a-CUDA0,box-b-CUDA0",
         "tensor_split": "30,34", "flags": {"ctx-size": 262144, "cascade-gpu-layers": "CUDA0=0-29"}}
    merged = rpc_manager._resolve_variant(dict(data, variants=[v]), "big")
    plan = {"layout": [1], "ot_rules": [], "placement": cascade_tune.placement_of(merged)}
    keep = dict(data, variants=[dict(v, cascade_plan=plan)])
    routes_models._keep_variant_plans("m", keep)
    assert keep["variants"][0]["cascade_plan"] is plan
    moved = dict(data, variants=[dict(v, tensor_split="20,44", cascade_plan=plan)])
    routes_models._keep_variant_plans("m", moved)
    assert "cascade_plan" not in moved["variants"][0]
    assert moved["variants"][0]["flags"] == {"ctx-size": 262144}
    # a form without the plan keeps the saved one
    monkeypatch.setattr(routes_models.cfg, "get_model",
                        lambda mid: {"variants": [dict(v, cascade_plan=plan)]})
    bare = dict(data, variants=[dict(v, cascade_plan=None)])
    routes_models._keep_variant_plans("m", bare)
    assert bare["variants"][0]["cascade_plan"] is plan


# ---------------- a Cascade main machine other than the swap host ----------------

B1 = {"name": "box1", "ip": "192.0.2.11", "os": "linux", "gpu": "CUDA0,CUDA1"}
B3 = {"name": "box3", "ip": "192.0.2.13", "os": "linux", "gpu": "CUDA0,CUDA1,CUDA2"}


def _cascade_worker_env(monkeypatch, model):
    import local_node
    import swap_client
    monkeypatch.setattr(cascade_tune.cfg, "get_model", lambda mid: dict(model))
    monkeypatch.setattr(local_node, "is_local", lambda m: m.get("name") == "box1")
    monkeypatch.setattr(cascade_tune, "cache_dir", lambda: str(__import__("tempfile").mkdtemp()))
    monkeypatch.setattr(tuner, "_cancelled", lambda mid: False)
    monkeypatch.setattr(tuner, "_log", lambda mid, msg: None)
    monkeypatch.setattr(tuner, "set_progress", lambda *a, **k: None)
    seen = {}
    monkeypatch.setattr(swap_client, "unload_all_running",
                        lambda log, machines=None: seen.update(unload=machines) or [])
    return seen


def test_a_box_alone_is_its_own_cascade_main_probed_through_its_agent(stub_cfg, monkeypatch):
    stub_cfg.update({"box1": dict(B1), "box3": dict(B3)})
    model = {"model_id": "m", "llama_bin": "/nowhere/llama-cascade-server", "servers": ["box3"],
             "flags": {"ctx-size": 4096}}
    seen = _cascade_worker_env(monkeypatch, model)
    monkeypatch.setattr(cascade_tune, "probe_master", lambda *a: pytest.fail("probed box3 as the local host"))

    def peer(model_id, m, p, cdir, force, log, stop):
        seen["probed"] = p["name"]
        return "/tmp/r.json", False
    monkeypatch.setattr(cascade_tune, "probe_peer", peer)
    with tuner._JOB_LOCK:
        tuner._JOBS["m"] = {"state": "running", "log": []}
    cascade_tune._worker("m", 18399, False, ctx_override=4096)
    job = tuner._JOBS.pop("m")
    assert seen["probed"] == "box3" and seen["unload"] == {"box3"}
    # it got as far as the planner (not installed here): the main machine was accepted
    assert "not found next to /nowhere/llama-cascade-server" in job.get("detail", "")


def test_a_remote_cascade_main_with_stage_machines_is_refused_clearly(stub_cfg, monkeypatch):
    stub_cfg.update({"box1": dict(B1), "box3": dict(B3)})
    model = {"model_id": "m", "llama_bin": "/c/llama-cascade-server", "servers": ["box3", "box1"],
             "flags": {"ctx-size": 4096}}
    _cascade_worker_env(monkeypatch, model)
    with tuner._JOB_LOCK:
        tuner._JOBS["m"] = {"state": "running", "log": []}
    cascade_tune._worker("m", 18399, False, ctx_override=4096)
    job = tuner._JOBS.pop("m")
    assert job["ok"] is False and "on that machine alone" in job["detail"]


def test_unload_before_a_probe_leaves_models_on_other_machines(monkeypatch):
    import swap_client
    import swap_manager
    deps = {"mine": {"servers": ["box1"]}, "dad": {"servers": ["box3"]}, "spread": {"servers": ["box1", "box3"]}}
    monkeypatch.setattr(swap_manager, "status", lambda: {"running": True})
    monkeypatch.setattr(swap_manager, "load_settings", lambda: {"host": "box1"})
    monkeypatch.setattr(swap_manager, "resolve_deployment",
                        lambda key: (deps[key], key, None) if key in deps else (_ for _ in ()).throw(ValueError(key)))
    monkeypatch.setattr(swap_client, "_swap_api_get",
                        lambda st, path: {"running": [{"model": k} for k in ("mine", "dad", "spread", "gone")]})
    out = []
    monkeypatch.setattr(swap_client, "_swap_host_unload", lambda mid: out.append(mid) or {"ok": True})
    assert swap_client.unload_all_running(machines={"box3"}) == ["dad", "spread", "gone"]
    assert "mine" not in out


def test_remote_local_launch_runs_the_cascade_server_with_its_plan(stub_cfg):
    stub_cfg.update({"box3": dict(B3, llama_bin="/home/u/llama.cpp/build/bin")})
    model = {"model_id": "m", "base_path": "/x.gguf", "llama_bin": "/home/u/cascade/llama-cascade-server",
             "servers": ["box3"], "device_order": "box3-CUDA2,box3-CUDA0", "tensor_split_mode": "split",
             "tensor_split": "30,34", "expose": {"box3": {"mode": "vram", "gpus": ["CUDA0", "CUDA1", "CUDA2"]}},
             "flags": {"ctx-size": 4096, "cascade-gpu-layers": "CUDA2=0-29,CUDA0=30-63"},
             "cascade_plan": {"layout": [{"machine": "box3"}], "stages": [], "main": "box3",
                              "main_env": {"GGML_CUDA_X": "1"}}}
    pl = rpc_manager.remote_local_agent_payload(model, stub_cfg["box3"], 52001)
    assert pl["llama_bin"] == "/home/u/cascade/llama-cascade-server"
    assert "--tensor-split" not in pl["args"] and "--fit" not in pl["args"]
    assert "--cascade-gpu-layers" in pl["args"] and pl["env"]["GGML_CUDA_X"] == "1"
    # a stock model keeps the box's own llama-server
    stock = dict(model, llama_bin="~/llama.cpp/build/bin/llama-server", cascade_plan=None,
                 flags={"ctx-size": 4096})
    assert rpc_manager.remote_local_agent_payload(stock, stub_cfg["box3"], 52001)["llama_bin"].endswith("llama-server")


def test_save_variant_entry_writes_only_that_config(monkeypatch):
    store = {"m": _base()}
    store["m"]["variants"].append({"label": "other", "ttl": 5})
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: dict(store[mid]) if mid in store else None)
    monkeypatch.setattr(tuner.cfg, "save_model", lambda mid, d: store.__setitem__(mid, d))
    tuner.save_variant_entry("m", "big", {"label": "big", "llama_bin": CASCADE, "tensor_split": "30,34",
                                          "fit_margin": None, "cascade_plan": {"layout": [1]}})
    big, other = store["m"]["variants"]
    assert big == {"label": "big", "llama_bin": CASCADE, "tensor_split": "30,34", "cascade_plan": {"layout": [1]}}
    assert other == {"label": "other", "ttl": 5}
    with pytest.raises(ValueError):
        tuner.save_variant_entry("m", "nope", {"label": "nope"})


def test_local_ports_do_not_drift_when_plans_overlap():
    """two plans built at once each get the same deterministic ports: one plan's reservations never
    shift the other's (a moved port orphans the server already running on the old one)"""
    import threading
    rpc_manager.reset_local_ports()
    want = rpc_manager.local_port_for("m--alt", "box-b")
    rpc_manager.reset_local_ports()
    rpc_manager.local_port_for("other", "box-b")
    rpc_manager.reserve_local_port(want)          # this thread's plan holds `want`
    seen = {}

    def other_plan():
        rpc_manager.reset_local_ports()
        seen["port"] = rpc_manager.local_port_for("m--alt", "box-b")
    t = threading.Thread(target=other_plan)
    t.start(); t.join()
    assert seen["port"] == want
    rpc_manager.reset_local_ports()


def test_a_config_can_name_its_own_model_file():
    base = {"model_id": "q", "base_path": "/home/user/llama-models/q.gguf", "servers": ["box-a"],
            "variants": [{"label": "c1", "servers": ["box-b"],
                          "base_path": "store://llm-models/Q/q.gguf"},
                         {"label": "c2", "servers": ["box-b"]}]}
    assert rpc_manager._resolve_variant(base, "c1")["base_path"] == "store://llm-models/Q/q.gguf"
    assert rpc_manager._resolve_variant(base, "c2")["base_path"] == "/home/user/llama-models/q.gguf"


def test_cascade_tune_stops_early_when_a_machine_cannot_see_the_model(monkeypatch):
    import cascade_tune
    import model_sync
    monkeypatch.setattr(model_sync, "resolve_model_path", lambda m, p, settings=None: p)
    import agent_client
    import local_node
    monkeypatch.setattr(local_node, "is_local", lambda m: m["name"] == "box-a")
    monkeypatch.setattr(model_sync, "_local_stat", lambda p: {"is_file": True})

    def stat(m, p):
        if m["name"] == "box-nas":
            raise agent_client.AgentError("agent HTTP 400: path outside allowed roots")
        return {"exists": False, "is_file": False}
    monkeypatch.setattr(agent_client, "file_stat", stat)
    out = cascade_tune.missing_model_files({"base_path": "/home/user/llama-models/q.gguf"},
                                           [{"name": "box-a"}, {"name": "box-b"}, {"name": "box-nas"}])
    # box-b says the file is not there; box-nas's agent refuses to look, which is not "missing"
    assert len(out) == 1 and out[0].startswith("box-b has no model file at /home/user/llama-models/q.gguf")


def test_tune_sets_threads_for_the_machine_it_runs_on(monkeypatch):
    """CPU threads and pinning belong to the tuned machine: a config inherited from a box with another core count
    gets its own threads, and the inherited mask is dropped"""
    import local_node
    monkeypatch.setattr(local_node, "is_local", lambda m: False)
    peer = {"name": "box-b", "detected": {"cores": 10}}
    out = tuner.fit_cpu_flags({"threads": 8, "cpu-mask": 255, "ctx-size": 4096}, peer)
    assert out == {"threads": 10, "ctx-size": 4096}
    # unknown core count: left alone
    assert tuner.fit_cpu_flags({"threads": 8}, {"name": "box-x"}) == {"threads": 8}


def test_a_config_tune_turns_off_an_inherited_cpu_mask():
    base = {"servers": ["box-a"], "flags": {"threads": 8, "cpu-mask": 255, "ctx-size": 4096}}
    tuned = {"servers": ["box-b"], "flags": {"threads": 10, "ctx-size": 4096}}
    ov = tuner.variant_override(base, tuned, {"label": "c1"}, ("servers", "flags"))
    assert ov["flags"]["threads"] == 10 and ov["flags"]["cpu-mask"] is False


def test_cascade_plan_applies_the_main_machines_threads(monkeypatch):
    import cascade_tune
    import local_node
    monkeypatch.setattr(local_node, "is_local", lambda m: False)
    m = {"name": "box-b", "os": "linux", "detected": {"cores": 10}}
    plan = {"main": {"args": []}, "layout": [[0, "CUDA0", 0, 9]], "ms": 40.0, "at": 4096}
    out = cascade_tune.apply_plan({"flags": {"threads": 8, "cpu-mask": 255}, "servers": ["box-b"]},
                                  plan, [m], {}, {})
    assert out["flags"].get("threads") == 10 and "cpu-mask" not in out["flags"]


def test_a_stale_editor_cannot_save_over_a_newer_tune(tmp_path, monkeypatch):
    """an editor opened before a Tune saved must not write its old copy back: the save is refused with a reason"""
    from routes import models as model_routes
    monkeypatch.setattr(model_routes.cfg, "_model_path", lambda mid: str(tmp_path / f"{mid}.yaml"))
    (tmp_path / "m.yaml").write_text("model_id: m\nupdated: '2026-12-15T22:02:02'\n", encoding="utf-8")
    old = model_routes.ModelConfigIn(model_id="m", loaded_updated="2026-12-15T21:30:00")
    assert "changed since you opened it" in model_routes._stale_edit(old)
    fresh = model_routes.ModelConfigIn(model_id="m", loaded_updated="2026-12-15T22:02:02")
    assert model_routes._stale_edit(fresh) == ""
    # no stamp (a new model, or an API client that does not send one): not checked
    assert model_routes._stale_edit(model_routes.ModelConfigIn(model_id="m")) == ""
    # a rename checks the file being renamed
    ren = model_routes.ModelConfigIn(model_id="m2", original_model_id="m", loaded_updated="2026-12-15T21:30:00")
    assert model_routes._stale_edit(ren)
