"""Cascade tune: a model whose llama_bin is the Cascade server is tuned by Cascade's own probe and planner.

Pure logic only: binary detection, plan-flag merging, the probe command derived from the swap start script, the
cache key, and the start_tune hand-off. No GPU, probe or planner runs here.
"""
import pytest

import cascade_tune
import rpc_manager
import tuner


@pytest.mark.parametrize("path, want", [
    ("/opt/cascade/llama-cascade-server", True),
    ("~/cascade-release/x/llama-cascade-server", True),
    ("C:\\cascade\\llama-cascade-server.exe", True),
    ("C:\\cascade\\LLAMA-CASCADE-SERVER.EXE", True),
    ("~/llama.cpp/build/bin/llama-server", False),
    ("/opt/llama-cascade-server-old", False),
    ("", False),
    (None, False),
])
def test_is_cascade_bin(path, want):
    assert cascade_tune.is_cascade_bin(path) is want


def test_planner_sits_next_to_the_binary(monkeypatch):
    monkeypatch.delenv("CASCADE_PLAN", raising=False)
    assert cascade_tune.planner_for("/opt/c/llama-cascade-server") == "/opt/c/cascade-plan.py"
    monkeypatch.setenv("CASCADE_PLAN", "/elsewhere/cascade-plan.py")
    assert cascade_tune.planner_for("/opt/c/llama-cascade-server") == "/elsewhere/cascade-plan.py"


def test_plan_args_to_flags():
    pairs = cascade_tune.plan_args_to_flags(
        ["--cascade-gpu-layers", "CUDA0=0-23", "-ot", "blk\\.(1|2)\\.=CPU", "--cascade-draft-vocab", "32768"])
    assert pairs == [("cascade-gpu-layers", "CUDA0=0-23"), ("override-tensor", "blk\\.(1|2)\\.=CPU"),
                     ("cascade-draft-vocab", "32768")]


def test_merge_replaces_an_old_plan_and_keeps_the_users_flags():
    flags = {"ctx-size": 262144, "cascade-gpu-layers": "CUDA0=0-9,CUDA1=10-39", "cascade_split": "20",
             "override-tensor": "per_layer_token_embd=CPU", "temp": 1}
    merged = cascade_tune.merge_plan(flags, ["--cascade-gpu-layers", "CUDA0=0-39",
                                             "-ot", "blk\\.(5)\\.=CPU"])
    assert merged["cascade-gpu-layers"] == "CUDA0=0-39"
    assert "cascade_split" not in merged and "cascade-split" not in merged
    assert merged["override-tensor"] == "per_layer_token_embd=CPU,blk\\.(5)\\.=CPU"
    assert merged["ctx-size"] == 262144 and merged["temp"] == 1
    # applying the same plan twice does not duplicate override rules
    again = cascade_tune.merge_plan(merged, ["-ot", "blk\\.(5)\\.=CPU"])
    assert again["override-tensor"] == "per_layer_token_embd=CPU,blk\\.(5)\\.=CPU"


def _script(stub_cfg, flags=None):
    model = {"model_id": "c-test", "flags": flags or {"ctx-size": 8192},
             "base_path": "store://llm-models/x.gguf",
             "llama_bin": "/opt/cascade/llama-cascade-server"}
    master = {"name": "aibox1", "ip": "192.0.2.10", "os": "linux", "rpc_port": 50052}
    stub_cfg.update({master["name"]: master})
    return rpc_manager._render_single_node(model, master)


def test_probe_script_puts_the_mode_first_and_the_report_last(stub_cfg):
    start = _script(stub_cfg)
    probe = cascade_tune.probe_script(start, "/tmp/r.json.tmp")
    exec_line = next(l for l in probe.split("\n") if l.startswith("exec "))
    # Cascade reads the mode from argv[1]
    assert exec_line.split()[:3] == ["exec", "/opt/cascade/llama-cascade-server", "--cascade-probe"]
    assert probe.rstrip("\n").endswith("--cascade-probe-out /tmp/r.json.tmp")
    assert cascade_tune._bin_of(start) == "/opt/cascade/llama-cascade-server"
    # the probe runs the same flags the model serves with
    assert "--ctx-size" in probe


