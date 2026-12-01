"""Assistant route: document extraction, context prompt, per-owner history."""
import json

import pytest

from routes import assistant


def test_extract_text_plain_and_csv():
    assert assistant.extract_text("a.txt", b"hello world") == "hello world"
    assert "a,b" in assistant.extract_text("x.csv", b"a,b\n1,2")


def test_extract_text_html_strips_tags():
    out = assistant.extract_text("p.html", b"<h1>Title</h1><p>Body &amp; more</p>")
    assert "Title" in out and "Body & more" in out
    assert "<h1>" not in out


def test_extract_text_json_pretty():
    out = assistant.extract_text("x.json", b'{"a":1}')
    assert json.loads(out) == {"a": 1}


def test_extract_text_unknown_binary_rejected():
    with pytest.raises(ValueError):
        assistant.extract_text("weird.bin", b"\x00\x01\x02")


def test_context_prompt_lists_skills_and_tools():
    ctx = {"skills": [{"name": "s1", "description": "does s1"}],
           "mcp": [{"namespace": "demo",
                    "tools": [{"name": "echo", "description": "echoes"}]}]}
    out = assistant._context_prompt(ctx, True, True)
    assert "s1" in out and "does s1" in out
    assert "demo__echo" in out and "echoes" in out


def test_context_prompt_respects_toggles():
    ctx = {"skills": [{"name": "s1", "description": "d"}],
           "mcp": [{"namespace": "demo", "tools": [{"name": "echo"}]}]}
    assert assistant._context_prompt(ctx, False, False) == ""


def test_history_roundtrip_per_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.runtime_paths, "data_dir",
                        lambda: str(tmp_path))
    assistant._save_history("ownerA", [{"role": "user", "content": "hi"}])
    assistant._save_history("ownerB", [{"role": "user", "content": "yo"}])
    assert assistant._load_history("ownerA")[0]["content"] == "hi"
    assert assistant._load_history("ownerB")[0]["content"] == "yo"
    # clearing one owner does not touch the other
    assistant._save_history("ownerA", [])
    assert assistant._load_history("ownerA") == []
    assert assistant._load_history("ownerB")[0]["content"] == "yo"


def test_history_truncates_content(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.runtime_paths, "data_dir",
                        lambda: str(tmp_path))
    assistant._save_history("o", [{"role": "user", "content": "x" * 300000}])
    got = assistant._load_history("o")
    assert len(got[0]["content"]) <= 200000


def test_extract_json_handles_fences():
    assert assistant._extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert assistant._extract_json('prose {"b": 2} tail') == {"b": 2}


def test_prepare_decision_normalizes(monkeypatch):
    import asyncio

    async def fake_complete(model, messages, system, request):
        return ('{"state": "s", "questions": {"q": {"type": "choice", '
                '"instructions": "pick", "criteria": {"a": "x", "b": "y"}}}}')

    monkeypatch.setattr(assistant, "_complete", fake_complete)
    out = asyncio.run(assistant._prepare_decision(
        "m", [assistant.Msg(role="user", content="hi")], "", None))
    assert out["state"] == "s"
    assert out["questions"]["q"]["criteria"] == {"a": "x", "b": "y"}


def test_prepare_decision_rejects_bad_json(monkeypatch):
    import asyncio

    async def fake_complete(*a, **k):
        return "not json"

    monkeypatch.setattr(assistant, "_complete", fake_complete)
    with pytest.raises(ValueError):
        asyncio.run(assistant._prepare_decision("m", [], "", None))
