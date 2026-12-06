"""Companion terminal harness broker + companion tool routing."""
import asyncio
import types

import companion_harness as ch
from routes import assistant


def test_harness_roundtrip():
    async def run():
        owner = "harness-roundtrip"
        r = await ch.enqueue(owner, "echo hi", timeout=1)
        assert r["ok"] is False and "not connected" in r["error"]

        poll_task = asyncio.create_task(ch.poll(owner, timeout=2))
        await asyncio.sleep(0.02)
        job_task = asyncio.create_task(ch.enqueue(owner, "echo hi", timeout=5))
        job = await poll_task
        assert job and job["command"] == "echo hi"
        assert ch.submit(owner, job["id"], 0, "hi")
        res = await asyncio.wait_for(job_task, 2)
        assert res["ok"] and res["output"] == "hi"

    asyncio.run(run())


def test_harness_results_are_owner_scoped():
    async def run():
        owner, other = "harness-owner-a", "harness-owner-b"
        poll_task = asyncio.create_task(ch.poll(owner, timeout=2))
        await asyncio.sleep(0.02)
        job_task = asyncio.create_task(ch.enqueue(owner, "x", timeout=5))
        job = await poll_task
        assert not ch.submit(other, job["id"], 0, "no")
        assert ch.submit(owner, job["id"], 0, "yes")
        res = await asyncio.wait_for(job_task, 2)
        assert res["output"] == "yes"

    asyncio.run(run())


def test_companion_gets_terminal_without_open_terminal():
    c = types.SimpleNamespace(terminal_enabled=True, collection="",
                              embedding_model="", mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": []}
    normal, _ = assistant._assistant_tool_specs(ctx, c)
    comp, _ = assistant._assistant_tool_specs(ctx, c, companion=True)
    assert "run_terminal" not in {t["function"]["name"] for t in normal}
    assert "run_terminal" in {t["function"]["name"] for t in comp}


def test_harness_routes_registered():
    paths = [getattr(r, "path", "") for r in assistant.router.routes]
    assert "/api/assistant/companion/harness/poll" in paths
    assert "/api/assistant/companion/harness/result" in paths
    assert "/api/assistant/companion/harness/ws" in paths


def test_harness_output_is_capped():
    async def run():
        owner = "harness-cap"
        poll_task = asyncio.create_task(ch.poll(owner, timeout=2))
        await asyncio.sleep(0.02)
        job_task = asyncio.create_task(ch.enqueue(owner, "x", timeout=5))
        job = await poll_task
        ch.submit(owner, job["id"], 0, "x" * (ch.MAX_OUTPUT + 500))
        res = await asyncio.wait_for(job_task, 2)
        assert len(res["output"]) == ch.MAX_OUTPUT
    asyncio.run(run())


def test_harness_disconnect_and_invalid_selection():
    import time
    owner = "harness-remove"
    h = ch._harness(owner, "rig")
    h["last_poll"] = time.time()
    assert ch.select(owner, "rig")
    assert ch.remove(owner, "rig")
    assert ch.selected(owner) == "none"
    assert not ch.select(owner, "missing")


def test_harness_queue_full():
    import time
    owner = "harness-full"
    h = ch._harness(owner, "rig")
    h["last_poll"] = time.time()
    while not h["queue"].full():
        h["queue"].put_nowait({"id": "filler"})
    out = asyncio.run(ch.enqueue(owner, "x", timeout=2))
    assert out["ok"] is False and "queue is full" in out["error"]


def test_harness_stays_connected_during_long_poll():
    import time
    owner = "harness-longpoll"
    h = ch._harness(owner, "rig")
    h["last_poll"] = time.time() - (ch.CONNECTED_WINDOW + 5)
    h["polling_until"] = time.time() + 5
    assert ch.connected(owner)
    h["polling_until"] = 0.0
    assert not ch.connected(owner)


def test_websocket_harness_presence_and_job():
    async def run():
        owner = "harness-ws"
        ch.connect_ws(owner, "ws-rig", "rig", "/work")
        assert ch.connected(owner)
        task = asyncio.create_task(ch.enqueue(owner, "echo ws", timeout=5))
        await asyncio.sleep(0.02)
        job = await ch.next_ws_job(owner, "ws-rig", 2)
        assert job and job["command"] == "echo ws"
        ch.submit(owner, job["id"], 0, "ws-ok")
        res = await asyncio.wait_for(task, 2)
        assert res["output"] == "ws-ok"
        ch.disconnect_ws(owner, "ws-rig")
        h = ch._harness(owner, "ws-rig")
        h["last_poll"] = 0
        assert not ch.connected(owner)
    asyncio.run(run())


def test_websocket_event_broadcast():
    async def run():
        owner = "harness-events"
        seen = []
        async def sender(msg): seen.append(msg)
        ch.connect_ws(owner, "ws-event", "rig", "")
        ch.register_ws(owner, "ws-event", sender)
        await ch.broadcast_event(owner, {"type": "session.idle", "properties": {"id": "c"}})
        assert seen[0]["type"] == "event"
        assert seen[0]["event"]["type"] == "session.idle"
        ch.unregister_ws(owner, "ws-event")
        ch.disconnect_ws(owner, "ws-event")
    asyncio.run(run())


def test_harness_list_exposes_online_alias():
    """The Go TUI reads `online`; the API must expose it (connected is canonical)."""
    import time
    owner = "harness-online-alias"
    st = ch._owner_state(owner)
    st["harnesses"]["h1"] = {
        "queue": None, "last_poll": time.time(), "name": "mainrig",
        "workspace": "", "platform": "windows", "arch": "amd64",
    }
    out = ch.harnesses(owner)
    assert out and out[0]["name"] == "mainrig"
    assert out[0]["connected"] is True
    assert out[0]["online"] is True

    st["harnesses"]["h2"] = {
        "queue": None, "last_poll": 0.0, "name": "old",
        "workspace": "", "platform": "", "arch": "",
    }
    offline = {h["id"]: h for h in ch.harnesses(owner, include_offline=True)}
    assert offline["h2"]["connected"] is False
    assert offline["h2"]["online"] is False

def test_stale_websocket_is_not_connected_forever():
    import time
    owner = "harness-stale-ws"
    h = ch._harness(owner, "rig")
    h["ws_connected"] = True
    h["last_poll"] = time.time() - 5
    assert ch.connected(owner)
    h["last_poll"] = time.time() - (ch.WS_STALE_SECONDS + 5)
    assert not ch.connected(owner)


def test_stale_ws_does_not_receive_broadcasts():
    async def run():
        import time
        owner = "harness-stale-broadcast"
        seen = []
        async def sender(msg): seen.append(msg)
        ch.connect_ws(owner, "rig", "rig", "")
        ch.register_ws(owner, "rig", sender)
        h = ch._harness(owner, "rig")
        h["last_poll"] = time.time() - (ch.WS_STALE_SECONDS + 5)
        await ch.broadcast_event(owner, {"type": "session.idle"})
        assert not seen
        ch.unregister_ws(owner, "rig")
    asyncio.run(run())


def test_ws_ping_clears_transient_unresponsive_mark():
    owner = "harness-recover"
    ch.connect_ws(owner, "rig", "rig", "/work")
    ch.mark_unresponsive(owner, "rig", "job timeout")
    assert not ch.connected(owner, "rig")
    ch.touch_ws(owner, "rig")
    assert ch.connected(owner, "rig")
    ch.disconnect_ws(owner, "rig")
