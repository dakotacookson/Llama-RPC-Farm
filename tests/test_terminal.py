"""Agent terminal route: cwd confinement, agent allowlist, env hygiene.

These exercise only the pure helpers — no PTY is spawned and no live host
is contacted, so the suite stays fast and safe anywhere.
"""
import os

import pytest

from routes import terminal


def test_cwd_within_root(tmp_path):
    sub = tmp_path / "project"
    sub.mkdir()
    assert terminal._resolve_cwd(str(sub), [str(tmp_path)]) == os.path.realpath(sub)


def test_cwd_blank_uses_first_root(tmp_path):
    assert terminal._resolve_cwd("", [str(tmp_path)]) == os.path.realpath(tmp_path)


def test_cwd_rejects_outside_root(tmp_path):
    inside = tmp_path / "a"
    outside = tmp_path / "b"
    inside.mkdir()
    outside.mkdir()
    with pytest.raises(ValueError, match="outside"):
        terminal._resolve_cwd(str(outside), [str(inside)])


def test_cwd_rejects_missing_directory(tmp_path):
    with pytest.raises(ValueError):
        terminal._resolve_cwd(str(tmp_path / "nope"), [str(tmp_path)])


def test_config_agents_and_defaults(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    monkeypatch.delenv("FARM_TERMINAL_DISABLE", raising=False)
    cfg = terminal._config()
    assert cfg["enabled"] is True
    assert cfg["agents"]["opencode"] == ["opencode"]
    # bare `hermes` is the web dashboard; the TUI is `hermes chat`
    assert cfg["agents"]["hermes"] == ["hermes", "chat"]


def test_config_disable_env(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    monkeypatch.setenv("FARM_TERMINAL_DISABLE", "1")
    assert terminal._config()["enabled"] is False


def test_config_roots_env(monkeypatch, tmp_path):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    monkeypatch.setenv("FARM_TERMINAL_ROOTS", str(tmp_path))
    assert terminal._config()["roots"] == [os.path.realpath(tmp_path)]


def test_spawn_env_strips_farm_secrets(monkeypatch):
    monkeypatch.setenv("FARM_SECRET_KEY", "secret")
    monkeypatch.setenv("HF_TOKEN_ENC", "enc")
    monkeypatch.setenv("SOME_NORMAL_VAR", "ok")
    env = terminal._spawn_env()
    assert "FARM_SECRET_KEY" not in env
    assert "HF_TOKEN_ENC" not in env
    assert env["SOME_NORMAL_VAR"] == "ok"
    assert env["TERM"] == "xterm-256color"


@pytest.mark.skipif(not terminal._PTY_OK, reason="POSIX PTY only")
def test_websocket_streams_pty_output(monkeypatch):
    """Route accepts an admin, spawns the allowlisted agent, and streams the
    PTY bytes after the hello frame."""
    import access
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(access, "is_admin", lambda r=None: True)
    monkeypatch.setattr(access, "first_run", lambda: False)
    monkeypatch.setattr(terminal, "_config", lambda: {
        "enabled": True,
        "agents": {"echo": ["/bin/sh", "-c", "printf 'ws-hello'; sleep 0.3"]},
        "roots": ["/tmp"],
        "idle": 3600,
    })
    app = FastAPI()
    app.include_router(terminal.router)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/terminal?agent=echo&cwd=/tmp") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            assert hello["agent"] == "echo"
            assert ws.receive_bytes() == b"ws-hello"


def test_official_install_defaults(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    cfg = terminal._config()
    assert "opencode.ai/install" in " ".join(cfg["install"]["opencode"]["command"])
    assert "hermes-agent.nousresearch.com/install.sh" in " ".join(
        cfg["install"]["hermes"]["command"])


def test_agent_info_marks_missing_but_installable(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    monkeypatch.setattr(terminal, "_find_exe", lambda name: None)
    info = terminal._agent_info("opencode", terminal._config())
    assert info["installed"] is False
    assert info["install"]["available"] is True
    assert "opencode.ai" in info["install"]["url"]


def test_popular_agents_present_connect_only(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    cfg = terminal._config()
    for a in ("openclaw", "pi", "claude", "codex", "gemini", "aider",
              "goose", "crush", "amp", "qwen", "cursor-agent"):
        assert a in cfg["agents"]
        # connect-only: a docs link but no auto-install command
        assert not cfg["install"][a].get("command")
        assert cfg["install"][a]["url"]
    # the two with official installers keep them
    assert cfg["install"]["opencode"].get("command")
    assert cfg["install"]["hermes"].get("command")


def test_agent_label_and_no_installer(monkeypatch):
    monkeypatch.setattr(terminal, "_settings", lambda: {})
    monkeypatch.setattr(terminal, "_find_exe", lambda name: None)
    info = terminal._agent_info("pi", terminal._config())
    assert info["label"] == "Pi"
    assert info["installed"] is False
    assert info["install"]["available"] is False
    assert info["install"]["url"]


def test_status_reports_posix_only_reason(monkeypatch):
    monkeypatch.setattr(terminal, "_PTY_OK", False)
    monkeypatch.setattr(terminal, "_config", lambda: {
        "enabled": True, "roots": ["/tmp"], "agents": {},
    })
    out = terminal._status_payload()
    assert out["enabled"] is False
    assert out["pty"] is False
    assert "POSIX" in out["reason"]
    assert "Windows" in out["reason"]
