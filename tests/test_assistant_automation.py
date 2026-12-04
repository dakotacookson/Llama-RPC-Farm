def test_automation_cron_lifecycle(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_automation as a
    j = a.save_job("owner-a", {
        "name": "nightly", "cron": "0 3 * * *", "target": "sandbox",
        "command": "echo ok", "timeout": 30,
    })
    assert j["name"] == "nightly"
    assert j["next_run"] > 0
    assert [x["id"] for x in a.list_jobs("owner-a")] == [j["id"]]
    assert a.list_jobs("owner-b") == []
    assert a.delete_job("owner-b", j["id"]) is False
    assert a.delete_job("owner-a", j["id"]) is True


def test_heartbeat_result_contract():
    import assistant_automation as a
    job = {"kind": "heartbeat"}
    outcome, state, summary = a._heartbeat_result(
        job, '{"outcome":"noop","summary":"nothing changed","notify":false,"state":{"n":1}}')
    assert outcome == "noop" and state == {"n": 1}
    outcome, _, _ = a._heartbeat_result(job, "no changes today")
    assert outcome == "noop"
    outcome, _, _ = a._heartbeat_result(job, "created a report")
    assert outcome == "acted"


def test_event_trigger_fires_matching_jobs(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_automation as a
    seen = []
    async def fake(job):
        seen.append(job["id"])
        return {"ok": True}
    monkeypatch.setattr(a, "run_job", fake)
    j = a.save_job("owner-e", {
        "name": "on create", "trigger_type": "event",
        "trigger_event": "chat_created", "target": "sandbox",
        "command": "echo ok",
    })
    async def run():
        await a.fire_event("owner-e", "chat_created")
        await asyncio.sleep(0.01)
    asyncio.run(run())
    assert seen == [j["id"]]


def test_terminal_output_is_human_readable():
    import assistant_automation as a
    res = {"status": 200, "result": {
        "exit_code": 0,
        "output": [{"type": "output", "data": "Hello\r\n"}],
    }}
    assert a._terminal_output(res) == "[exit 0]\nHello"


def test_heartbeat_notification_uses_stored_id(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_automation as a
    import assistant_notifications as n
    import assistant_events
    import companion_harness
    seen = []
    monkeypatch.setattr(assistant_events, "publish",
                        lambda owner, msg: seen.append((owner, msg)))
    async def noop(owner, msg): pass
    monkeypatch.setattr(companion_harness, "broadcast_event", noop)
    job = {"owner": "o", "id": "j", "name": "Hello", "target": "sandbox",
           "kind": "task"}
    asyncio.run(a._notify(job, "acted", "done"))
    note = seen[0][1]["notification"]
    assert note["id"]
    assert note["id"] == n.list_for("o")[0]["id"]


def test_one_time_trigger_sets_next_run(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_automation as a
    j = a.save_job("owner-once", {
        "name": "once", "trigger_type": "once",
        "cron": "2030-01-01T09:00:00", "target": "sandbox",
        "command": "echo hi",
    })
    assert j["trigger_type"] == "once"
    assert j["next_run"] > 0


def test_client_verify_trusts_configured_ca(monkeypatch, tmp_path):
    """A configured FARM_TLS_CA is passed to ssl.create_default_context."""
    import ssl
    import assistant_automation as a

    ca = tmp_path / "ca.crt"
    ca.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("FARM_TLS_CA", str(ca))
    sentinel = ssl.create_default_context()
    calls = {}

    def fake_ctx(*, cafile=None):
        calls["cafile"] = cafile
        return sentinel

    monkeypatch.setattr(a.ssl, "create_default_context", fake_ctx)
    assert a._client_verify() is sentinel
    assert calls["cafile"] == str(ca)


def test_client_verify_degrades_without_a_valid_ca(monkeypatch, tmp_path):
    """Missing/invalid CA must fall back to the system store, never raise."""
    import assistant_automation as a

    bad = tmp_path / "ca.crt"
    bad.write_text("-----BEGIN CERTIFICATE-----\nnot-a-real-cert\n"
                   "-----END CERTIFICATE-----\n")
    monkeypatch.setenv("FARM_TLS_CA", str(bad))
    assert a._client_verify() is True

    monkeypatch.delenv("FARM_TLS_CA", raising=False)
    assert a._client_verify() is True

    monkeypatch.setenv("FARM_TLS_CA", str(tmp_path / "missing.crt"))
    assert a._client_verify() is True


def test_resolve_base_rewrites_self_calls_to_loopback(monkeypatch):
    """A stored base pointing at this farm must not trip a hostname mismatch."""
    import assistant_automation as a

    monkeypatch.setenv("FARM_TLS_CERT", "/tmp/server.crt")
    monkeypatch.setenv("FARM_UI_PORT", "8199")
    # public/Tailscale address not present in the cert SAN
    assert a._resolve_base({"base": "https://100.99.225.20:8199"}) == \
        "https://127.0.0.1:8199"
    assert a._resolve_base({"base": "http://10.0.0.104:8199"}) == \
        "https://127.0.0.1:8199"
    assert a._resolve_base({"base": ""}) == "https://127.0.0.1:8199"
    # a genuinely remote farm is left alone
    assert a._resolve_base({"base": "https://remote-host:9000"}) == \
        "https://remote-host:9000"
    # packaged builds fall back to LLAMA_FARM_PORT when FARM_UI_PORT is unset
    monkeypatch.delenv("FARM_UI_PORT", raising=False)
    monkeypatch.setenv("LLAMA_FARM_PORT", "8199")
    assert a._resolve_base({"base": "https://100.99.225.20:8199"}) == \
        "https://127.0.0.1:8199"
    monkeypatch.delenv("LLAMA_FARM_PORT", raising=False)
    # plain HTTP farm (no local cert)
    monkeypatch.delenv("FARM_TLS_CERT", raising=False)
    assert a._resolve_base({"base": ""}) == "http://127.0.0.1:8199"


def test_run_agent_uses_resolved_base(monkeypatch, tmp_path):
    """_run_agent must post to the loopback base, not the stored public one."""
    import asyncio
    import assistant_automation as a

    monkeypatch.setenv("FARM_TLS_CERT", "/tmp/server.crt")
    monkeypatch.setenv("FARM_TLS_CA", "/tmp/nope.crt")
    seen = {}

    class FakeStream:
        status_code = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False
        async def aread(self): return b""
        async def aiter_lines(self):
            for line in []:
                yield line

    class FakeClient:
        def __init__(self, **kw): seen.update(kw)
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False
        def stream(self, method, url, **kw):
            seen["url"] = url
            return FakeStream()

    monkeypatch.setattr(a.httpx, "AsyncClient", FakeClient)
    job = {"prompt": "hi", "base": "https://100.99.225.20:8199"}
    asyncio.run(a._run_agent(job, "key-123"))
    assert seen["url"] == "https://127.0.0.1:8199/api/assistant/chat"
    assert "verify" in seen


def test_live_state_tracks_running_output():
    import assistant_automation as a
    a._LIVE.clear()
    a._RUNNING.clear()
    a._RUNNING.add("job-live")
    a._live_append("job-live", "hello ")
    a._live_append("job-live", "world")
    st = a.live_state("job-live")
    assert st["running"] is True
    assert st["status"] == "running"
    assert st["output"] == "hello world"
    a._RUNNING.discard("job-live")
    a._live_set("job-live", status="succeeded", output="hello world")
    st = a.live_state("job-live")
    assert st["running"] is False
    assert st["status"] == "succeeded"
    assert st["output"] == "hello world"


def test_live_state_includes_trace():
    import assistant_automation as a
    a._LIVE.clear()
    a._RUNNING.clear()
    a._live_set("job-trace", trace=[
        {"kind": "reasoning", "text": "thinking"},
        {"kind": "tool", "name": "search", "args": "{}", "output": "ok"},
        {"kind": "content", "text": "final"},
    ], output="final")
    st = a.live_state("job-trace")
    assert [t["kind"] for t in st["trace"]] == ["reasoning", "tool", "content"]
    assert st["trace"][1]["name"] == "search"
