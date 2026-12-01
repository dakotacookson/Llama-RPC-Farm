"""Assistant route: document extraction, context prompt, per-owner history."""
import json

import pytest

from routes import assistant


def test_extract_text_plain_and_csv():
    assert assistant.extract_text("a.txt", b"hello world") == "hello world"
    csv = assistant.extract_text("x.csv", b"a,b\n1,2")
    assert "a" in csv and "b" in csv and "1" in csv and "2" in csv
    assert "|" in csv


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


def test_clean_messages_preserves_assistant_reasoning():
    out = assistant._clean_messages([
        {"role": "assistant", "content": "answer", "reasoning": "why"},
        {"role": "user", "content": "hi"},
    ])
    assert out[0]["reasoning"] == "why"
    assert out[1] == {"role": "user", "content": "hi"}


def test_memory_prompt_is_tool_driven(monkeypatch):
    import types

    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="farms", embedding_model="nomic", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "search_memory" in out
    assert "recalled automatically" not in out


def test_tool_specs_expose_search_memory_without_warming_it():
    import types

    c = types.SimpleNamespace(
        collection="farms", embedding_model="nomic", terminal_enabled=False,
        mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    names = {t["function"]["name"] for t in tools}
    assert "search_memory" in names
    assert dispatch["search_memory"]["kind"] == "memory"
    assert dispatch["search_memory"]["collection"] == "farms"


def test_format_memory_hits_includes_provenance():
    out = assistant._format_memory_hits([{
        "source": "notes.md", "chunk_index": 0, "chunk_count": 2,
        "text": "remember this", "doc_id": "abc"}])
    assert "notes.md" in out
    assert "chunk 1/2" in out
    assert "remember this" in out
    assert "abc" in out
    assert "No relevant memory" in assistant._format_memory_hits([])


def test_silent_wav_is_valid_audio_data_uri():
    import base64
    import io
    import wave

    uri = assistant._silent_wav_uri()
    assert uri.startswith("data:audio/wav;base64,")
    raw = base64.b64decode(uri.split(",", 1)[1])
    with wave.open(io.BytesIO(raw), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnchannels() == 1


def test_memory_prompt_absent_without_memory(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "search_memory" not in out


def test_tool_specs_do_not_expose_memory_without_collection():
    import types
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    assert "search_memory" not in {t["function"]["name"] for t in tools}
    assert "search_memory" not in dispatch


def test_history_preserves_reasoning(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.runtime_paths, "data_dir",
                        lambda: str(tmp_path))
    assistant._save_history("reason", [
        {"role": "assistant", "content": "answer", "reasoning": "thought"}])
    got = assistant._load_history("reason")
    assert got[0]["content"] == "answer"
    assert got[0]["reasoning"] == "thought"


def test_clean_messages_limits_and_ignores_junk():
    out = assistant._clean_messages([None, "junk", {"role": "user", "content": "x"}])
    assert out == [{"role": "user", "content": "x"}]


def test_doc_context_marker_is_parsed_and_detected():
    import types
    msgs = [types.SimpleNamespace(
        role="system",
        content="[farm-doc-context] doc1,doc2\n=== title ===\ntext")]
    assert assistant._has_doc_context(msgs) is True
    assert assistant._doc_context_ids(msgs) == {"doc1", "doc2"}
    assert assistant._doc_context_ids([
        types.SimpleNamespace(role="user", content="hi")]) == set()


def test_doc_context_marker_survives_history_cleaning():
    out = assistant._clean_messages([{
        "role": "system",
        "content": "[farm-doc-context] d1\nbody",
    }])
    assert out[0]["role"] == "system"
    assert out[0]["content"].startswith("[farm-doc-context]")
