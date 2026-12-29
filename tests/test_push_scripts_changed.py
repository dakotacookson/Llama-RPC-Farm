"""Boot reconcile must not bounce llama-swap when the push changed nothing.

push_scripts() used to report every target in "written" even when
_write_host skipped a byte-identical file, so app startup always reloaded
the daemon (and unloaded every model). "changed" lists only real rewrites.
"""
import os

import swap_manager as sm


def _host():
    return {"name": "local", "os": "linux", "ip": "127.0.0.1"}


def test_write_host_reports_skip_and_write(tmp_path, monkeypatch):
    monkeypatch.setattr(sm.local_node, "is_local", lambda h: True)
    p = tmp_path / "f.txt"
    assert sm._write_host(_host(), str(p), "a") is True
    mtime = os.stat(p).st_mtime_ns
    assert sm._write_host(_host(), str(p), "a") is False
    assert os.stat(p).st_mtime_ns == mtime
    assert sm._write_host(_host(), str(p), "b") is True
    assert p.read_text() == "b"


def test_remote_write_counts_as_written(monkeypatch):
    monkeypatch.setattr(sm.local_node, "is_local", lambda h: False)
    calls = []
    monkeypatch.setattr(sm.agent_client, "file_write",
                        lambda *a, **k: calls.append(a))
    assert sm._write_host(_host(), "/x/y", "z") is True
    assert calls


def test_boot_reconcile_gates_on_changed():
    src = open(os.path.join(os.path.dirname(__file__), "..", "src", "app.py"),
               encoding="utf-8").read()
    assert 'report.get("changed") and _sm.status().get("running")' in src
    assert 'report.get("written") and _sm.status().get("running")' not in src
