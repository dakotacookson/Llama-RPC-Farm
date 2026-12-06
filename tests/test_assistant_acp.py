"""ACP v1 client: framing, session lifecycle, permission handoff, update mapping.

All cases use a fake ``send`` that captures outgoing frames and injects agent
responses through ``handle_frame``. No sockets, subprocesses, or network.
"""
import asyncio

import pytest

import assistant_acp
from assistant_acp import AcpError, AcpSession, map_session_update


class FakeTransport:
    """Captures outgoing frames and lets a test script the agent's replies."""

    def __init__(self, session_getter=None):
        self.frames = []
        self.session = None
        self.prompt_seen = asyncio.Event()

    async def send(self, frame):
        self.frames.append(frame)

    def last(self):
        return self.frames[-1]


def _session(transport, **kwargs):
    s = AcpSession(transport.send, **kwargs)
    transport.session = s
    return s


def test_initialize_negotiates_v1_and_advertises_no_fs_terminal():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({
                "jsonrpc": "2.0",
                "id": frame["id"],
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True},
                    "agentInfo": {"name": "Agent", "version": "9"},
                },
            })

        t.send = send
        s._send = send
        caps = await s.initialize()
        assert caps == {"loadSession": True}

        init = t.frames[0]
        assert init["method"] == "initialize"
        params = init["params"]
        assert params["protocolVersion"] == 1
        assert params["clientCapabilities"]["terminal"] is False
        assert params["clientCapabilities"]["fs"]["readTextFile"] is False
        assert params["clientCapabilities"]["fs"]["writeTextFile"] is False
        assert params["clientInfo"]["name"] == "llama-rpc-farm"
        assert params["clientInfo"]["version"] == "1.0"

    asyncio.run(run())


def test_initialize_returns_empty_when_no_capabilities():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({"jsonrpc": "2.0", "id": frame["id"], "result": {}})

        s._send = send
        assert await s.initialize() == {}

    asyncio.run(run())


def test_new_session_returns_id_and_passes_params():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"],
                "result": {"sessionId": "sess-1"},
            })

        s._send = send
        sid = await s.new_session("/work", mcp_servers=[{"name": "m"}])
        assert sid == "sess-1"
        frame = t.frames[0]
        assert frame["method"] == "session/new"
        assert frame["params"]["cwd"] == "/work"
        assert frame["params"]["mcpServers"] == [{"name": "m"}]

    asyncio.run(run())


def test_load_session_returns_id():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"],
                "result": {"sessionId": "resumed-7"},
            })

        s._send = send
        assert await s.load_session("resumed-7", "/work") == "resumed-7"
        assert t.frames[0]["method"] == "session/load"
        assert t.frames[0]["params"]["sessionId"] == "resumed-7"
        assert t.frames[0]["params"]["cwd"] == "/work"

    asyncio.run(run())


def test_load_session_falls_back_to_requested_id_when_result_empty():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({"jsonrpc": "2.0", "id": frame["id"], "result": {}})

        s._send = send
        assert await s.load_session("keep-me", "/work") == "keep-me"

    asyncio.run(run())


def test_prompt_streams_updates_then_resolves_on_result():
    events = []

    async def run():
        t = FakeTransport()
        s = _session(t, on_event=events.append)

        async def send(frame):
            t.frames.append(frame)
            if frame.get("method") != "session/prompt":
                return
            sid = frame["params"]["sessionId"]
            updates = [
                {"sessionUpdate": "agent_message_chunk",
                 "content": {"type": "text", "text": "hello "}},
                {"sessionUpdate": "agent_thought_chunk",
                 "content": {"type": "text", "text": "thinking"}},
                {"sessionUpdate": "tool_call", "toolCallId": "c1",
                 "title": "bash", "status": "pending", "rawInput": {"cmd": "ls"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "c1",
                 "status": "completed", "rawOutput": {"output": "file"}},
                {"sessionUpdate": "plan",
                 "entries": [{"content": "do it", "status": "pending"}]},
                {"sessionUpdate": "usage_update", "used": 3, "size": 10},
            ]
            for update in updates:
                await s.handle_frame({
                    "jsonrpc": "2.0", "method": "session/update",
                    "params": {"sessionId": sid, "update": update},
                })
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"],
                "result": {"stopReason": "end_turn"},
            })

        s._send = send
        assert await s.prompt("sess-1", "hi") is None

        prompt = t.frames[0]
        assert prompt["method"] == "session/prompt"
        assert prompt["params"]["prompt"] == [{"type": "text", "text": "hi"}]

    asyncio.run(run())

    types = [e["type"] for e in events]
    assert types == [
        "text", "thought", "tool_call", "tool_update", "plan", "usage",
    ]
    assert events[0] == {"type": "text", "text": "hello "}
    assert events[1] == {"type": "thought", "text": "thinking"}
    assert events[2]["name"] == "bash"
    assert events[2]["arguments"] == {"cmd": "ls"}
    assert events[3]["output"] == "file"
    assert events[4]["entries"][0]["content"] == "do it"
    assert events[5] == {"type": "usage", "used": 3, "size": 10}


