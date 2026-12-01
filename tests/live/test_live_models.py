"""Opt-in live tests against the real llama-swap/OpenAI gateway.

Run only when explicitly enabled:
  FARM_LIVE_TESTS=1 FARM_LIVE_KEY=... pytest -q tests/live
"""
import base64
import io
import json
import os
import wave

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("FARM_LIVE_TESTS") != "1",
    reason="set FARM_LIVE_TESTS=1 to run live model tests")

BASE = os.environ.get("FARM_LIVE_GATEWAY", "http://127.0.0.1:8080").rstrip("/")
KEY = os.environ.get("FARM_LIVE_KEY", "")
CHAT = os.environ.get("FARM_LIVE_CHAT_MODEL", "qwen3-5-4b-q4-0")
EMBED = os.environ.get("FARM_LIVE_EMBED_MODEL", "nomic-embed-text-v1-5-f16")
DECISION = os.environ.get("FARM_LIVE_DECISION_MODEL", "laya-q8-0")
AUDIO = os.environ.get("FARM_LIVE_AUDIO_MODEL", "qwen3-asr-1-7b-bf16")


def headers():
    h = {"Content-Type": "application/json"}
    if KEY:
        h["Authorization"] = "Bearer " + KEY
    return h


def _post(path, body, timeout=180):
    try:
        return httpx.post(BASE + path, json=body, headers=headers(),
                          timeout=timeout)
    except httpx.HTTPError as e:
        pytest.skip(f"live gateway unavailable: {e}")


def test_live_chat_stream_delta_contract():
    with httpx.stream("POST", BASE + "/v1/chat/completions",
                      json={"model": CHAT, "stream": True,
                            "messages": [{"role": "user",
                                          "content": "Reply with OK."}]},
                      headers=headers(), timeout=180) as r:
        if r.status_code == 404:
            pytest.skip("chat model not loaded")
        assert r.status_code == 200
        saw_delta = False
        saw_message = False
        saw_done = False
        for line in r.iter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                saw_done = True
                break
            ev = json.loads(payload)
            choice = (ev.get("choices") or [{}])[0]
            if "delta" in choice:
                saw_delta = True
            if "message" in choice:
                saw_message = True
        assert saw_delta
        assert not saw_message, "SSE chunks must use delta, not message"
        assert saw_done


def test_live_embeddings():
    r = _post("/v1/embeddings", {"model": EMBED, "input": "live test"})
    if r.status_code == 404:
        pytest.skip("embedding model not loaded")
    assert r.status_code == 200
    assert len(r.json()["data"][0]["embedding"]) > 8


def test_live_decision():
    r = _post("/v1/systemone", {
        "model": DECISION, "state": "Pick one",
        "questions": {"route": {"type": "choice", "instructions": "Pick",
                                "criteria": {"yes": 1, "no": 2}}},
    })
    if r.status_code == 404:
        pytest.skip("decision model not loaded")
    assert r.status_code == 200
    assert "answers" in r.json()


def test_live_audio_transcription():
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    uri = "data:audio/wav;base64," + base64.b64encode(b.getvalue()).decode()
    r = _post("/v1/chat/completions", {
        "model": AUDIO,
        "messages": [{"role": "user", "content": [{
            "type": "input_audio",
            "input_audio": {"data": uri, "format": "wav"},
        }]}],
    })
    if r.status_code in (400, 404, 422):
        pytest.skip("audio model/endpoint unavailable")
    assert r.status_code == 200
