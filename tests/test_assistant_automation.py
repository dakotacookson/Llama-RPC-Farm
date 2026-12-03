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