def test_cache_key_ignores_the_port_and_follows_the_command(stub_cfg):
    a = _script(stub_cfg)
    b = a.replace('PORT="${1:-8080}"', 'PORT="${1:-9999}"')
    k = cascade_tune.cache_key(a, "/nope/m.gguf", "/nope/bin", "GPU-1, RTX, 12288 MiB, 590")
    assert k == cascade_tune.cache_key(b, "/nope/m.gguf", "/nope/bin", "GPU-1, RTX, 12288 MiB, 590")
    assert k != cascade_tune.cache_key(_script(stub_cfg, {"ctx-size": 4096}), "/nope/m.gguf", "/nope/bin",
                                       "GPU-1, RTX, 12288 MiB, 590")
    assert k != cascade_tune.cache_key(a, "/nope/m.gguf", "/nope/bin", "GPU-2, RTX, 12288 MiB, 590")


def test_start_tune_hands_cascade_models_to_cascade(monkeypatch):
    model = {"model_id": "c", "servers": ["aibox1"], "llama_bin": "/opt/c/llama-cascade-server"}
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: dict(model))
    seen = {}
    monkeypatch.setattr(cascade_tune, "start", lambda mid, port, force, ctx=None, model=None: seen.update(
        mid=mid, port=port, force=force, ctx=ctx) or {"model_id": mid, "state": "running", "engine": "cascade"})
    out = tuner.start_tune("c", port=18500, force_probe=True, ctx_size=65536)
    assert out["engine"] == "cascade"
    assert seen == {"mid": "c", "port": 18500, "force": True, "ctx": 65536}


