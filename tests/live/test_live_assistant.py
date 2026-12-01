"""Opt-in end-to-end Assistant test (app + real gateway/model)."""
import json
import os

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("FARM_LIVE_TESTS") != "1",
    reason="set FARM_LIVE_TESTS=1 to run live assistant tests")

APP = os.environ.get("FARM_LIVE_APP", "http://127.0.0.1:8199").rstrip("/")
KEY = os.environ.get("FARM_LIVE_KEY", "")
MODEL = os.environ.get("FARM_LIVE_CHAT_MODEL", "qwen3-5-4b-q4-0")


def test_live_assistant_streams_without_tool_loop_crash():
    body = {
        "model": MODEL, "capability": "chat",
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "skills": [], "mcp_servers": [], "terminal_enabled": False,
        "collection": "", "embedding_model": "",
    }
    headers = {"Content-Type": "application/json"}
    if KEY:
        headers["Authorization"] = "Bearer " + KEY
    try:
        with httpx.stream("POST", APP + "/api/assistant/chat",
                          json=body, headers=headers, timeout=180) as r:
            if r.status_code in (401, 403):
                pytest.skip("live assistant key not accepted")
            if r.status_code == 404:
                pytest.skip("assistant disabled or app not running")
            assert r.status_code == 200
            saw_data = False
            for line in r.iter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                ev = json.loads(payload)
                assert not ev.get("error"), ev.get("error")
                saw_data = True
            assert saw_data
    except httpx.HTTPError as e:
        pytest.skip(f"live app unavailable: {e}")
