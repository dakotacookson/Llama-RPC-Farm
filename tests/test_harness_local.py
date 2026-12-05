"""Farm-hosted ACP backend: detection + local transport round-trip."""
import asyncio
import sys

import assistant_acp
import harness_local

FAKE_AGENT = r'''
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        frame = json.loads(line)
    except Exception:
        continue
    method = frame.get("method")
    fid = frame.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": fid,
              "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": fid, "result": {"sessionId": "s1"}})
    elif method == "session/prompt":
        for chunk in ("hello ", "world"):
            send({"jsonrpc": "2.0", "method": "session/update",
                  "params": {"sessionId": "s1", "update": {
                      "sessionUpdate": "agent_message_chunk",
                      "content": {"type": "text", "text": chunk}}}})
        send({"jsonrpc": "2.0", "id": fid, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        send({"jsonrpc": "2.0", "id": fid, "result": {}})
    else:
        send({"jsonrpc": "2.0", "id": fid,
              "error": {"code": -32601, "message": "method not found"}})
'''


def test_local_transport_roundtrip(tmp_path):
    script = tmp_path / "fake_acp.py"
    script.write_text(FAKE_AGENT, encoding="utf-8")
    events = []

    async def run():
        transport = harness_local.LocalAcpTransport(
            [sys.executable, str(script)], cwd=str(tmp_path))
        acp = assistant_acp.AcpSession(
            transport.send, on_event=lambda ev: events.append(ev))
        await transport.start(acp.handle_frame)
        try:
            await acp.initialize()
            sid = await acp.new_session(str(tmp_path), mcp_servers=[])
            assert sid == "s1"
            await acp.prompt(sid, "hi")
        finally:
            await transport.close()

    asyncio.run(run())
    text = "".join(e.get("text", "") for e in events if e.get("type") == "text")
    assert text == "hello world"


def test_farm_mcp_server_shape_and_key():
    assert harness_local.farm_mcp_server("") == []
    srv = harness_local.farm_mcp_server("sk-farm-test")
    assert srv[0]["type"] == "http"
    assert srv[0]["url"].endswith("/mcp")
    assert srv[0]["headers"][0]["name"] == "Authorization"
    assert srv[0]["headers"][0]["value"] == "Bearer sk-farm-test"


def test_env_does_not_leak_farm_secrets(monkeypatch):
    monkeypatch.setenv("FARM_SECRET_KEY", "super-secret")
    monkeypatch.setenv("AGENT_TOKEN_ENC", "leak")
    env = harness_local.child_env(sys.executable)
    assert "FARM_SECRET_KEY" not in env
    assert "AGENT_TOKEN_ENC" not in env
    assert "PATH" in env
