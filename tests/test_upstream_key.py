"""The farm's model-server key: every llama-server it launches requires it, the gateway sends it,
and the caller's own credentials never travel past the gateway."""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest
from starlette.testclient import TestClient

import swap_gateway as gw
import swap_manager

KEY = "sk-farm-up-test-0123456789"
CALLER = "sk-caller-own-key-000000000000000"


class _Resp:
    status_code = 200
    headers = {"content-type": "application/json"}

    async def aread(self):
        return b'{"choices":[]}'

    async def aclose(self):
        pass

    async def aiter_bytes(self):
        yield b'{"choices":[]}'


class _Client:
    def __init__(self):
        self.sent = []

    def build_request(self, method, url, **kw):
        self.sent.append(kw)
        return object()

    async def send(self, *a, **kw):
        return _Resp()


def test_the_gateway_sends_the_farm_key_and_never_the_callers(monkeypatch):
    fake = _Client()
    monkeypatch.setattr(gw, "client", fake)
    monkeypatch.setattr(gw, "request_key_name", lambda r: "console")
    monkeypatch.setattr(gw, "_upstream_key", lambda: KEY)

    async def _canon(mid):
        return mid
    monkeypatch.setattr(gw, "canonical_model", _canon)
    r = TestClient(gw.app).post(
        "/v1/chat/completions?api_key=" + CALLER + "&stream=false",
        headers={"authorization": f"Bearer {CALLER}", "x-api-key": CALLER, "cookie": "farm_swap_key=" + CALLER},
        json={"model": "m1", "messages": []})
    assert r.status_code == 200
    kw = fake.sent[-1]
    hdrs = {k.lower(): v for k, v in kw["headers"].items()}
    assert hdrs["authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in hdrs and "cookie" not in hdrs
    assert CALLER not in json.dumps(hdrs) and CALLER not in str(kw["params"])
    assert ("stream", "false") in kw["params"]


def test_a_peer_launch_payload_holds_only_a_placeholder(monkeypatch):
    import config_loader
    import rpc_manager
    m = {"model_id": "x", "base_path": "/models/x.gguf", "servers": ["peer"]}
    peer = {"name": "peer", "ip": "192.0.2.5", "os": "linux"}
    monkeypatch.setattr(config_loader.machines, "get", lambda name: dict(peer) if name == "peer" else None)
    p = rpc_manager.remote_local_agent_payload(m, peer, 52001)
    assert p["env"]["LLAMA_API_KEY"] == swap_manager.UPSTREAM_KEY_PLACEHOLDER
    assert "sk-" not in json.dumps(p)


def _run_start(tmp_path, key):
    peer = {"name": "peer", "ip": "192.0.2.5", "os": "linux"}
    payload = tmp_path / "agent-x.json"
    payload.write_text(json.dumps({"port": 52001, "env": {"LLAMA_API_KEY": swap_manager.UPSTREAM_KEY_PLACEHOLDER}}))
    side = tmp_path / swap_manager.SIDECAR_NAME
    var = swap_manager._agent_token_var("peer")
    side.write_text(f"export {var}=agenttok\n" + (f"export {swap_manager.UPSTREAM_KEY_VAR}={key}\n" if key else ""))
    script = swap_manager._agent_llama_start_script(str(tmp_path), peer, 52001, "agent-x.json")
    script = script.split("_up=0")[0] + "exit 0\n"  # stop after the launch request
    (tmp_path / "start.sh").write_text(script)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sent = tmp_path / "sent.json"
    (bindir / "curl").write_text(f"#!/bin/bash\ncat > {sent}\necho '{{}}'\n")
    (bindir / "curl").chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    r = subprocess.run(["bash", str(tmp_path / "start.sh")], env=env, capture_output=True, text=True)
    return r, (sent.read_text() if sent.exists() else ""), payload.read_text()


def test_the_start_script_fills_the_key_in_only_as_it_sends(tmp_path):
    r, sent, on_disk = _run_start(tmp_path, KEY)
    assert r.returncode == 0, r.stderr
    assert json.loads(sent)["env"]["LLAMA_API_KEY"] == KEY
    assert KEY not in on_disk


def test_the_start_script_refuses_to_launch_without_the_key(tmp_path):
    r, sent, _ = _run_start(tmp_path, "")
    assert r.returncode == 1 and "model-server key missing" in r.stderr
    assert sent == ""


def test_the_vault_key_is_made_once_and_kept(monkeypatch, tmp_path):
    import secrets_vault as v
    store = {}
    monkeypatch.setattr(v, "_UPSTREAM_KEY", None)
    monkeypatch.delenv("FARM_UPSTREAM_KEY", raising=False)
    monkeypatch.delenv(v.UPSTREAM_KEY_ENV, raising=False)
    monkeypatch.setattr(v, "_env_file_value", lambda n: store.get(n, ""))
    monkeypatch.setattr(v, "set_env_value", lambda k, val: store.__setitem__(k, val))
    monkeypatch.setattr(v, "encrypt_value", lambda p: "enc:" + p)
    monkeypatch.setattr(v, "decrypt_value", lambda e: e[4:])
    k1 = v.upstream_key()
    assert k1.startswith("sk-farm-up-") and store[v.UPSTREAM_KEY_ENV] == "enc:" + k1
    monkeypatch.setattr(v, "_UPSTREAM_KEY", None)
    assert v.upstream_key() == k1
    # a vault it cannot read never mints a second key
    monkeypatch.setattr(v, "_UPSTREAM_KEY", None)
    monkeypatch.setattr(v, "decrypt_value", lambda e: e)
    store[v.UPSTREAM_KEY_ENV] = "gAAAAA" + "x" * 100
    assert v.upstream_key() == ""
    assert store[v.UPSTREAM_KEY_ENV].startswith("gAAAAA")
