"""Unit tests for the farmctl CLI (src/farmctl.py).

farmctl is API-only: every test substitutes Client.request so no app or
network is touched. These pin the wire contracts (paths + payloads), the
redaction behavior of snapshots, and the human/JSON output shapes.
"""
import json
import os

import pytest

import farmctl


def _fake(request_map, calls=None):
    """Build a Client.request stand-in keyed by (method, path)."""
    calls = calls if calls is not None else []

    def request(self, method, path, body=None, timeout=None):
        calls.append({"method": method, "path": path, "body": body,
                      "timeout": timeout})
        key = (method, path)
        value = request_map.get(key, request_map.get(path))
        if isinstance(value, Exception):
            raise value
        if callable(value):
            return value()
        if value is None:
            raise AssertionError(f"unexpected request: {method} {path}")
        return value

    return request, calls


MACHINES = [
    {"name": "m1", "role": "master", "os": "linux"},
    {"name": "m2", "role": "peer", "os": "linux"},
]
STATS = {
    "data": [
        {"name": "m1", "status": "online", "rpc_running": True,
         "cpu_pct": 12.5, "cores": 8, "ram_used_gb": 4, "ram_total_gb": 32,
         "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 3080",
                   "util": 50, "mem_used_gb": 8, "mem_total_gb": 12,
                   "temp": 60}]},
        {"name": "m2", "status": "offline", "rpc_running": False,
         "cpu_pct": 0, "cores": 4, "ram_used_gb": 1, "ram_total_gb": 16,
         "gpus": []},
    ],
    "totals": {"vram": {"used": 8, "total": 12, "pct": 66.7},
               "ram": {"used": 5, "total": 48, "pct": 10.4},
               "cpu": {"pct": 8.3, "busy": 0.7, "total": 12}},
}
SWAP_UP = {"running": True, "host": "m1", "port": 8080}
LOADED = {"loaded": ["model-a"], "running": True}


