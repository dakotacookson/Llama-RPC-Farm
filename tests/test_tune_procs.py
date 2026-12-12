import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest  # noqa: E402

import tune_procs  # noqa: E402


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("LLAMA_TUNE_PROCS", str(tmp_path / "tune-procs.json"))


def _group(argv0):
    """a process group whose leader's command line contains argv0 (as a tune's bash/llama process would)"""
    return subprocess.Popen(["bash", "-c", f"exec -a {argv0} sleep 300"], start_new_session=True)


def _alive(p):
    return p.poll() is None


def test_kill_all_stops_a_recorded_tune_process_group():
    p = _group("llama-cascade-server")
    try:
        time.sleep(0.3)
        tune_procs.track_local("m", p.pid)
        out = tune_procs.kill_all(log=lambda m: None)
        p.wait(timeout=15)
        assert not _alive(p) and out[0]["stopped"] is True
        assert tune_procs._load() == []
    finally:
        if _alive(p):
            p.kill()


def test_a_pid_that_is_no_longer_ours_is_left_alone():
    p = _group("not-ours-anymore")
    try:
        time.sleep(0.3)
        tune_procs.track_local("m", p.pid)
        out = tune_procs.kill_all(log=lambda m: None)
        assert _alive(p) and out[0]["stopped"] is False
    finally:
        p.kill()
        p.wait()


def test_finished_processes_are_dropped_and_peers_are_stopped_through_their_agent(monkeypatch):
    import cascade_launch
    import config_loader as cfg
    tune_procs.track_local("m", 123456)
    tune_procs.untrack_local(123456)
    tune_procs.track_peer("m", "winbox", 51234, cascade_launch.PROBE_MATCH)
    tune_procs.track_peer("m", "gone", 51235, cascade_launch.PROBE_MATCH)
    tune_procs.untrack_peer("gone", 51235)
    monkeypatch.setattr(cfg.machines, "all", lambda: [{"name": "winbox", "os": "windows"}])
    calls = []
    monkeypatch.setattr(cascade_launch, "stop_on_peer", lambda peer, port, mid, match: calls.append(
        (peer["name"], port, mid, match)) or {"ok": True})
    out = tune_procs.kill_all(log=lambda m: None)
    assert calls == [("winbox", 51234, "m", cascade_launch.PROBE_MATCH)] and out[0]["stopped"] is True
