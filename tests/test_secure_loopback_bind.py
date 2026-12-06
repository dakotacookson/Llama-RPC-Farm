"""Secure RPC (mTLS) mode: peer ggml-rpc-server and remote-local
llama-server listen on loopback only, and the farm reaches them through the
per-peer tunnel. Regression for the audit finding that both stayed on
0.0.0.0 (unauthenticated) even with rpc_security: mtls."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "peer_agent"))

from llama_peer_agent.config import AgentConfig  # noqa: E402
from llama_peer_agent import processes as p  # noqa: E402


class _Proc:
    pid = 9
    def poll(self):
        return None


def _capture(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(p.subprocess, "Popen",
                        lambda args, **k: seen.append(list(args)) or _Proc())
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    return AgentConfig(token="t", state_dir=str(tmp_path),
                       log_dir=str(tmp_path)), seen


def _host(args, flag):
    return args[args.index(flag) + 1]


def test_rpc_server_binds_loopback_when_secure(monkeypatch, tmp_path):
    c, seen = _capture(monkeypatch, tmp_path)
    monkeypatch.setattr(p, "rpc_binary", lambda c: "/bin/ggml-rpc-server")
    monkeypatch.setattr(p, "stop_rpc_port", lambda c, port: None)
    monkeypatch.setattr(p, "_read_state", lambda c, port: "")
    monkeypatch.setattr(p, "_port_open", lambda port: False)
    monkeypatch.setattr(p.tls, "ensure_proxy", lambda c, port: {})
    p.ensure_rpc(c, 51001, [], {}, secure=True)
    p.ensure_rpc(c, 51002, [], {})
    assert _host(seen[0], "-H") == "127.0.0.1"
    assert _host(seen[1], "-H") == "0.0.0.0"


def test_secure_restarts_a_lan_bound_rpc_server(monkeypatch, tmp_path):
    # state written by a non-secure start must not be reused in secure mode
    c, seen = _capture(monkeypatch, tmp_path)
    monkeypatch.setattr(p, "rpc_binary", lambda c: "/bin/ggml-rpc-server")
    stopped = []
    monkeypatch.setattr(p, "stop_rpc_port", lambda c, port: stopped.append(port))
    monkeypatch.setattr(p, "_read_state", lambda c, port: "default")
    monkeypatch.setattr(p, "_port_open", lambda port: True)
    monkeypatch.setattr(p.tls, "ensure_proxy", lambda c, port: {})
    res = p.ensure_rpc(c, 51003, [], {}, secure=True)
    assert stopped == [51003] and not res.get("reused")


def test_llama_server_binds_loopback_when_secure(monkeypatch, tmp_path):
    c, seen = _capture(monkeypatch, tmp_path)
    monkeypatch.setattr(p, "llama_binary", lambda c: "/bin/llama-server")
    monkeypatch.setattr(p, "list_llama_processes", lambda: [])
    monkeypatch.setattr(p, "_port_open", lambda port: False)
    p.start_llama(c, 52001, ["-m", "/x"], {}, "k", secure=True)
    p.start_llama(c, 52002, ["-m", "/x"], {}, "k2")
    assert _host(seen[0], "--host") == "127.0.0.1"
    assert _host(seen[1], "--host") == "0.0.0.0"


def test_rpc_tls_http_routes_are_reset_per_plan():
    import rpc_tls
    rpc_tls.reset_http_routes()
    rpc_tls.add_http_route("10.0.0.5", 52010)
    assert ("10.0.0.5", 52010) in rpc_tls._HTTP_ROUTES
    rpc_tls.reset_http_routes()
    assert rpc_tls._HTTP_ROUTES == set()


# ---------------- swap push backup hygiene ----------------

def test_backup_skips_unchanged_sidecar_and_prunes(tmp_path, monkeypatch):
    import swap_manager
    monkeypatch.setattr(swap_manager.local_node, "is_local", lambda h: True)
    cfgp = tmp_path / "config.yaml"
    cfgp.write_text("a: 1\n")
    host = {"name": "m"}
    # unchanged content -> no backup
    assert swap_manager._backup_host_file(host, str(cfgp), "1", "a: 1\n") is None
    # secrets sidecar never backed up
    side = tmp_path / swap_manager.SIDECAR_NAME
    side.write_text("AGENT_TOKEN_X=secret\n")
    assert swap_manager._backup_host_file(host, str(side), "1", "new") is None
    # changed content -> backup, pruned to keep N
    monkeypatch.setattr(swap_manager, "_BACKUPS_KEEP", 3)
    for i in range(6):
        assert swap_manager._backup_host_file(
            host, str(cfgp), f"2026010{i}-000000", f"b: {i}\n")
    baks = sorted(p.name for p in tmp_path.iterdir() if ".bak-" in p.name)
    assert baks == ["config.yaml.bak-20260103-000000",
                    "config.yaml.bak-20260104-000000",
                    "config.yaml.bak-20260105-000000"]