def test_status_renders_cluster(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/machines": MACHINES,
        "/api/stats": STATS,
        "/api/swap/status": SWAP_UP,
        "/api/swap/loaded": LOADED,
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "llama-swap: UP" in out
    assert "m1" in out and "m2" in out
    assert "Totals:" in out
    assert "model-a" in out
    assert any(c["path"] == "/api/stats" for c in calls)


def test_status_json_and_flags_after_subcommand(monkeypatch, capsys):
    fake, _ = _fake({
        "/api/machines": MACHINES,
        "/api/stats": STATS,
        "/api/swap/status": SWAP_UP,
        "/api/swap/loaded": LOADED,
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["swap"]["running"] is True
    assert data["machines"][0]["name"] == "m1"
    assert data["stats"]["totals"]["vram"]["total"] == 12


def test_doctor_ok_and_issues(monkeypatch, capsys):
    ready = {"ready_all": True, "machines": {
        "m1": {"machine": "m1", "ready": True, "local": True,
               "is_swap_host": True,
               "agent": {"ok": True, "version": "2.0.3"},
               "llama_cpp": {"installed": True, "version": "0.9.0",
                             "path": "/bin/llama-server"},
               "llama_rpc": {"installed": True, "path": "/bin/rpc"},
               "llama_swap": {"installed": True, "path": "/bin/swap",
                              "required": True}},
    }}
    fake, _ = _fake({
        "/api/readiness": ready,
        "/api/swap/status": SWAP_UP,
        "/api/machines": MACHINES,
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "RESULT: OK" in out
    assert "llama.cpp" in out and "rpc" in out

    bad = {"ready_all": False, "machines": {
        "m2": {"machine": "m2", "ready": False,
               "agent": {"ok": False, "error": "auth failed"},
               "llama_cpp": {"installed": False, "error": "missing"},
               "llama_rpc": {"installed": False},
               "llama_swap": {"installed": False, "required": False}}}}
    fake, _ = _fake({
        "/api/readiness": bad,
        "/api/swap/status": {"running": False, "error": "down"},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out
    assert "auth failed" in out
    assert "down" in out


def test_snapshot_redacts_and_writes(monkeypatch, tmp_path):
    mach = [{"name": "m1", "password": "hunter2",
             "_agent_token": "secret-token", "agent_token_set": True}]
    responses = {
        "/api/machines": mach,
        "/api/models?full=1": [{"model_id": "m", "flags": {}}],
        "/api/rpc-map": {"m": {}},
        "/api/swap/settings": {"binary": "llama-swap"},
        "/api/swap/status": SWAP_UP,
        "/api/swap/loaded": LOADED,
        "/api/stats": STATS,
        "/api/settings": {"engine": "llama_cpp", "hf_token_set": True},
    }
    fake, calls = _fake(responses)
    monkeypatch.setattr(farmctl.Client, "request", fake)
    out_file = tmp_path / "snap.json"
    assert farmctl.main(["snapshot", "--fast", "--out", str(out_file)]) == 0
    raw = out_file.read_text()
    assert "hunter2" not in raw
    assert "secret-token" not in raw
    assert (out_file.stat().st_mode & 0o777) == 0o600
    data = json.loads(raw)
    assert data["farmctl_snapshot"] == 1
    assert data["data"]["machines"][0]["agent_token_set"] is True
    # --fast skips readiness
    assert not any(c["path"] == "/api/readiness" for c in calls)


def test_snapshot_stdout_and_section_errors(monkeypatch, capsys):
    responses = {
        "/api/machines": MACHINES,
        "/api/models?full=1": farmctl.FarmError("boom"),
        "/api/rpc-map": {},
        "/api/swap/settings": {},
        "/api/swap/status": SWAP_UP,
        "/api/swap/loaded": LOADED,
        "/api/stats": STATS,
        "/api/settings": {},
    }
    fake, _ = _fake(responses)
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["snapshot", "--fast", "--out", "-"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "machines" in data["data"]
    assert "models" in data["errors"]


def test_start_daemon_prints_report(monkeypatch, capsys):
    report = {"host": "m1", "port": 8080, "port_rolled": False,
              "failed": False,
              "steps": [{"step": "generate"}, {"step": "swap:start"}],
              "warnings": ["m2: no models"]}
    fake, calls = _fake({"/api/swap/launch": report})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["start"]) == 0
    out = capsys.readouterr().out
    assert "start: OK" in out
    assert "swap:start" in out
    assert "m2: no models" in out
    assert calls[0]["body"] == {}


def test_start_failure_uses_step_report(monkeypatch, capsys):
    report = {"host": "m1", "failed": True,
              "steps": [{"step": "swap:start", "error": "unit failed"}]}

    def request(self, method, path, body=None, timeout=None):
        # NOTE: the request-body parameter shadows a local named `body`;
        # use `report` so the exception carries the step report.
        raise farmctl.FarmHTTPError(500, report, "http://x/api/swap/launch")

    monkeypatch.setattr(farmctl.Client, "request", request)
    assert farmctl.main(["start"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  swap:start: unit failed" in out
    assert "start: FAILED" in out


def test_launch_requires_model():
    # A bare `launch` must not imply "load every model" — start the daemon
    # with `start`, load one model with `launch --model`.
    with pytest.raises(SystemExit) as exc:
        farmctl.main(["launch"])
    assert exc.value.code == 2


def test_launch_model_uses_swap_load(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/swap/load/model--v1": {"ok": True, "model": "model--v1",
                                     "elapsed_s": 12.3, "preview": "hi"},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["launch", "--model", "model--v1"]) == 0
    assert calls[0]["path"] == "/api/swap/load/model--v1"
    assert "loaded model--v1" in capsys.readouterr().out


def test_unreachable_app_is_actionable(monkeypatch, capsys):
    def request(self, method, path, body=None, timeout=None):
        raise farmctl.FarmError("cannot reach http://127.0.0.1:8199 (refused)")

    monkeypatch.setattr(farmctl.Client, "request", request)
    assert farmctl.main(["status"]) == 1
    err = capsys.readouterr().err
    assert "cannot reach" in err


def test_stop_prints_daemon_and_machines(monkeypatch, capsys):
    result = {"host": "m1", "stopped": True, "detail": "",
              "machines": [{"name": "m1", "killed": True},
                           {"name": "m2", "killed": False}]}
    fake, calls = _fake({"/api/swap/stop": result})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["stop"]) == 0
    out = capsys.readouterr().out
    assert "stopped" in out
    assert "m1: stopped" in out
    assert "m2: left running" in out
    assert calls[0]["path"] == "/api/swap/stop"


def test_stop_failure_exit(monkeypatch, capsys):
    fake, _ = _fake({"/api/swap/stop": {"host": "m1", "stopped": False}})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["stop"]) == 1
    assert "NOT stopped" in capsys.readouterr().out


def test_unload_ok_and_failure(monkeypatch, capsys):
    fake, calls = _fake({"/api/swap/evict/model--v1": {"ok": True}})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["unload", "model--v1"]) == 0
    assert calls[0]["path"] == "/api/swap/evict/model--v1"
    assert "unloaded model--v1" in capsys.readouterr().out

    fake, _ = _fake({"/api/swap/evict/model": {"ok": False,
                                               "error": "not loaded"}})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["unload", "model"]) == 1
    assert "not loaded" in capsys.readouterr().out


def test_models_lists_variants_and_json(monkeypatch, capsys):
    models = [{
        "model_id": "base", "servers": ["m1", "m2"],
        "tensor_split_mode": "fit",
        "flags": {"ctx-size": 32768},
        "variants": [{"label": "small", "servers": ["m1"],
                      "flags": {"ctx-size": 8192}}],
    }]
    fake, _ = _fake({"/api/models": models})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "MODEL" in out and "SERVERS" in out
    assert "base" in out
    assert "base--small" in out
    assert "8192" in out

    assert farmctl.main(["models", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["model_id"] == "base"


def test_subcommand_help_does_not_crash(capsys):
    # A shared parent parser uses SUPPRESS defaults so flags work before or
    # after the subcommand; help must not interpolate %(default)s (argparse
    # drops it), which used to raise KeyError: 'default'.
    with pytest.raises(SystemExit) as exc:
        farmctl.main(["status", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--url" in out and "--json" in out


def test_snapshot_redacts_nested_tokens():
    redacted = farmctl._redact({
        "machines": [{"name": "m1", "_agent_token": "x",
                      "agent_token_set": True,
                      "nested": {"hf_token": "y", "note": "keep"}}],
    })
    machine = redacted["machines"][0]
    assert "_agent_token" not in machine
    assert "hf_token" not in machine["nested"]
    assert machine["agent_token_set"] is True
    assert machine["nested"]["note"] == "keep"


def test_client_builds_fresh_opener_per_request(monkeypatch):
    built = []

    class _Resp:
        headers = {"Content-Type": "application/json"}

        def read(self, n=-1):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            return _Resp()

    def make_opener():
        built.append(1)
        return _Opener()

    monkeypatch.setattr(farmctl, "_opener", make_opener)
    client = farmctl.Client("http://example")
    assert client.get("/a") == {"ok": True}
    assert client.get("/b") == {"ok": True}
    assert len(built) == 2  # no shared opener across (possibly threaded) calls


def test_tune_status_start_and_defaults(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/models/m1/tune/status": {"state": "done", "ok": True,
                                        "winner": {"tps": 42}},
        "/api/models/m1/tune/start": {"state": "running"},
        "/api/models/m1/tune/defaults": {"saved": "m1"},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["tune", "m1"]) == 0
    assert "tune m1: done" in capsys.readouterr().out
    assert farmctl.main(["tune", "m1", "--start", "--target-tps", "25",
                         "--keep-mtp"]) == 0
    start = [c for c in calls if c["path"].endswith("/tune/start")][0]
    assert start["body"]["target_tps"] == 25
    assert start["body"]["try_mtp_off"] is False
    assert farmctl.main(["tune", "m1", "--defaults"]) == 0


def test_assistant_config_warm_and_memory(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/assistant/config": {"chat": ["m1"]},
        "/api/assistant/chats": {"chats": []},
        "/api/assistant/warm": {"ok": True},
        "/api/assistant/memory/ensure": {"collection": "u-assistant-farm"},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["assistant", "--config"]) == 0
    assert "chat" in capsys.readouterr().out
    assert farmctl.main(["assistant", "--chats"]) == 0
    assert farmctl.main(["assistant", "--warm", "m1"]) == 0
    warm = [c for c in calls if c["path"] == "/api/assistant/warm"][0]
    assert warm["body"] == {"models": ["m1"]}
    assert farmctl.main(["assistant", "--memory", "ensure"]) == 0


def test_terminal_status_and_exec(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/addons/terminal/status": {"container": {"running": True}},
        "/api/addons/terminal/exec": {"status": 200,
                                       "result": {"output": ["ok\n"]}},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["terminal"]) == 0
    assert "running" in capsys.readouterr().out
    assert farmctl.main(["terminal", "--exec", "pwd", "--cwd", "/tmp",
                         "--session", "s1"]) == 0
    ex = [c for c in calls if c["path"].endswith("/terminal/exec")][0]
    assert ex["body"] == {"command": "pwd", "cwd": "/tmp",
                          "session_id": "s1", "timeout": 30}


def test_addons_compatibility_and_machine_group_actions(monkeypatch, capsys):
    fake, calls = _fake({
        "/api/addons/compatibility": {"platform": "linux", "addons": []},
        "/api/machines": [{"name": "m1"}],
        "/api/machines/m1": {"remaining": []},
        "/api/groups": [{"name": "g1"}],
        "/api/groups/g1": {"remaining": []},
    })
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["addons", "--compatibility"]) == 0
    assert "linux" in capsys.readouterr().out
    assert farmctl.main(["machine", "list"]) == 0
    assert farmctl.main(["machine", "delete", "--name", "m1"]) == 0
    assert farmctl.main(["groups", "list"]) == 0
    assert farmctl.main(["groups", "delete", "--name", "g1"]) == 0
    assert any(c["method"] == "DELETE" and c["path"] == "/api/machines/m1"
               for c in calls)
    assert any(c["method"] == "DELETE" and c["path"] == "/api/groups/g1"
               for c in calls)


def test_ask_streams_content(monkeypatch, capsys):
    class Resp:
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n'
            yield b'data: {"choices":[{"delta":{"content":"hello"}}]}\n'
            yield b'data: [DONE]\n'
        def close(self):
            pass

    monkeypatch.setattr(farmctl.Client, "stream", lambda *a, **k: Resp())
    assert farmctl.main(["ask", "hi", "--model", "m1"]) == 0
    cap = capsys.readouterr()
    assert "hello" in cap.out
    assert "think" in cap.err


def test_deps_status_renders_host_report(monkeypatch, capsys):
    data = {
        "platform": "linux", "distro": "debian", "arch": "amd64",
        "deps": [
            {"id": "docker", "name": "Docker", "satisfied": False,
             "version": None, "reason": "Docker is not installed.",
             "install_command": "sudo apt-get install -y docker.io"},
            {"id": "python", "name": "Python", "satisfied": True,
             "version": "3.12.0", "reason": "", "install_command": None},
        ],
        "missing": ["docker"], "satisfied": False,
    }
    fake, _ = _fake({"/api/host-deps": data})
    monkeypatch.setattr(farmctl.Client, "request", fake)
    assert farmctl.main(["deps"]) == 0
    out = capsys.readouterr().out
    assert "host: linux/debian/amd64" in out
    assert "docker" in out and "MISSING" in out
    assert "apt-get" in out
    assert "python" in out and "ok" in out


class _NdjsonStream:
    def __init__(self, lines):
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


def test_deps_install_streams_ndjson(monkeypatch, capsys):
    events = [
        json.dumps({"event": "log", "message": "Docker: preparing"}).encode(),
        json.dumps({"event": "done", "ok": True, "id": "docker",
                    "status": {"satisfied": True}}).encode(),
    ]
    captured = {}

    def fake_stream(self, method, path, body=None, timeout=None):
        captured.update(method=method, path=path, body=body)
        return _NdjsonStream(events)

    monkeypatch.setattr(farmctl.Client, "stream", fake_stream)
    assert farmctl.main(["deps", "--install", "docker"]) == 0
    assert captured["method"] == "POST"
    assert captured["path"] == "/api/host-deps/docker/install"
    assert captured["body"] == {"dry_run": False}
    out = capsys.readouterr().out
    assert "Docker: preparing" in out
    assert "docker: OK" in out


def test_deps_install_dry_run_and_failure(monkeypatch, capsys):
    events = [
        json.dumps({"event": "log", "message": "$ winget install"}).encode(),
        json.dumps({"event": "done", "ok": False, "id": "node",
                    "dry_run": True}).encode(),
    ]
    captured = {}

    def fake_stream(self, method, path, body=None, timeout=None):
        captured.update(path=path, body=body)
        return _NdjsonStream(events)

    monkeypatch.setattr(farmctl.Client, "stream", fake_stream)
    assert farmctl.main(["deps", "--install", "node", "--dry-run"]) == 1
    assert captured["path"] == "/api/host-deps/node/install"
    assert captured["body"] == {"dry_run": True}
    out = capsys.readouterr().out
    assert "dry-run: no changes made" in out
    assert "node: FAILED" in out


SSO_CFG = {"enabled": False, "public_url": "", "redirect_base": "x",
           "groups": ["users"],
           "providers": [{"id": "google", "type": "oidc", "enabled": False,
                          "issuer": "https://accounts.google.com",
                          "client_secret_set": True}]}


def test_sso_status_and_toggle(monkeypatch, capsys):
    calls = []
    req, calls = _fake({("GET", "/api/auth/sso/config"): SSO_CFG,
                        ("POST", "/api/auth/sso/config"):
                            dict(SSO_CFG, enabled=True)}, calls)
    monkeypatch.setattr(farmctl.Client, "request", req)
    assert farmctl.main(["sso", "status"]) == 0
    out = capsys.readouterr().out
    assert "single sign-on: off" in out and "google" in out
    assert farmctl.main(["sso", "enable", "--provider", "google"]) == 0
    body = calls[-1]["body"]
    assert calls[-1]["path"] == "/api/auth/sso/config"
    assert body["enabled"] is True and body["providers"][0]["enabled"]
    # secrets are never round-tripped through the CLI
    assert "client_secret_set" not in body["providers"][0]
    assert "client_secret" not in body["providers"][0]


def test_sso_test_requires_provider(monkeypatch, capsys):
    req, calls = _fake({("POST", "/api/auth/sso/google/test"):
                        {"ok": False, "checks": ["x"]}})
    monkeypatch.setattr(farmctl.Client, "request", req)
    assert farmctl.main(["sso", "test"]) == 1
    assert farmctl.main(["sso", "test", "--provider", "google"]) == 1
    assert calls[-1]["method"] == "POST"
