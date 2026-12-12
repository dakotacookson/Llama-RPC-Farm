"""Stopping a model's processes everywhere: the agent's /custom/stop never reruns a start script, Cascade stages and
probes are stopped by a safe agent call, and one per-model cleanup serves evict, evict all, stop all and restart for
stock, Cascade and custom models alike."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "peer_agent"))

from llama_peer_agent import custom  # noqa: E402
from llama_peer_agent.config import AgentConfig  # noqa: E402

import cascade_launch  # noqa: E402
import swap_manager  # noqa: E402


@pytest.mark.skipif(os.name == "nt", reason="POSIX scripts")
def test_agent_stop_never_reruns_the_start_script(tmp_path):
    cfg = AgentConfig(token="t", state_dir=str(tmp_path / "state"), file_roots=[str(tmp_path)])
    marker = tmp_path / "started-again"
    start = tmp_path / "probe.sh"
    start.write_text(f"#!/bin/sh\ntouch {marker}\n")
    start.chmod(0o755)
    port = 51999
    custom._script_path(cfg, port).parent.mkdir(parents=True, exist_ok=True)
    custom._script_path(cfg, port).write_text(str(start))
    out = custom.stop(cfg, port)
    assert not marker.exists() and out["stop_script_ran"] is False
    # a STOP- sibling of the start script still runs
    ran = tmp_path / "stop-ran"
    stop = tmp_path / "STOP-probe.sh"
    stop.write_text(f"#!/bin/sh\ntouch {ran}\n")
    stop.chmod(0o755)
    custom._script_path(cfg, port).write_text(str(start))
    out = custom.stop(cfg, port)
    assert ran.exists() and not marker.exists() and out["stop_script"] == str(stop)


def test_peer_stop_always_names_a_stop_script_and_a_match(monkeypatch):
    import agent_client
    calls = []
    monkeypatch.setattr(agent_client, "file_write",
                        lambda m, path, text, mode=None, create_parents=False: calls.append(("w", path, text, mode))
                        or {"path": "/home/u/.cache/llama-farm-cascade/m/STOP-noop.sh"})
    monkeypatch.setattr(agent_client, "custom_stop",
                        lambda m, port, stop_script=None, stop_match=None: calls.append(("s", port, stop_script,
                                                                                         stop_match)) or {"killed": True})
    out = cascade_launch.stop_on_peer({"name": "b3", "os": "linux"}, 51373, "m", cascade_launch.stage_match(51373))
    assert out == {"killed": True}
    assert calls[0][1] == "~/.cache/llama-farm-cascade/m/STOP-noop.sh" and calls[0][3] == 0o755
    assert calls[1] == ("s", 51373, "/home/u/.cache/llama-farm-cascade/m/STOP-noop.sh",
                        ["--cascade-stage-listen 0.0.0.0:51373"])
    win = cascade_launch.noop_stop_payload("windows", "m")
    assert win["path"].startswith("%USERPROFILE%\\") and win["text"] == "@exit /b 0\r\n" and "mode" not in win


def test_peer_stop_reports_an_unreachable_agent(monkeypatch):
    import agent_client

    def boom(*a, **k):
        raise OSError("agent down")
    monkeypatch.setattr(agent_client, "file_write", boom)
    out = cascade_launch.stop_on_peer({"name": "b3"}, 51000, "m", cascade_launch.PROBE_MATCH)
    assert out["error"] == "agent down" and out["port"] == 51000


def _cascade_model():
    return {"model_id": "cm", "llama_bin": "/opt/c/llama-cascade-server", "servers": ["box1", "b3", "win"],
            "cascade_plan": {"stages": [{"machine": "b3", "port": 51373, "os": "linux"}]}}


def test_one_cleanup_per_model_for_every_engine(monkeypatch):
    import cascade_tune
    import rpc_manager
    machines = {"box1": {"name": "box1", "role": "master"}, "b3": {"name": "b3", "os": "linux"},
                "win": {"name": "win", "os": "windows"}}
    models = {"cm": _cascade_model(),
              "stock": {"model_id": "stock", "llama_bin": "/opt/llama-server", "servers": ["box1", "b3"]},
              "cust": {"model_id": "cust", "runtime": "custom"}}
    monkeypatch.setattr(swap_manager.cfg, "get_model", lambda mid: models.get(mid))
    monkeypatch.setattr(swap_manager.cfg, "machines", type("M", (), {"all": staticmethod(lambda: list(machines.values()))}))
    monkeypatch.setattr(rpc_manager, "_split_servers",
                        lambda servers, master_name=None: (machines["box1"], [machines[s] for s in servers[1:]]))
    stops = []
    monkeypatch.setattr(cascade_launch, "stop_on_peer",
                        lambda peer, port, mid, match: stops.append((peer["name"], port, match)) or {"killed": True})
    monkeypatch.setattr(rpc_manager, "_model_rpc_ports", lambda model, peers: {("b3", "gpu"): 51010})
    monkeypatch.setattr(rpc_manager, "stop_rpc", lambda name, port=None: stops.append(("rpc", name, port)) or {"ok": 1})
    monkeypatch.setattr(swap_manager, "stop_custom_model", lambda mid: {"model_id": mid, "killed": True})

    out = swap_manager.stop_model_runtime("cm")
    assert ("b3", 51373, "--cascade-stage-listen 0.0.0.0:51373") in stops
    # a peer with no planned stage still loses any probe left on its stage port
    assert ("win", cascade_tune.stage_port("cm", "win"), cascade_launch.PROBE_MATCH) in stops
    assert all(r["model_id"] == "cm" for r in out)

    stops.clear()
    assert swap_manager.stop_model_runtime("stock")[0]["port"] == 51010 and stops == [("rpc", "b3", 51010)]
    assert swap_manager.stop_model_runtime("cust") == [{"model_id": "cust", "killed": True}]
    assert swap_manager.stop_model_runtime("gone")[0]["error"] == "model not found"


def test_launch_script_stop_mode_and_cmdstop():
    assert cascade_launch.cmdstop("/s", "start-cm.sh") == '/bin/bash "/s/start-cm.sh" --stop'


def test_stop_all_matches_the_cascade_server_by_name():
    import re
    import rpc_manager
    pat = re.compile(rpc_manager.LINUX_LLAMA_PATTERN)
    for cmd in ("/r/llama-cascade-server -m q.gguf --port 5803", "/b/llama-server -m q.gguf", "/b/ggml-rpc-server -p 50052"):
        assert pat.search(cmd), cmd
    assert "llama-cascade-server.exe" in rpc_manager.WIN_LLAMA_PROCESSES


def test_stop_all_matches_configured_binaries_by_path(monkeypatch):
    import re
    import rpc_manager
    monkeypatch.setattr(rpc_manager.cfg, "list_models", lambda: [
        {"llama_bin": "/opt/my builds/srv+1.0/serve"},
        {"llama_bin": "~/bin/x", "llama_bins": {"winb": "C:\\llama\\srv.exe", "b3": "/usr/local/bin/qq"}},
        {"llama_bin": "relative/srv"}])
    bins = rpc_manager.configured_server_bins()
    assert "/opt/my builds/srv+1.0/serve" in bins and "/usr/local/bin/qq" in bins and "relative/srv" not in bins
    pat = rpc_manager.linux_llama_pattern()
    assert re.search(pat, "/opt/my builds/srv+1.0/serve -m a.gguf --port 9")
    assert re.search(pat, "/usr/local/bin/qq")
    assert not re.search(pat, "/opt/my builds/srv+1.0/server2 -m a")  # another binary
    assert not re.search(pat, "/usr/bin/tail /usr/local/bin/qq.log")  # mentions the path, does not run it
    assert not re.search(pat, "sh -c pkill -f '" + pat + "'")  # the shell running pkill
    assert "srv.exe" not in pat  # Windows paths are not Linux patterns


def test_swap_stop_collects_every_server_under_llama_swap(monkeypatch):
    import subprocess
    import swap_manager
    ps = "\n".join(["  1     0 systemd", " 10     1 /home/u/.local/bin/llama-swap", " 11    10 bash",
                    " 12    11 my-renamed-server", " 13    10 /opt/x/other-bin", " 20     1 unrelated", " 21    20 child"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=ps))
    assert swap_manager._swap_descendants() == [11, 12, 13]


def _rpc_script(tmp_path, main_cmd):
    """a stock RPC start script with its agent calls logged, the peer's rpc-server reported reused and up"""
    import types
    import conftest
    import rpc_manager

    def mach(name, ip, **kw):
        m = {"name": name, "ip": ip, "username": "u", "os": "linux", "rpc_port": 50052, "gpu": "", "role": "peer",
             "gpu_vendor": "nvidia", "detected": {"gpu_names": ["NVIDIA RTX 3090"], "vram_total_gb": 24, "ram_total_gb": 64}}
        m.update(kw)
        return m
    by = {"aibox1": mach("aibox1", "127.0.0.1", role="master"), "aibox3": mach("aibox3", "10.9.9.9")}
    old = rpc_manager.cfg
    rpc_manager.cfg = types.SimpleNamespace(machines=conftest._FakeMachines(by))
    try:
        text = rpc_manager._render_rpc({"model_id": "t", "name": "t", "flags": {}, "base_path": "/x/t.gguf",
                                        "servers": ["aibox1", "aibox3"], "device_order": "aibox1-CUDA0,aibox3-CUDA0"},
                                       by["aibox1"], [by["aibox3"]], cmd=main_cmd)
    finally:
        rpc_manager.cfg = old
    calls = tmp_path / "calls"
    stub = ('agent_curl() { echo "$2" >> "' + str(calls) + '"; case "$2" in /rpc/ensure) '
            'echo \'{"ok":true,"reused":true}\';; *) echo \'{}\';; esac; }\n'
            'agent_port_open() { return 0; }\nagent_rpc_listed() { return 0; }\n')
    text = text.replace("trap stop_started_rpc EXIT\n", stub + "trap stop_started_rpc EXIT\n", 1)
    path = tmp_path / "start.sh"
    path.write_text(text)
    return path, calls


@pytest.mark.skipif(sys.platform == "win32", reason="bash script")
def test_failed_load_stops_a_reused_rpc_server(tmp_path):
    import subprocess
    path, calls = _rpc_script(tmp_path, "/bin/false")
    r = subprocess.run(["bash", str(path), "5000"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "AGENT_TOKEN_AIBOX3": "x"})
    assert r.returncode == 1
    assert calls.read_text().split() == ["/rpc/ensure", "/rpc/stop"]