def test_permission_request_invokes_handler_and_responds_selected():
    async def run():
        t = FakeTransport()
        s = _session(t)
        seen = {}

        async def handler(request):
            seen["request"] = request
            return "once"

        s.set_permission_handler(handler)
        await s.handle_frame({
            "jsonrpc": "2.0", "id": 0, "method": "session/request_permission",
            "params": {
                "sessionId": "sess-1",
                "toolCall": {"toolCallId": "c1", "title": "bash"},
                "options": [
                    {"optionId": "once", "kind": "allow_once", "name": "Allow once"},
                    {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
                ],
            },
        })
        assert seen["request"]["sessionId"] == "sess-1"
        response = t.last()
        assert response["id"] == 0
        assert response["result"] == {
            "outcome": {"outcome": "selected", "optionId": "once"},
        }

    asyncio.run(run())


def test_permission_request_without_handler_is_cancelled():
    async def run():
        t = FakeTransport()
        s = _session(t)
        await s.handle_frame({
            "jsonrpc": "2.0", "id": 5,
            "method": "session/request_permission",
            "params": {"sessionId": "s", "toolCall": {}, "options": []},
        })
        assert t.last()["result"] == {"outcome": {"outcome": "cancelled"}}

    asyncio.run(run())


def test_cancel_awaits_its_response():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"], "result": {},
            })

        s._send = send
        await s.cancel("sess-1")
        assert t.frames[0]["method"] == "session/cancel"
        assert t.frames[0]["params"]["sessionId"] == "sess-1"

    asyncio.run(run())


def test_error_response_raises_acp_error_with_code():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"],
                "error": {"code": -32000, "message": "boom"},
            })

        s._send = send
        with pytest.raises(AcpError) as exc:
            await s.initialize()
        assert exc.value.code == -32000
        assert "boom" in str(exc.value)

    asyncio.run(run())


def test_unknown_fs_and_terminal_methods_return_method_not_found():
    async def run():
        t = FakeTransport()
        s = _session(t)
        for idx, method in enumerate(
            ["fs/read_text_file", "fs/write_text_file", "terminal/create", "x/other"]
        ):
            await s.handle_frame({
                "jsonrpc": "2.0", "id": 100 + idx, "method": method, "params": {},
            })
            err = t.last()["error"]
            assert err["code"] == -32601
            assert t.last()["id"] == 100 + idx

    asyncio.run(run())


def test_close_fails_pending_requests():
    async def run():
        t = FakeTransport()
        s = _session(t)

        async def send(frame):
            t.frames.append(frame)
            if frame.get("method") == "session/prompt":
                t.prompt_seen.set()
            # Deliberately never answer the prompt.

        s._send = send
        task = asyncio.ensure_future(s.prompt("sess-1", "hi"))
        await asyncio.wait_for(t.prompt_seen.wait(), 2)
        await s.close()
        with pytest.raises(AcpError):
            await task

    asyncio.run(run())


