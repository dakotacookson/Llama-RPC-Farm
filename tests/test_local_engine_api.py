"""local_omni and the standalone routes call these: a refactor of
local_engine must keep them (a missing exe() broke Omni installs)."""
import inspect

from farm_addons import local_engine, local_omni


def test_engine_api_used_by_omni_and_routes_exists():
    for name in ("exe", "find", "status", "chosen", "set_binary", "clear_binary",
                 "install_events", "hardware", "_download", "_hidden"):
        assert callable(getattr(local_engine, name, None)), name


def test_every_local_engine_call_in_local_omni_resolves():
    src = inspect.getsource(local_omni)
    import re
    for name in set(re.findall(r"local_engine\.([A-Za-z_]\w*)", src)):
        assert hasattr(local_engine, name), f"local_omni uses missing local_engine.{name}"


def _fake_server(tmp_path, build):
    import os, stat, sys
    d = tmp_path / f"b{build}"
    d.mkdir()
    exe = d / ("llama-server.exe" if os.name == "nt" else "llama-server")
    exe.write_text(f"#!{sys.executable}\nprint('version: 1.1.1-dev (build {build}, commit x)')\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def test_chosen_binary_is_validated_saved_and_wins(tmp_path, monkeypatch):
    import os
    if os.name == "nt":
        return  # the fake is a script; Windows needs a real .exe
    monkeypatch.setattr(local_engine, "base_dir", lambda: str(tmp_path / "engine"))
    monkeypatch.setattr(local_engine, "_candidates", lambda: [])
    monkeypatch.setattr(local_engine, "_devices_of", lambda exe: [])
    old, new = _fake_server(tmp_path, 11000), _fake_server(tmp_path, 12986)
    assert not local_engine.set_binary(str(tmp_path / "nope" / "llama-server"))["ok"]
    assert not local_engine.set_binary("/etc/hostname")["ok"], "only llama-server"
    r = local_engine.set_binary(old)
    assert not r["ok"] and "too old" in r["error"]
    assert local_engine.chosen() == "", "nothing saved when it fails"
    r = local_engine.set_binary(os.path.dirname(new))   # a folder works too
    assert r["ok"] and r["found"]["source"] == "chosen" and r["found"]["build"] == 12986
    assert local_engine.exe() == new
    os.remove(new)
    f = local_engine.find(fresh=True)
    assert f.get("missing_choice") == new and not f.get("ok")
    assert local_engine.clear_binary()["ok"] and local_engine.chosen() == ""


def test_agent_env_on_windows_keeps_what_node_and_claude_need(monkeypatch):
    """claude-agent-acp on Windows failed with Internal error (-32603): the
    Linux-only allowlist dropped USERPROFILE/APPDATA/SystemRoot."""
    import harness_local
    monkeypatch.setattr(harness_local.sys, "platform", "win32")
    for k, v in {"SystemRoot": r"C:\Windows", "USERPROFILE": r"C:\Users\u",
                 "APPDATA": r"C:\Users\u\AppData\Roaming", "PATHEXT": ".EXE",
                 "FARM_SALT": "secret", "OPENAI_API_KEY": "sk-x"}.items():
        monkeypatch.setenv(k, v)
    env = harness_local.child_env("/x/claude-agent-acp")
    assert env.get("SystemRoot") and env.get("USERPROFILE") and env.get("APPDATA") and env.get("PATHEXT")
    assert "FARM_SALT" not in env and "OPENAI_API_KEY" not in env, "secrets still filtered"
    assert "npm" in env["PATH"]
