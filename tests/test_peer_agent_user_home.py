"""Peer agent: the user's home and session for an agent running as SYSTEM (Windows).

No Windows calls run here: winuser's SYSTEM detection and process start are patched.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "peer_agent"))

from llama_peer_agent import custom, files, winuser  # noqa: E402
from llama_peer_agent.config import AgentConfig  # noqa: E402


def _cfg(tmp_path, **kw):
    return AgentConfig(token="t", state_dir=str(tmp_path / "state"), **kw)


def test_not_system_off_windows():
    assert winuser.is_system() is False or os.name == "nt"


def test_user_home_defaults_to_the_agents_own(tmp_path, monkeypatch):
    monkeypatch.delenv("PEER_AGENT_USER_HOME", raising=False)
    monkeypatch.setattr(winuser, "console_user_home", lambda: None)
    assert winuser.user_home(_cfg(tmp_path)) == Path.home()


def test_tilde_and_userprofile_mean_the_user_home(tmp_path, monkeypatch):
    home = tmp_path / "Users" / "someone"
    (home / "cascade-engine").mkdir(parents=True)
    cfg = _cfg(tmp_path, user_home=str(home))
    for raw in ("~/cascade-engine", "%USERPROFILE%/cascade-engine", "$env:USERPROFILE/cascade-engine"):
        assert files._path(cfg, raw) == (home / "cascade-engine").resolve()
    # the user home is an allowed root; other places stay refused
    assert files.stat(cfg, str(home / "cascade-engine"))["is_dir"] is True
    with pytest.raises(files.AgentFileError):
        files._path(cfg, str(tmp_path / "elsewhere"))


def test_system_agent_uses_the_console_users_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("PEER_AGENT_USER_HOME", raising=False)
    home = tmp_path / "Users" / "someone"
    home.mkdir(parents=True)
    monkeypatch.setattr(winuser, "console_user_home", lambda: str(home))
    assert files._path(_cfg(tmp_path), "~/x") == (home / "x").resolve()


def test_custom_start_as_user_on_a_system_agent(tmp_path, monkeypatch):
    script = tmp_path / "stage.cmd"
    script.write_text("@echo off\n")
    seen = {}
    monkeypatch.setattr(custom, "stop", lambda *a, **k: {})
    monkeypatch.setattr(winuser, "is_system", lambda: True)
    monkeypatch.setattr(winuser, "popen_as_user", lambda cmd, cwd, log: seen.update(cmd=cmd, cwd=cwd, log=log) or 4242)
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **k: pytest.fail("started as the agent's account"))
    out = custom.start(_cfg(tmp_path), str(script), 51153, log=str(tmp_path / "s.log"), as_user=True)
    assert out == {"pid": 4242, "port": 51153, "log": str(tmp_path / "s.log"), "as_user": True}
    assert seen["cwd"] == str(tmp_path) and seen["log"] == str(tmp_path / "s.log")
    assert custom._pid_path(_cfg(tmp_path), 51153).read_text() == "4242"


def test_custom_start_as_user_is_a_no_op_for_a_user_agent(tmp_path, monkeypatch):
    script = tmp_path / "stage.sh"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(custom, "stop", lambda *a, **k: {})
    monkeypatch.setattr(winuser, "is_system", lambda: False)
    monkeypatch.setattr(winuser, "popen_as_user", lambda *a: pytest.fail("as_user path on a user agent"))

    class P:
        pid = 777
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **k: P())
    out = custom.start(_cfg(tmp_path), str(script), 51154, log=str(tmp_path / "s.log"), as_user=True)
    assert out["pid"] == 777 and "as_user" not in out


def test_client_sends_as_user_only_when_asked(monkeypatch):
    import agent_client
    sent = []
    monkeypatch.setattr(agent_client, "_request", lambda m, meth, path, body=None, timeout=0: sent.append(body) or {})
    agent_client.custom_start({"name": "w"}, script="C:\\s.cmd", port=51000)
    agent_client.custom_start({"name": "w"}, script="C:\\s.cmd", port=51000, as_user=True)
    assert "as_user" not in sent[0] and sent[1]["as_user"] is True


def test_custom_start_log_must_sit_next_to_its_script(tmp_path, monkeypatch):
    (tmp_path / "s").mkdir()
    script = tmp_path / "s" / "stage.sh"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(custom, "stop", lambda *a, **k: {})
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **k: pytest.fail("started with a bad log path"))
    for bad in (str(tmp_path / "elsewhere.log"), str(tmp_path / "s" / ".." / "x.log"), "s.log"):
        with pytest.raises(custom.AgentCustomError, match="log must be"):
            custom.start(_cfg(tmp_path), str(script), 51155, log=bad)


def test_windows_agent_restarts_through_its_scheduled_task(monkeypatch):
    import types
    from llama_peer_agent import server as agent_server
    cmd = agent_server.windows_restart_command(r"C:\Program Files\A\llama-peer-agent.exe", "0.0.0.0", 8198, "LlamaPeerAgent")
    assert 'schtasks /Run /TN "LlamaPeerAgent"' in cmd and cmd.index("ping") < cmd.index("schtasks")
    assert '|| start "" "C:\\Program Files\\A\\llama-peer-agent.exe" --host 0.0.0.0 --port 8198' in cmd
    spawned, exited = [], []
    def popen(args, creationflags=0, **kw):
        if creationflags & 0x01000000:
            raise OSError("job does not allow breakaway")
        spawned.append((args, creationflags))
    monkeypatch.setattr(agent_server.subprocess, "Popen", popen)
    monkeypatch.setattr(agent_server.os if hasattr(agent_server, "os") else __import__("os"), "_exit", lambda c: exited.append(c))
    agent_server.restart_windows_agent(types.SimpleNamespace(host="0.0.0.0", port=8198))
    assert spawned and spawned[0][0][:2] == ["cmd.exe", "/c"] and exited == [0]