def test_map_session_update_variants():
    assert map_session_update({
        "sessionUpdate": "agent_message",
        "content": {"type": "text", "text": "full message"},
    })[0]["text"] == "full message"
    assert map_session_update({
        "sessionUpdate": "agent_thought",
        "content": [{"type": "text", "text": "full thought"}],
    })[0]["text"] == "full thought"
    assert map_session_update({
        "sessionUpdate": "agent_message_chunk",
        "content": [{"type": "text", "text": "a"},
                    {"type": "text", "text": "b"}],
    }) == [{"type": "text", "text": "ab"}]

    assert map_session_update({
        "sessionUpdate": "agent_thought_chunk",
        "content": {"type": "text", "text": "hmm"},
    }) == [{"type": "thought", "text": "hmm"}]

    tool = map_session_update({
        "sessionUpdate": "tool_call", "toolCallId": "t1",
        "title": "grep", "status": "pending", "rawInput": {"q": "x"},
    })[0]
    assert tool == {
        "type": "tool_call", "id": "t1", "name": "grep",
        "arguments": {"q": "x"}, "status": "pending",
    }

    tool_update = map_session_update({
        "sessionUpdate": "tool_call_update", "toolCallId": "t1",
        "status": "completed", "title": "grep",
        "content": [{"type": "content",
                     "content": {"type": "text", "text": "hit"}}],
    })[0]
    assert tool_update["type"] == "tool_update"
    assert tool_update["id"] == "t1"
    assert tool_update["status"] == "completed"
    assert tool_update["output"] == "hit"
    assert tool_update["title"] == "grep"

    assert map_session_update({
        "sessionUpdate": "plan",
        "entries": [{"content": "step", "status": "pending"}],
    }) == [{"type": "plan", "entries": [{"content": "step", "status": "pending"}]}]

    assert map_session_update({
        "sessionUpdate": "usage_update", "used": 5, "size": 20,
    }) == [{"type": "usage", "used": 5, "size": 20}]

    quota = map_session_update({
        "sessionUpdate": "usage_update", "used": 5, "size": 20,
        "_meta": {
            "_claude/model": "claude-sonnet-5",
            "quota": {
                "token_count": {"totalTokens": 123, "inputTokens": 100},
                "model_usage": [{"model": "claude-sonnet-5",
                                 "token_count": {"totalTokens": 123}}],
            },
            "rate_limits": {"five_hour": {"utilization": 42},
                            "seven_day": {"utilization": 7}},
            "_claude/rateLimit": {"rateLimitType": "five_hour",
                                  "utilization": 42, "status": "allowed"},
        },
    })
    assert quota[0]["model"] == "claude-sonnet-5"
    assert quota[0]["quota"]["token_count"]["totalTokens"] == 123
    assert quota[0]["quota"]["model_usage"][0]["model"] == "claude-sonnet-5"
    assert quota[0]["rate_limits"]["five_hour"]["utilization"] == 42
    assert quota[0]["rate_limit"]["rateLimitType"] == "five_hour"

    unknown = map_session_update({"sessionUpdate": "future_thing", "x": 1})
    assert unknown == [{"type": "unknown",
                        "update": {"sessionUpdate": "future_thing", "x": 1}}]


def test_on_event_supports_async_callbacks():
    events = []

    async def on_event(event):
        events.append(event)

    async def run():
        t = FakeTransport()
        s = _session(t, on_event=on_event)
        await s.handle_frame({
            "jsonrpc": "2.0", "method": "session/update",
            "params": {"sessionId": "s", "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "async"},
            }},
        })

    asyncio.run(run())
    assert events == [{"type": "text", "text": "async"}]


def test_prompt_result_quota_emits_usage_event():
    async def run():
        t = FakeTransport()
        s = _session(t)
        events = []
        s._on_event = lambda event: events.append(event)

        async def send(frame):
            if frame.get("method") != "session/prompt":
                return
            await s.handle_frame({
                "jsonrpc": "2.0", "id": frame["id"],
                "result": {
                    "stopReason": "end_turn",
                    "_meta": {
                        "_claude/model": "claude-sonnet-5",
                        "quota": {
                            "token_count": {"totalTokens": 321},
                            "model_usage": [{"model": "claude-sonnet-5",
                                             "token_count": {"totalTokens": 321}}],
                        },
                    },
                },
            })

        s._send = send
        assert await s.prompt("sess-1", "hi") is None
        return events

    events = asyncio.run(run())
    usage = [e for e in events if e.get("type") == "usage"]
    assert usage and usage[-1]["quota"]["token_count"]["totalTokens"] == 321
    assert usage[-1]["model"] == "claude-sonnet-5"