def test_start_tune_keeps_llama_server_models_on_the_staged_search(monkeypatch):
    model = {"model_id": "l", "servers": ["aibox1"], "llama_bin": "~/llama.cpp/build/bin/llama-server"}
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: dict(model))
    monkeypatch.setattr(cascade_tune, "start", lambda *a: pytest.fail("cascade path taken for llama-server"))
    monkeypatch.setattr(tuner.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(rpc_manager, "_split_servers", lambda servers, master_name=None: ({"name": "aibox1"}, []))
    out = tuner.start_tune("l", port=18501)
    assert out["state"] == "running" and out.get("engine") != "cascade"
    tuner._JOBS.pop("l", None)


# ---------------- multi-machine tune and launch ----------------

import cascade_launch

A1 = {"name": "box1", "ip": "10.0.0.11", "os": "linux", "gpu": "CUDA0,CUDA1,CUDA2"}
A3 = {"name": "box3", "ip": "10.0.0.13", "os": "linux", "gpu": "CUDA0,CUDA1"}
WIN = {"name": "winb", "ip": "10.0.0.12", "os": "windows", "gpu": "CUDA0,CUDA1", "username": "u"}


def test_selection_reads_expose_then_device_order_then_the_machine():
    m = {"expose": {"box1": {"mode": "vram", "gpus": ["CUDA2", "CUDA0"]}},
         "device_order": "box3-CUDA1,box3-RAM"}
    assert cascade_tune.selection(m, A1) == (["CUDA2", "CUDA0"], False)
    assert cascade_tune.selection(m, A3) == (["CUDA1"], True)
    assert cascade_tune.selection(m, WIN) == (["CUDA0", "CUDA1"], False)


def test_planner_args_label_every_report_and_keep_unticked_ram_free(monkeypatch):
    monkeypatch.setattr(cascade_tune, "stage_port", lambda mid, name: {"box1": 51001, "box3": 51003}[name])
    args, labels = cascade_tune.planner_args("m", [(A1, "/r/a1.json"), (A3, "/r/a3.json")], 65536,
                                             {"box1": True, "box3": False})
    assert args[:2] == ["/r/a1.json=10.0.0.11:51001", "/r/a3.json=10.0.0.13:51003"]
    assert ["--main", "first"] == args[2:4] and "--json" in args
    assert args[args.index("--ctx-size") + 1] == "65536"
    assert args[args.index("--ram") + 1] == "10.0.0.13:51003=0"
    assert "--use-all" not in args
    assert labels == {"box1": "10.0.0.11:51001", "box3": "10.0.0.13:51003"}


PLAN = {"ms": 37.3, "at": 65536, "split": [[1, 7, 23], [2, 23, 34]],
        "layout": [[0, "CUDA1", 0, 6], [1, "CUDA0", 7, 12], [1, "CUDA1", 13, 22], [2, "CUDA1", 23, 33],
                   [0, "CUDA0", 34, 40], [0, "CUDA2", 41, 47]],
        "main": {"args": ["--cascade-split", "7,23,34", "--cascade-remote", "1=10.0.0.13:51003,2=10.0.0.12:51002",
                          "--cascade-gpu-layers", "CUDA1=0-6,CUDA0=34-40,CUDA2=41-47",
                          "-ot", "^blk\\.(7|8)\\.=CPU", "--cascade-mtp", "2"]},
        "stages": [{"host": "10.0.0.13:51003", "layers": [7, 23], "args": []},
                   {"host": "10.0.0.12:51002", "layers": [23, 34], "args": []}],
        "experts_in_ram": {}, "reads_from_storage": []}
LABELS = {"box1": "10.0.0.11:51001", "box3": "10.0.0.13:51003", "winb": "10.0.0.12:51002"}
SCRIPTS = {"main.sh": "#!/bin/sh\nexport CASCADE_STAGE_RS=2\nexport GGML_CUDA_GRAPH_PASCAL=1\nexec x \"$@\"\n",
           "stage-10.0.0.13-51003.sh": "#!/bin/sh\nexec stage3\n",
           "stage-10.0.0.12-51002.cmd": "@echo off\r\nstagewin %*\r\n"}


def _planned():
    model = {"model_id": "big", "servers": ["box1", "box3", "winb"], "llama_bin": "/opt/c/llama-cascade-server",
             "flags": {"ctx-size": 65536, "override-tensor": "per_layer_token_embd=CPU,^blk\\.(99)\\.=CPU"},
             "cascade_plan": {"ot_rules": ["^blk\\.(99)\\.=CPU"]}}
    return cascade_tune.apply_plan(model, PLAN, [A1, A3, WIN], LABELS, SCRIPTS)


def test_apply_plan_prefills_chips_split_and_stages():
    m = _planned()
    assert m["device_order"] == "box1-CUDA1,box3-CUDA0,box3-CUDA1,winb-CUDA1,box1-CUDA0,box1-CUDA2"
    assert m["tensor_split"] == "7,6,10,11,7,7"
    assert m["tensor_split_mode"] == "split"
    assert m["servers"] == ["box1", "box3", "winb"]
    # the old plan's -ot rule is gone, the user's stays, the new one is added
    assert m["flags"]["override-tensor"] == "per_layer_token_embd=CPU,^blk\\.(7|8)\\.=CPU"
    assert m["flags"]["cascade-mtp"] == "2"
    cp = m["cascade_plan"]
    assert cp["ot_rules"] == ["^blk\\.(7|8)\\.=CPU"]
    assert cp["main_env"] == {"CASCADE_STAGE_RS": "2", "GGML_CUDA_GRAPH_PASCAL": "1"}
    assert [(s["machine"], s["port"], s["layers"], s["os"]) for s in cp["stages"]] == [
        ("box3", 51003, [7, 23], "linux"), ("winb", 51002, [23, 34], "windows")]
    assert cp["stages"][1]["script"].startswith("@echo off")


def test_apply_plan_drops_machines_the_plan_leaves_out():
    plan = dict(PLAN, layout=[[0, "CUDA0", 0, 47]], split=[], stages=[])
    m = cascade_tune.apply_plan({"model_id": "x", "flags": {}}, plan, [A1, A3], LABELS, {})
    assert m["servers"] == ["box1"] and m["device_order"] == "box1-CUDA0" and m["tensor_split"] == "48"


def test_cpu_layers_become_the_ram_chip():
    plan = dict(PLAN, layout=[[0, "CPU", 0, 3], [0, "CUDA0", 4, 47]], split=[], stages=[])
    m = cascade_tune.apply_plan({"model_id": "x", "flags": {}}, plan, [A1], LABELS, {})
    assert m["device_order"] == "box1-RAM,box1-CUDA0" and m["tensor_split"] == "4,44"


def test_peer_probe_scripts_record_the_exit_code():
    lin = cascade_tune.peer_probe_script(A3, "/h/llama-cascade-server", ["-m", "/nas/m.gguf", "-ot", "a|b=CPU"],
                                         {"CUDA_DEVICE_ORDER": "PCI_BUS_ID"})
    assert "export CUDA_DEVICE_ORDER=PCI_BUS_ID" in lin
    assert "/h/llama-cascade-server --cascade-probe -m /nas/m.gguf -ot 'a|b=CPU' --cascade-probe-out " \
           "report.json.tmp" in lin
    assert lin.rstrip().endswith("echo $? > probe.exit")
    win = cascade_tune.peer_probe_script(WIN, "C:\\c\\llama-cascade-server.exe", ["-m", "\\\\nas\\m.gguf",
                                                                                  "-ot", "a|b=CPU"], {})
    assert '"a|b=CPU"' in win and win.rstrip().endswith(">probe.exit echo %ERRORLEVEL%")
    assert "\r\n" in win
    # the output goes to a file of the script's own, whatever the agent does with its log
    assert "--cascade-probe-out report.json.tmp >probe.out 2>&1" in lin and "rm -f probe.exit report.json.tmp probe.out" in lin
    assert "--cascade-probe-out report.json.tmp --log-file probe.out >probe.console.out 2>&1" in win
    assert "del /q probe.exit report.json.tmp probe.out probe.console.out" in win


def test_script_env_reads_sh_and_cmd():
    assert cascade_tune.script_env("export A=1\nexport B='x y'\nexec z") == {"A": "1", "B": "x y"}
    assert cascade_tune.script_env('@echo off\r\nset "A=1%%"\r\nz %*') == {"A": "1%"}


def test_launch_starts_stages_through_agents_then_the_main(stub_cfg, monkeypatch):
    stub_cfg.update({"box1": dict(A1), "box3": dict(A3), "winb": dict(WIN)})
    m = _planned()
    assert cascade_launch.applies(m)
    text, files = cascade_launch.render(m, dict(A1), [dict(A3), dict(WIN)])
    import subprocess
    assert subprocess.run(["bash", "-n"], input=text, text=True, capture_output=True).returncode == 0
    assert sorted(files) == ["cascade-big-stage-0.json", "cascade-big-stage-1.json",
                             "cascade-big-stop-noop-0.json", "cascade-big-stop-noop-1.json"]
    import json as _json
    p0, p1 = _json.loads(files["cascade-big-stage-0.json"]), _json.loads(files["cascade-big-stage-1.json"])
    assert p0["path"].endswith("stage-51003.sh") and p0["text"] == "#!/bin/sh\nexec stage3\n" and p0["mode"] == 0o755
    assert p1["path"].endswith("stage-51002.cmd") and "mode" not in p1
    assert "/custom/start" in text and "/custom/stop" in text and "trap stop_stages EXIT" in text
    # a stage start names the do-nothing stop script too (or an old agent reruns the stage script first)
    assert '"as_user":true,"stop_script":"\'"$noop"\'","stop_match":["--cascade-stage-listen 0.0.0.0:' in text
    # every stop names a do-nothing stop script and the stage's own command-line match; --stop stops them all
    assert '"stop_script":"' in text and "--cascade-stage-listen 0.0.0.0:" in text
    assert text.index('"--stop"') < text.index("trap stop_stages EXIT")
    assert "${AGENT_TOKEN_BOX3:-}" in text and "${AGENT_TOKEN_WINB:-}" in text
    main = next(l for l in text.split("\n") if "llama-cascade-server" in l)
    assert "--rpc" not in text and "--tensor-split" not in text
    assert "export CASCADE_STAGE_RS=2" in text
    assert "/opt/c/llama-cascade-server" in main


def test_launch_does_not_apply_to_other_binaries_or_unplanned_models():
    assert not cascade_launch.applies({"llama_bin": "~/llama.cpp/build/bin/llama-server",
                                       "cascade_plan": {"layout": [{"machine": "a"}]}})
    assert not cascade_launch.applies({"llama_bin": "/opt/c/llama-cascade-server"})


def test_tune_progress_only_moves_forward_and_tracks_machines():
    tuner._JOBS["p-test"] = {"model_id": "p-test", "state": "running", "log": [],
                             "progress": {"pct": 1, "step": "starting", "items": {}}}
    try:
        tuner.set_progress("p-test", 40, "probing", {"aibox1": "probing"})
        tuner.set_progress("p-test", 20, "later step", {"winbox": "probed"})
        p = tuner.job_status("p-test")["progress"]
        assert p["pct"] == 40 and p["step"] == "later step"
        assert p["items"] == {"aibox1": "probing", "winbox": "probed"}
        tuner.set_progress("missing-job", 50)  # no job: no error
    finally:
        tuner._JOBS.pop("p-test", None)


def test_every_stock_stage_has_a_progress_share():
    import re
    src = open(tuner.__file__, encoding="utf-8").read()
    stages = set(re.findall(r"\bstage\d[a-z]?\b", src))
    assert stages <= set(tuner.STAGE_PCT)
    pcts = [tuner.STAGE_PCT[k] for k in tuner.STAGE_PCT]
    assert all(0 < x < 100 for x in pcts)


def test_cascade_tune_needs_a_context_size(monkeypatch):
    monkeypatch.setattr(cascade_tune.cfg, "get_model", lambda mid: {"model_id": mid, "flags": {"jinja": True}})
    with pytest.raises(ValueError, match="fill in Context"):
        cascade_tune.start("no-ctx", 18399)
    assert cascade_tune.context_size({"flags": {"ctx-size": 65536}}) == 65536
    assert cascade_tune.context_size({"flags": {"-c": "8192"}}) == 8192
    assert cascade_tune.context_size({"flags": {"ctx-size": 0}}) == 0


def test_the_pages_context_field_wins_and_is_saved_with_the_plan(monkeypatch):
    monkeypatch.setattr(cascade_tune.cfg, "get_model", lambda mid: {"model_id": mid, "flags": {"-c": 4096}})
    started = {}

    class T:
        def __init__(self, target, args, daemon):
            started["args"] = args

        def start(self):
            pass
    monkeypatch.setattr(cascade_tune.threading, "Thread", T)
    tuner._JOBS.pop("ctx-page", None)
    try:
        cascade_tune.start("ctx-page", 18399, ctx="65536")
        # args: model_id, port, force_probe, use_all, ctx, form model, variant
        assert started["args"][4] == 65536 and started["args"][5] is None and started["args"][6] is None
        cascade_tune.start("ctx-saved", 18399)
        assert started["args"][4] == 4096
    finally:
        tuner._JOBS.pop("ctx-page", None)
        tuner._JOBS.pop("ctx-saved", None)
    m = cascade_tune.with_context({"flags": {"-c": 4096, "jinja": True}}, 65536)
    assert m["flags"] == {"jinja": True, "ctx-size": 65536}


def test_form_tune_starts_from_the_unsaved_form(monkeypatch):
    monkeypatch.setattr(tuner.cfg, "get_model", lambda mid: None)  # never saved
    seen = {}
    monkeypatch.setattr(cascade_tune, "start", lambda mid, port, force, ctx=None, model=None: seen.update(
        mid=mid, model=model) or {"model_id": mid, "state": "running"})
    form = {"model_id": "new", "servers": ["aibox1"], "llama_bin": "/opt/c/llama-cascade-server",
            "flags": {"ctx-size": 131072}}
    tuner.start_tune("new", form_model=form)
    assert seen["mid"] == "new" and seen["model"]["flags"]["ctx-size"] == 131072
    # a stock binary in the form keeps the saved-model flow
    form["llama_bin"] = "/opt/llama-server"
    with pytest.raises(ValueError, match="not found"):
        tuner.start_tune("new", form_model=form)


def test_save_keeps_a_form_plan_only_while_its_placement_holds():
    from routes import models as routes_models
    base = {"model_id": "m", "llama_bin": "/opt/c/llama-cascade-server", "servers": ["aibox1", "winbox"],
            "device_order": "aibox1-CUDA0,winbox-CUDA1", "tensor_split": "20,28",
            "flags": {"ctx-size": 131072, "cascade-split": "20", "jinja": True}}
    plan = {"stages": [], "ot_rules": [], "placement": cascade_tune.placement_of(base)}
    data = dict(base, flags=dict(base["flags"]), cascade_plan=plan)
    routes_models._keep_cascade_plan("m", data)
    assert data["cascade_plan"] is plan
    for change in ({"tensor_split": "24,24"}, {"flags": {"ctx-size": 65536, "cascade-split": "20"}},
                   {"servers": ["aibox1"]}):
        data = dict(base, cascade_plan=plan, **change)
        data["flags"] = dict(data["flags"])
        routes_models._keep_cascade_plan("m", data)
        assert "cascade_plan" not in data and "cascade-split" not in data["flags"], change


def test_a_failed_peer_probe_shows_why(monkeypatch):
    import io, contextlib, agent_client, cascade_launch
    out = "\n".join(f"load line {i}" for i in range(100)) + "\nllama_model_load: error loading model: CUDA error: out of memory\n"
    files = {"probe.exit": b"1\r\n", "probe.out": out.encode()}
    monkeypatch.setattr(cascade_tune, "_peer_probe_cmd", lambda m, p, port: (["-m", "x.gguf"], {}))
    monkeypatch.setattr(cascade_tune, "find_peer_bin", lambda m, p: "C:\\c\\llama-cascade-server.exe")
    monkeypatch.setattr(cascade_tune, "selection", lambda m, p: (["CUDA0"], None))
    monkeypatch.setattr(cascade_tune.time, "sleep", lambda s: None)
    monkeypatch.setattr(agent_client, "file_stat", lambda p, path, **k: {"is_file": True, "size": 1, "mtime": 1})
    monkeypatch.setattr(agent_client, "port_open", lambda p, port, **k: {"open": False})
    monkeypatch.setattr(agent_client, "file_write", lambda p, rel, text, **k: {"path": "C:\\u\\d\\probe.cmd"})
    monkeypatch.setattr(agent_client, "custom_start", lambda *a, **k: {})
    monkeypatch.setattr(agent_client, "file_read_stream",
                        lambda p, path, **k: contextlib.closing(io.BytesIO(files[path.split("\\")[-1]])))
    monkeypatch.setattr(cascade_launch, "stop_on_peer", lambda *a, **k: {})
    lines = []
    with pytest.raises(cascade_tune.CascadeTuneError) as ei:
        cascade_tune.probe_peer("m", {}, WIN, "/tmp", True, lines.append, lambda: False)
    msg = str(ei.value)
    assert "probe failed (exit 1)" in msg and "out of memory" in msg and "probe.out" in msg
    assert any("out of memory" in x for x in lines) and len([x for x in lines if " | " in x]) == cascade_tune.FAIL_TAIL_LINES


def test_probe_start_names_the_noop_stop_script(monkeypatch):
    """an agent given no stop script runs the last script started on the port before starting: a second probe"""
    import io, contextlib, agent_client, cascade_launch
    # A usable report needs layer timings ("costs"), or the probe is refused.
    files = {"probe.exit": b"0\n", "report.json.tmp": b'{"costs": [{"layer": 0}]}'}
    monkeypatch.setattr(cascade_tune, "_peer_probe_cmd", lambda m, p, port: (["-m", "x.gguf"], {}))
    monkeypatch.setattr(cascade_tune, "find_peer_bin", lambda m, p: "/c/llama-cascade-server")
    monkeypatch.setattr(cascade_tune, "selection", lambda m, p: (["CUDA0"], None))
    monkeypatch.setattr(cascade_tune.time, "sleep", lambda s: None)
    monkeypatch.setattr(agent_client, "file_stat", lambda p, path, **k: {"is_file": True})
    monkeypatch.setattr(agent_client, "port_open", lambda p, port, **k: {"open": False})
    monkeypatch.setattr(agent_client, "file_write", lambda p, rel, text, **k: {"path": "/h/" + rel.split("/")[-1]})
    starts = []
    monkeypatch.setattr(agent_client, "custom_start", lambda *a, **k: starts.append(k) or {})
    monkeypatch.setattr(agent_client, "file_read_stream",
                        lambda p, path, **k: contextlib.closing(io.BytesIO(files[path.split("/")[-1]])))
    monkeypatch.setattr(cascade_launch, "stop_on_peer", lambda *a, **k: {})
    cascade_tune.probe_peer("m", {}, A3, str(__import__("tempfile").mkdtemp()), True, lambda s: None, lambda: False)
    assert starts[0]["stop_script"] == "/h/STOP-noop.sh" and starts[0]["stop_match"] == [cascade_launch.PROBE_MATCH]


def test_windows_stage_scripts_write_their_own_log():
    text = '@echo off\r\nsetlocal\r\nC:\\c\\llama-cascade-server.exe --cascade-stage --cascade-stage-listen 0.0.0.0:51124 %*\r\n'
    out = cascade_launch.with_log_file(text, "stage-51124.log")
    assert '--cascade-stage-listen 0.0.0.0:51124 --log-file "%~dp0stage-51124.log" %*' in out
    assert cascade_launch.with_log_file(out, "x.log") == out  # once only
    body = cascade_launch.stage_payload({"os": "windows", "port": 51124, "machine": "winb", "script": text}, "m")
    assert "--log-file" in body["text"] and "mode" not in body
    lin = cascade_launch.stage_payload({"os": "linux", "port": 51124, "machine": "b3", "script": "#!/bin/sh\nexec x\n"}, "m")
    assert "--log-file" not in lin["text"]


def test_one_failed_probe_stops_the_others(stub_cfg, monkeypatch):
    """the first machine to fail stops every other probe; the error names that machine only"""
    import threading as th
    stub_cfg.update({"box1": dict(A1), "box3": dict(A3)})
    model = {"model_id": "m", "llama_bin": "/c/llama-cascade-server", "servers": ["box1", "box3"],
             "flags": {"ctx-size": 4096}}
    monkeypatch.setattr(cascade_tune.cfg, "get_model", lambda mid: dict(model))
    import local_node
    import tuner as tuner_mod
    monkeypatch.setattr(local_node, "is_local", lambda m: m.get("name") == "box1")
    monkeypatch.setattr(cascade_tune, "_probe_model", lambda m, rules: m)
    monkeypatch.setattr(cascade_tune, "cache_dir", lambda: str(__import__("tempfile").mkdtemp()))
    # The worker unloads the farm's models first; there is no farm here.
    import swap_client
    monkeypatch.setattr(swap_client, "unload_all_running", lambda log, machines=None: None)
    stopped = th.Event()

    def master(model_id, m, mach, port, cdir, force, log, stop):
        while not stop():
            cascade_tune.time.sleep(0.05)
        stopped.set()
        raise cascade_tune.CascadeTuneError("probe cancelled")

    def peer(model_id, m, p, cdir, force, log, stop):
        raise cascade_tune.CascadeTuneError("box3: probe failed (exit 1): CUDA error: out of memory")

    monkeypatch.setattr(cascade_tune, "probe_master", master)
    monkeypatch.setattr(cascade_tune, "probe_peer", peer)
    done = {}
    monkeypatch.setattr(tuner_mod, "_cancelled", lambda mid: False)
    monkeypatch.setattr(tuner_mod, "_log", lambda mid, msg: None)
    monkeypatch.setattr(tuner_mod, "set_progress", lambda *a, **k: None)
    with tuner_mod._JOB_LOCK:
        tuner_mod._JOBS["m"] = {"state": "running", "log": []}
    orig = tuner_mod._JOBS["m"]
    cascade_tune._worker("m", 18399, False, ctx_override=4096)
    assert stopped.is_set()
    assert orig.get("ok") is False and "out of memory" in orig.get("detail", "") and "cancelled" not in orig["detail"]


def test_cascade_refuses_what_it_does_not_serve():
    cbin = "/c/llama-cascade-server"
    assert cascade_tune.unserved_features({"flags": {"mmproj": "/m/mmproj.gguf", "embeddings": True}}) == ["embeddings"]
    with pytest.raises(ValueError, match="does not serve embeddings"):
        cascade_tune.check_servable({"llama_bin": cbin, "flags": {"mmproj": "/m/p.gguf", "embeddings": True}})
    cascade_tune.check_servable({"llama_bin": cbin, "flags": {"mmproj": "/m/p.gguf"}})
    cascade_tune.check_servable({"llama_bin": cbin, "flags": {"ctx-size": 4096, "embeddings": False}})
    cascade_tune.check_servable({"llama_bin": "/opt/llama-server", "flags": {"mmproj": "/m/p.gguf"}})  # stock: fine


def test_planner_budgets_the_draft_model_and_mmproj_it_can_read(tmp_path):
    md = tmp_path / "draft.gguf"
    md.write_bytes(b"GGUF")
    m = {"flags": {"model-draft": str(md), "mmproj": str(tmp_path / "missing.gguf")}}
    side = cascade_tune.side_files(m)
    assert side == {"draft_model": str(md)}
    args, _ = cascade_tune.planner_args("m", [({"name": "a1", "ip": "10.0.0.1"}, "/r/a1.json")], side=side)
    assert args[args.index("--draft-model") + 1] == str(md) and "--mmproj" not in args
    assert cascade_tune.side_files({"flags": {}}) == {}


def test_planner_reads_a_store_path_mmproj(tmp_path, monkeypatch):
    # an mmproj written as store://… must reach the planner, or the plan leaves no room for it
    import path_resolver
    mm = tmp_path / "vision" / "mmproj-F16.gguf"
    mm.parent.mkdir()
    mm.write_bytes(b"GGUF")
    monkeypatch.setattr(path_resolver, "resolve_local",
                        lambda p, *_a, **_k: str(tmp_path / p[len(path_resolver.PREFIX):]))
    side = cascade_tune.side_files({"flags": {"mmproj": "store://vision/mmproj-F16.gguf"}})
    assert side == {"mmproj": str(mm)}


def test_plan_goes_stale_when_side_files_change():
    m = {"flags": {"ctx-size": 4096}, "servers": ["a1"]}
    plan = {"placement": cascade_tune.placement_of(m)}
    assert cascade_tune.plan_stale(m, plan) == []
    added = dict(m, flags={"ctx-size": 4096, "mmproj": "store://v/mmproj.gguf"})
    assert "added after the tune" in cascade_tune.plan_stale(added, plan)[0]
    tuned_with = {"placement": cascade_tune.placement_of(added)}
    assert cascade_tune.plan_stale(added, tuned_with) == []
    assert "removed" in cascade_tune.plan_stale(m, tuned_with)[0]
    swapped = dict(m, flags={"ctx-size": 4096, "mmproj": "store://v/other.gguf"})
    assert "changed" in cascade_tune.plan_stale(swapped, tuned_with)[0]
    # plans from before side files were recorded count as planned without any
    old = {"placement": {"servers": ["a1"]}}
    assert cascade_tune.plan_stale(added, old) and cascade_tune.plan_stale(m, old) == []
    assert cascade_tune.plan_stale(added, None) == []
