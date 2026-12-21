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


def test_context_prompt_lists_skills_and_tools_lazily():
    ctx = {"skills": [{"slug": "s1", "name": "s1", "description": "does s1"}],
           "mcp": [{"namespace": "demo",
                    "tools": [{"name": "echo", "description": "echoes"}]}]}
    out = assistant._context_prompt(ctx, True, True)
    assert "Selected Skills: 1" in out
    assert "skill_list" in out
    assert "does s1" not in out
    assert "- demo (1 tools)" in out
    assert "mcp_server_instructions" in out
    assert "demo__echo" not in out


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


def test_memory_prompt_available_for_brain(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "search_memory" in out
    assert "Qdrant collection: 'none'" in out


def test_memory_tools_work_without_optional_backends(monkeypatch):
    import types
    import memory_spaces
    monkeypatch.setattr(memory_spaces, "vault_root", lambda: "")
    monkeypatch.setattr(assistant.memory_router, "qdrant_available",
                        lambda: False)
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    names = {t["function"]["name"] for t in tools}
    assert {"search_memory", "save_memory"} <= names
    assert "save_note" not in names
    assert "index_codebase" not in names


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


def test_context_compaction_keeps_newest_and_system():
    msgs = [{"role": "system", "content": "system"}]
    msgs += [{"role": "user", "content": f"message {i} " + "x" * 200}
             for i in range(10)]
    out, dropped = assistant._compact_messages(msgs, 512, 90)
    assert dropped > 0
    assert out[0]["role"] == "system"
    assert any("context compacted" in str(m.get("content", ""))
               for m in out if m["role"] == "system")
    assert any(str(m.get("content", "")).startswith("message 9")
               for m in out if m["role"] == "user")


def test_compact_with_summary_uses_llm_and_persists(monkeypatch):
    import asyncio

    saved = {}

    def fake_summary(*_a, **_k):
        return {}

    def fake_save(owner, chat_id, key, text, upto, anchor):
        saved.update(text=text, upto=upto, anchor=anchor)

    async def fake_summarize(dropped, prev, **_kw):
        return "SUMMARY OF EARLIER TURNS"

    monkeypatch.setattr(assistant, "_chat_summary", fake_summary)
    monkeypatch.setattr(assistant, "_save_chat_summary", fake_save)
    monkeypatch.setattr(assistant, "_summarize_dropped", fake_summarize)
    msgs = [{"role": "system", "content": "system"}]
    msgs += [{"role": "user", "content": f"message {i} " + "x" * 300}
             for i in range(12)]
    out, dropped = asyncio.run(assistant._compact_with_summary(
        msgs, 512, 90, owner="o", chat_id="c", key="",
        base="http://model", headers={}, payload_model="m"))
    assert dropped > 0
    assert out[0]["role"] == "system"
    assert "SUMMARY OF EARLIER TURNS" in out[0]["content"]
    assert "conversation summary" in out[0]["content"]
    assert saved.get("text") == "SUMMARY OF EARLIER TURNS"
    assert saved.get("upto") == dropped
    assert saved.get("anchor")


def test_compact_with_summary_falls_back_on_error(monkeypatch):
    import asyncio

    monkeypatch.setattr(assistant, "_chat_summary", lambda *_a, **_k: {})

    async def boom(*_a, **_k):
        raise RuntimeError("no model endpoint")

    monkeypatch.setattr(assistant, "_summarize_dropped", boom)
    msgs = [{"role": "system", "content": "system"}]
    msgs += [{"role": "user", "content": f"message {i} " + "x" * 300}
             for i in range(12)]
    out, dropped = asyncio.run(assistant._compact_with_summary(
        msgs, 512, 90, owner="o", chat_id="c", key="",
        base="http://model", headers={}, payload_model="m"))
    assert dropped > 0
    assert "context compacted" in out[0]["content"]
    assert "SUMMARY OF EARLIER TURNS" not in out[0]["content"]


def test_model_context_uses_launch_flags(monkeypatch):
    import types
    monkeypatch.setattr(assistant.cfg, "get_model",
                        lambda mid: types.SimpleNamespace(
                            flags={"ctx-size": 12345}))
    assert assistant._model_context_tokens("m") == 12345


def test_tool_specs_expose_save_memory():
    import types
    c = types.SimpleNamespace(
        collection="farms", embedding_model="nomic", terminal_enabled=False,
        mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    names = {t["function"]["name"] for t in tools}
    assert {"search_memory", "save_memory"} <= names
    assert dispatch["save_memory"]["kind"] == "memory_save"


def test_save_memory_embeds_and_upserts(monkeypatch):
    import asyncio

    async def fake_embed(model, texts, api_key=None):
        return [[0.1, 0.2, 0.3]]

    calls = []
    def fake_qdrant(method, path, body):
        calls.append((method, path, body))
        return 200, {"ok": True}

    monkeypatch.setattr(assistant.ingest, "embed_texts", fake_embed)
    monkeypatch.setattr(assistant.qdrant, "request", fake_qdrant)
    out = asyncio.run(assistant._save_memory(
        "farms", "nomic", "remember this", "A title"))
    assert "Saved memory" in out
    assert calls[0][0] == "PUT"
    assert calls[0][1].endswith("/points?wait=true")
    assert calls[0][2]["points"][0]["payload"]["title"] == "A title"


def test_prompt_defaults_to_rendering_in_chat(monkeypatch):
    """Content asked to be 'shown' is rendered in the reply, not written to a
    file; the model should rather ask than guess when it is unsure."""
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "render it directly in the chat reply by default" in out
    assert "Do NOT write it to a file" in out
    # formatting guidance: markdown, language-tagged code, mermaid
    assert "short paragraphs" in out
    assert "Markdown is encouraged" in out
    assert "fenced blocks WITH a language tag" in out
    assert "```mermaid" in out
    # general uncertainty guidance, consolidated to avoid repeated rules
    assert "Clarify only when it materially changes the work" in out
    assert "ask_user" in out
    assert "2-6 concrete options" in out
    assert "Never list choices in prose" in out
    assert "Tool and delegation decision policy" in out
    assert "Confidence rule" in out
    assert "below 0.5" in out
    assert "materially changes the result" in out
    assert "Never invent model IDs" in out
    assert "end a reply with a chat-text question" in out


def test_terminal_tool_description_prefers_inline_content():
    desc = assistant._TERMINAL_TOOL["function"]["description"]
    assert "render it in the chat reply" in desc
    assert "Only write files" in desc


def test_terminal_prompt_covers_real_tasks_and_installs(monkeypatch):
    """With the terminal enabled, the model should run real work (coding, math,
    conversions, zips) and install missing packages instead of refusing."""
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=True, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": True}, c, None)
    assert "Use it for real execution" in out
    assert "Install missing packages" in out
    assert "conversion" in out
    assert "archives" in out


def test_terminal_tool_description_mentions_installing():
    desc = assistant._TERMINAL_TOOL["function"]["description"]
    assert "install it" in desc
    assert "file conversion" in desc


def test_context_budget_splits_by_parallel(monkeypatch):
    """llama.cpp --parallel N splits ctx-size across slots; compaction must use
    the per-slot budget, not the headline context size."""
    monkeypatch.setattr(assistant.cfg, "get_model",
                        lambda mid: {"flags": {"ctx-size": 131072,
                                               "parallel": 2}})
    assert assistant._model_context_tokens("m") == 65536


def test_context_budget_load_balanced_uses_per_replica_cap(monkeypatch):
    monkeypatch.setattr(assistant.cfg, "get_model",
                        lambda mid: {"load_balance": True,
                                     "lb_max_inflight": 2,
                                     "flags": {"ctx-size": 131072,
                                               "parallel": 1}})
    assert assistant._model_context_tokens("m") == 65536


def test_ids_with_variants_expands_granted_variants():
    from routes.assistant import _ids_with_variants
    models = [{"model_id": "base", "variants": [
        {"label": "fast"}, {"label": "rpc"}]}]
    assert _ids_with_variants(models) == ["base", "base--fast", "base--rpc"]


def test_retryable_model_errors_detected():
    for msg in ("model call failed (500): ... Failed to parse tool call arguments as JSON",
                "model call failed (503): temporarily unavailable",
                "connection timeout"):
        assert assistant._is_model_retryable(msg)
    assert not assistant._is_model_retryable("model not found")


def test_resolve_agent_model_falls_back_to_chat_model(monkeypatch):
    monkeypatch.setattr(assistant.assistant_agents, "model_config",
                        lambda m: {"model_id": m} if m in ("good", "chat") else None)
    assert assistant._resolve_agent_model("good", "chat") == ("good", "")
    model, warn = assistant._resolve_agent_model("gpt-5.1", "chat")
    assert model == "chat" and "not found" in warn
    model, warn = assistant._resolve_agent_model("", "chat")
    assert model == "chat" and warn == ""


def test_terminal_backend_labels(monkeypatch):
    monkeypatch.setattr(assistant, "_load_settings", lambda o, k="": {
        "terminal_target": "farm", "desktop_harness": ""})
    assert assistant._terminal_backend_label("o", "k") == "farm-native"
    monkeypatch.setattr(assistant, "_load_settings", lambda o, k="": {
        "terminal_target": "companion", "desktop_harness": "mainrig"})
    assert assistant._terminal_backend_label("o", "k") == "companion:mainrig"
    monkeypatch.setattr(assistant, "_load_settings", lambda o, k="": {
        "terminal_target": "sandbox", "desktop_harness": ""})
    assert assistant._terminal_backend_label("o", "k") == "sandbox"


def test_list_chats_returns_real_summaries(monkeypatch):
    data = {
        "active_chat": "c1",
        "conversations": [{
            "id": "c1", "title": "Real chat",
            "messages": [{"role": "user", "content": "hi"}],
            "updated": 123.0,
        }],
    }
    monkeypatch.setattr(assistant, "_read_store", lambda o, k="": data)
    out = assistant._list_chats("owner", "key")
    assert out["chats"][0]["id"] == "c1"
    assert out["chats"][0]["title"] == "Real chat"
    assert out["chats"][0]["message_count"] == 1


def test_automation_create_retries_format_errors():
    import types
    c = types.SimpleNamespace(
        terminal_enabled=False, collection="", embedding_model="",
        mcp_servers=[], skills=[], prompts=[], plugin_tools=[], image="",
        images=[], system_prompt="", chat_id="", model="")
    tools, _ = assistant._assistant_tool_specs(
        {"skills": [], "mcp": [], "terminal_installed": False}, c)
    spec = next(t for t in tools
                if t["function"]["name"] == "automation_create")
    enum = spec["function"]["parameters"]["properties"]["trigger_type"]["enum"]
    assert "once" in enum
    assert assistant._tool_args_retry_nudge(
        "automation_create",
        "[error] terminal automations need a command").startswith("[retry]")
    assert assistant._tool_args_retryable(
        "automation_create", "[error] missing prompt")
    assert not assistant._tool_args_retryable(
        "automation_create", "[error] connect a companion before scheduling")
    nudge = assistant._invalid_tool_args_nudge("automation_create", "bad json")
    assert "not valid JSON" in nudge


def test_normalize_todos_statuses_and_cap():
    todos = assistant._normalize_todos({"todos": [
        {"content": "one", "status": "in_progress", "priority": "high"},
        {"content": "", "status": "pending"},
        {"content": "two", "status": "bogus"},
        "not a dict",
    ]})
    assert [t["content"] for t in todos] == ["one", "two"]
    assert todos[0]["status"] == "in_progress"
    assert todos[1]["status"] == "pending"
    assert "priority" not in todos[1]


def test_master_todos_store_roundtrip(monkeypatch):
    store = {}
    published = []
    monkeypatch.setattr(assistant, "_read_store", lambda o, k="": dict(store))
    def write(o, d, k=""):
        store.clear(); store.update(d)
    monkeypatch.setattr(assistant, "_write_store", write)
    monkeypatch.setattr(assistant.assistant_events, "publish",
                        lambda owner, ev: published.append((owner, ev)))
    todos = [{"content": "step", "status": "pending"}]
    assistant._set_master_todos("owner", "key", "chat1", todos)
    assert assistant._load_master_todos("owner", "key", "chat1") == todos
    assert assistant._load_master_todos("owner", "key", "other") == []
    assert published[-1][1]["type"] == "todos"
    assert published[-1][1]["chat_id"] == "chat1"
    assert published[-1][1]["todos"] == todos


def test_todo_summary_demands_after_step_update():
    out = assistant._todo_summary([
        {"content": "first", "status": "completed"},
        {"content": "second", "status": "in_progress"},
    ])
    assert "Next: second" in out
    assert "Update this list again before starting the next step." in out


def test_todo_tool_is_available_to_master_and_subagents():
    import types
    c = types.SimpleNamespace(terminal_enabled=False, collection="",
                              embedding_model="", mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": []}
    main, _ = assistant._assistant_tool_specs(ctx, c)
    sub, _ = assistant._assistant_tool_specs(ctx, c, allow_agents=False,
                                            for_subagent=True)
    assert "update_todos" in {t["function"]["name"] for t in main}
    assert "update_todos" in {t["function"]["name"] for t in sub}


def test_agent_fallback_result_never_empty():
    out = assistant._agent_fallback_result({
        "todos": [{"content": "step one", "status": "completed"}],
        "steps": [{"kind": "tool_result", "name": "run_terminal",
                   "text": "file created"}],
    })
    assert "step one" in out and "file created" in out
    assert assistant._agent_fallback_result({})


def test_prompt_requires_folding_agent_reports(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "fold every sub-agent report" in out
    assert "Never end a turn empty" in out



def test_default_prompt_keeps_brevity_and_batching(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="")
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "Brevity contract" in out
    assert "Tool batching" in out
    assert "Tool schemas are injected separately" in out
    assert "combine a small batch of completed steps" in out
    assert "Tool economy" in out
    assert "Capability demonstrations" in out
    assert "source of truth" in out
    assert "never mark it completed" in out
    assert "Creating or updating the list is not a stopping point" in out


def test_model_context_cloud_uses_provider_budget():
    assert (assistant._model_context_tokens("ollama:gpt-oss:120b")
            == assistant.OLLAMA_CLOUD_CONTEXT)


def test_cloud_models_are_gated_by_user_key(monkeypatch):
    monkeypatch.setattr(assistant._control_identity, "__call__", lambda: False)
    monkeypatch.setattr(assistant.secrets_vault, "ollama_api_key_set",
                        lambda owner="": True)
    monkeypatch.setattr(assistant, "_cloud_models_cached",
                        lambda owner="": ["gpt-oss:120b"])
    assert assistant._cloud_model_allowed("ollama:gpt-oss:120b", "owner")
    assert not assistant._cloud_model_known("ollama:other:70b", "owner")
    monkeypatch.setattr(assistant.secrets_vault, "ollama_api_key_set",
                        lambda owner="": False)
    assert not assistant._cloud_model_allowed("ollama:gpt-oss:120b", "owner")


def test_cloud_balance_summary_parses_plans():
    modern = assistant._cloud_balance_summary({
        "included": {"balance_usd": 12.5, "allowance_usd": 50,
                     "period": {"until": "2026-10-01T00:00:00Z"}},
        "purchased": {"balance_usd": 3},
    })
    assert modern["included_usd"] == 12.5
    assert modern["allowance_usd"] == 50
    assert modern["purchased_usd"] == 3
    legacy = assistant._cloud_balance_summary({
        "included": {"session": {"remaining_percent": 75},
                     "weekly": {"remaining_percent": 40}},
        "purchased": {"balance_usd": 0},
    })
    assert legacy["session_percent"] == 75
    assert legacy["weekly_percent"] == 40


def test_ollama_vision_classification():
    assert assistant._ollama_vision_model("qwen3-vl:235b")
    assert assistant._ollama_vision_model("llama3.2-vision:90b")
    assert assistant._ollama_vision_model("gemma3:27b")
    assert not assistant._ollama_vision_model("gpt-oss:120b")
    assert not assistant._ollama_vision_model("deepseek-v3.1:671b")


def test_cloud_subagent_capacity_uses_plan_setting(monkeypatch):
    from assistant_agents import (capacity_for_model, subagent_capacity,
                                  context_per_slot, OLLAMA_CLOUD_CONTEXT)
    import assistant_agents
    monkeypatch.setattr(assistant_agents, "cloud_concurrency", lambda: 10)
    assert capacity_for_model("ollama:kimi-k3") == 10
    assert subagent_capacity("ollama:kimi-k3") == 9
    assert context_per_slot("ollama:kimi-k3") == OLLAMA_CLOUD_CONTEXT


def test_settings_fanout_is_owner_scoped():
    owner = "settings-sync-test"
    q = assistant._settings_subscribe(owner)
    assistant._settings_publish(owner, {"chat_model": "m"}, "client-1")
    msg = q.get_nowait()
    assert msg["settings"]["chat_model"] == "m"
    assert msg["client_id"] == "client-1"
    assistant._settings_unsubscribe(owner, q)
    import assistant_events
    assert owner not in assistant_events._SUBS


def test_companion_harness_workspace_roundtrip():
    import time
    from companion_harness import set_workspace, workspace, _harness
    h = _harness("ws-test", "default")
    h["last_poll"] = time.time()
    set_workspace("ws-test", "/work/example")
    assert workspace("ws-test") == "/work/example"
    set_workspace("ws-test", "")
    assert workspace("ws-test") == ""


def test_desktop_agent_state_requires_connection(monkeypatch):
    monkeypatch.setattr(assistant, "_owner", lambda request: "o")
    monkeypatch.setattr(assistant.companion_harness, "active",
                        lambda owner: {"workspace": "/work/example"})
    st = assistant._desktop_agent_state(object())
    assert st["desktop_agent"] and st["desktop_agent_connected"]
    assert st["desktop_agent_workspace"] == "/work/example"
    monkeypatch.setattr(assistant.companion_harness, "active",
                        lambda owner: None)
    st = assistant._desktop_agent_state(object())
    assert not st["desktop_agent"] and not st["desktop_agent_connected"]
    assert st["desktop_agent_workspace"] == ""


def test_desktop_agent_tools_are_gated():
    import types
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[])
    base_ctx = {"terminal_installed": False, "mcp": []}
    tools, _ = assistant._assistant_tool_specs(base_ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert "read" not in names and "edit" not in names
    ctx = dict(base_ctx, desktop_agent_connected=True,
               desktop_agent_workspace="/work/example")
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert {"read", "list_dir", "glob", "grep", "write", "edit", "patch",
            "git_status", "git_diff", "worktree_list"} <= names
    assert dispatch["read"]["kind"] == "fs"


def test_desktop_fs_tool_dispatches_to_harness(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout, **kwargs):
        assert owner == "o" and job["kind"] == "fs" and job["op"] == "read"
        return {"ok": True, "data": {"content": "hello"}}

    async def no_transform(owner, stage, payload):
        return dict(payload or {}, allow=True)
    monkeypatch.setattr(assistant, "_terminal_target", lambda owner, key="": "companion")
    monkeypatch.setattr(assistant.companion_harness, "connected",
                        lambda owner, hid=None: True)
    monkeypatch.setattr(assistant.companion_harness, "workspace",
                        lambda owner, hid=None: "/work/example")
    monkeypatch.setattr(assistant, "_desktop_plugin_transform", no_transform)
    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    out = asyncio.run(assistant._execute_tool_text(
        "read", {"path": "a.txt"}, {"kind": "fs", "op": "read"},
        "u", "s", owner="o"))
    assert "hello" in out


def test_permission_defaults_and_saved_approvals():
    assert assistant._permission_effect("read", "src/a.py", []) == "allow"
    assert assistant._permission_effect("edit", "src/a.py", []) == "ask"
    rules = [{"action": "edit", "resource": "src/*", "effect": "allow"}]
    assert assistant._permission_effect("edit", "src/a.py", rules) == "allow"
    assert assistant._permission_effect("edit", "secret.txt", rules) == "ask"
    assert assistant._permission_effect("shell", "git status", []) == "ask"


def test_permission_gate_denies_when_no_interactive_queue():
    import asyncio
    spec = {"kind": "fs", "op": "write"}
    out = asyncio.run(assistant._permission_gate(
        "write", {"path": "a.txt", "content": "x"}, spec, "owner",
        "", "user", None))
    assert out.startswith("[denied]")


def test_desktop_project_context_reads_agents_md(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout):
        assert job["op"] == "project_context"
        return {"ok": True, "data": {"files": [
            {"path": "AGENTS.md", "text": "Run tests."}]}}

    monkeypatch.setattr(assistant.companion_harness, "workspace",
                        lambda owner: "/work/project")
    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    assistant._PROJECT_CTX_CACHE.pop("ctx-owner", None)
    files = asyncio.run(assistant._desktop_project_context("ctx-owner"))
    assert files[0]["path"] == "AGENTS.md"
    assert "Run tests" in files[0]["text"]


def test_agent_profiles_and_command_expansion():
    profiles = assistant._agent_profiles("p", "")
    ids = {p["id"] for p in profiles}
    assert "review" not in ids and "build" not in ids
    assert "plan" not in ids and "explore" not in ids
    text, cmd = assistant._expand_command("/explain src/app.py", "p", "")
    assert cmd["name"] == "explain"
    assert "src/app.py" in text and "short examples" in text


def test_agent_profile_permission_overrides_saved_allow():
    saved = [{"action": "edit", "resource": "*", "effect": "allow"}]
    agent = [{"action": "edit", "resource": "*", "effect": "deny"}]
    assert assistant._permission_effect(
        "edit", "src/a.py", saved + agent) == "deny"


def test_desktop_plugin_tools_and_permission():
    import types
    c = types.SimpleNamespace(collection="", embedding_model="",
                              terminal_enabled=False, mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": [],
           "desktop_agent_connected": True,
           "desktop_plugin_tools": [{
               "id": "acme", "tool": "greet",
               "description": "Greet", "input_schema": {
                   "type": "object", "properties": {}}}]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert "plugin_acme_greet" in names
    assert dispatch["plugin_acme_greet"]["kind"] == "plugin"
    assert assistant._permission_effect("plugin", "acme:greet", []) == "ask"
    c.plugin_tools = []
    tools2, _ = assistant._assistant_tool_specs(ctx, c)
    assert "plugin_acme_greet" not in {t["function"]["name"] for t in tools2}
    c.plugin_tools = ["acme:greet"]
    tools3, _ = assistant._assistant_tool_specs(ctx, c)
    assert "plugin_acme_greet" in {t["function"]["name"] for t in tools3}


def test_skill_tool_specs_and_loading(monkeypatch, tmp_path):
    import types
    skill_dir = tmp_path / "git-release"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: Git Release\ndescription: release\n---\nDo the release.\n")
    (skill_dir / "notes.txt").write_text("support\n")
    monkeypatch.setattr(assistant.skills, "_dir", lambda: str(tmp_path))
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[], skills=["git-release"])
    ctx = {"terminal_installed": False, "mcp": [],
           "skills": [{"slug": "git-release", "name": "Git Release"}]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    assert "skill" in {t["function"]["name"] for t in tools}
    out = __import__("asyncio").run(assistant._execute_tool_text(
        "skill", {"slug": "git-release"}, dispatch["skill"],
        "u", "s", owner="o"))
    assert "Do the release" in out
    out = __import__("asyncio").run(assistant._execute_tool_text(
        "skill", {"slug": "git-release", "path": "notes.txt"},
        dispatch["skill"], "u", "s", owner="o"))
    assert "support" in out


def test_mcp_resource_prompt_tools_are_selected_only():
    import types
    c = types.SimpleNamespace(collection="", embedding_model="",
                              terminal_enabled=False, mcp_servers=None)
    ctx = {"terminal_installed": False, "mcp": [{
        "namespace": "docs", "status": "connected", "tools": []}]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert {"mcp_list_resources", "mcp_read_resource",
            "mcp_list_prompts", "mcp_get_prompt"} <= names
    assert dispatch["mcp_read_resource"]["servers"] == ["docs"]


def test_command_shell_blocks_desktop_only(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout):
        return {"ok": True, "output": "blocked-output"}

    class Req:
        pass
    monkeypatch.setattr(assistant.companion_harness, "connected", lambda o: True)
    monkeypatch.setattr(assistant.companion_harness, "workspace",
                        lambda o: "/work")
    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    out = asyncio.run(assistant._expand_command_shells(
        "before !`git status` after", "o", Req()))
    assert "blocked-output" in out and "before" in out and "after" in out
    monkeypatch.setattr(assistant.companion_harness, "connected", lambda o: False)
    out = asyncio.run(assistant._expand_command_shells(
        "x !`git status`", "o", Req()))
    assert "skipped" in out


def test_plugin_commands_and_agents_merge():
    cmds = [{"name": "plugin-demo-hello", "template": "Say $ARGUMENTS"}]
    text, cmd = assistant._expand_command(
        "/plugin-demo-hello hi", "p", "", extra=cmds)
    assert cmd and text == "Say hi"
    agents = [{"id": "plugin-demo-helper", "name": "Helper", "system": "Help"}]
    prof = assistant._agent_profile("p", "", "plugin-demo-helper", extra=agents)
    assert prof and prof["name"] == "Helper"


def test_desktop_plugin_transform(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout):
        assert job["op"] == "plugin_transform"
        return {"ok": True, "data": {"allow": True, "system": "changed"}}

    monkeypatch.setattr(assistant.companion_harness, "workspace",
                        lambda o: "/work")
    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    out = asyncio.run(assistant._desktop_plugin_transform(
        "o", "prompt", {"system": "base"}))
    assert out["system"] == "changed"


def test_mcp_instructions_are_lazy():
    ctx = {"skills": [], "mcp": [{
        "namespace": "docs", "instructions": "Search before creating.",
        "tools": [{"name": "find", "description": "find"}]}]}
    out = assistant._context_prompt(ctx, False, True)
    assert "Search before creating" not in out
    assert "mcp_server_instructions" in out


def test_mcp_prompts_become_commands():
    ctx = {"mcp": [{"namespace": "docs", "status": "connected",
                    "prompts": [{"name": "find", "description": "Find docs",
                                 "arguments": ["query"]}],
                    "tools": []}]}
    cmds = assistant._mcp_prompt_commands(ctx)
    assert cmds[0]["name"] == "docs:find"
    text, cmd = assistant._expand_command(
        "/docs:find hello", "p", "", extra=cmds)
    assert cmd["mcp"]["name"] == "find"
    assert cmd["_args"] == ["hello"]


def test_custom_provider_store_and_resolution(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.runtime_paths, "data_dir",
                        lambda: str(tmp_path))
    assistant._save_providers("prov-owner", "", [{
        "id": "acme", "name": "Acme", "base_url": "https://api.acme.test/v1",
        "api_key": "secret", "models": ["m1"], "context": 65536,
    }])
    p = assistant._provider_for_model("prov-owner", "", "prov:acme:m1")
    assert p and p["base_url"] == "https://api.acme.test/v1"
    assert p["model"] == "m1" and p["api_key"] == "secret"
    pub = assistant._public_providers("prov-owner", "")
    assert pub[0]["api_key_set"] is True and "api_key" not in pub[0]
    # Blank key on save preserves the existing secret.
    assistant._save_providers("prov-owner", "", [{
        "id": "acme", "base_url": "https://api.acme.test/v1",
        "models": ["m1"],
    }])
    assert assistant._provider_for_model(
        "prov-owner", "", "prov:acme:m1")["api_key"] == "secret"


def test_multiple_harnesses_selection():
    import time
    from companion_harness import (_harness, harnesses, select, selected,
                                   workspace, set_workspace)
    for hid, ws in (("rig-a", "/work/a"), ("rig-b", "/work/b")):
        h = _harness("multi-test", hid)
        h["last_poll"] = time.time()
        h["name"] = hid
        set_workspace("multi-test", ws, hid)
    assert select("multi-test", "rig-b")
    assert selected("multi-test") == "rig-b"
    assert workspace("multi-test") == "/work/b"
    assert len(harnesses("multi-test")) == 2


def test_select_none_disables_harness_routing():
    import time
    from companion_harness import (_harness, select, selected, active,
                                   connected, set_workspace)
    h = _harness("none-test", "rig")
    h["last_poll"] = time.time()
    set_workspace("none-test", "/work", "rig")
    assert connected("none-test")
    assert select("none-test", "none")
    assert selected("none-test") == "none"
    assert not connected("none-test")
    assert active("none-test") is None


def test_permission_full_bypass(monkeypatch):
    import asyncio
    monkeypatch.setattr(assistant, "_load_settings",
                        lambda owner, key: {"bypass_permissions": True})
    spec = {"kind": "fs", "op": "write"}
    out = asyncio.run(assistant._permission_gate(
        "write", {"path": "a.txt", "content": "x"}, spec, "owner",
        "", "user", None))
    assert out == ""


def test_mcp_tool_call_dispatches(monkeypatch):
    import asyncio
    import types

    async def fake_call(server_id, tool, args):
        assert server_id == "srv" and tool == "echo" and args == {"q": 1}
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(text="mcp-ok")])

    monkeypatch.setattr(assistant.mcp_manager, "call_tool", fake_call)
    spec = {"kind": "mcp", "server_id": "srv", "tool": "echo",
            "destructive": False}
    out = asyncio.run(assistant._execute_tool_text(
        "mcp__demo__echo", {"q": 1}, spec, "u", "s", owner="o"))
    assert out == "mcp-ok"


def test_mcp_destructive_tool_is_blocked(monkeypatch):
    import asyncio
    monkeypatch.setattr(assistant.scoping, "destructive_allowed", lambda: False)
    spec = {"kind": "mcp", "server_id": "srv", "tool": "delete",
            "destructive": True}
    out = asyncio.run(assistant._execute_tool_text(
        "mcp__demo__delete", {}, spec, "u", "s", owner="o"))
    assert "not permitted" in out


def test_plugin_tool_call_dispatches(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout):
        assert job["op"] == "plugin_tool"
        assert job["args"]["plugin"] == "acme"
        assert job["args"]["tool"] == "greet"
        return {"ok": True, "data": {"content": "plugin-ok"}}

    monkeypatch.setattr(assistant.companion_harness, "workspace",
                        lambda owner: "/work")
    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(assistant, "_load_settings",
                        lambda owner, key: {"bypass_permissions": True})
    spec = {"kind": "plugin", "plugin": "acme", "tool": "greet"}
    out = asyncio.run(assistant._execute_tool_text(
        "plugin_acme_greet", {"name": "Ada"}, spec, "u", "s", owner="o",
        companion=True))
    assert out == "plugin-ok"


def test_desktop_plugin_catalog_works_without_workspace(monkeypatch):
    import asyncio

    async def fake_enqueue(owner, job, timeout):
        assert job["op"] == "plugin_catalog"
        return {"ok": True, "data": {"tools": [], "plugins": [{"id": "p"}]}}

    monkeypatch.setattr(assistant.companion_harness, "enqueue_job", fake_enqueue)
    assistant._PLUGIN_TOOLS_CACHE.pop("plug-owner", None)
    cat = asyncio.run(assistant._desktop_plugin_catalog("plug-owner"))
    assert cat["plugins"][0]["id"] == "p"


def test_assistant_config_does_not_block_on_companion_catalog(monkeypatch):
    import asyncio
    monkeypatch.setattr(assistant, "_owner", lambda request: "cfg-owner")
    monkeypatch.setattr(assistant, "_context", lambda request: {"chat": []})
    monkeypatch.setattr(assistant.companion_harness, "connected", lambda owner: True)
    async def boom(owner):
        raise AssertionError("config must not enqueue plugin catalog")
    monkeypatch.setattr(assistant, "_desktop_plugin_catalog", boom)
    assistant._PLUGIN_TOOLS_CACHE.pop("cfg-owner", None)
    out = asyncio.run(assistant.assistant_config(object()))
    assert out["chat"] == []


def test_ask_user_always_has_options_and_custom_answer():
    qs = assistant._normalize_ask_questions({
        "question": "Which approach?",
        "options": [{"label": "Fast"}],
    })
    assert len(qs[0]["options"]) >= 2
    assert qs[0]["allow_custom"] is True


def test_plugin_transform_cannot_drop_latest_user_message():
    msgs = [{"role": "user", "content": "inspect my home files"}]
    out = assistant._ensure_latest_user([], "inspect my home files")
    assert out == [{"role": "user", "content": "inspect my home files"}]
    assert assistant._ensure_latest_user(msgs, "inspect my home files") == msgs


def test_automation_tools_are_exposed():
    import types
    c = types.SimpleNamespace(collection="", embedding_model="", skills=[],
                              mcp_servers=[], terminal_enabled=False)
    ctx = {"terminal_installed": False, "mcp": []}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert {"automation_list", "automation_create", "automation_run",
            "automation_toggle", "automation_delete"} <= names
    assert dispatch["automation_create"]["kind"] == "automation"


def test_terminal_target_defaults_to_sandbox(monkeypatch):
    monkeypatch.setattr(assistant, "_load_settings", lambda owner, key="": {})
    assert assistant._terminal_target("owner") == "sandbox"
    monkeypatch.setattr(assistant, "_load_settings",
                        lambda owner, key="": {"terminal_target": "farm"})
    assert assistant._terminal_target("owner") == "farm"


def test_decision_layer_is_injected_only_when_configured(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")

    def cfg(decision_model):
        return types.SimpleNamespace(
            collection="", embedding_model="", skills=[], mcp_servers=[],
            pinned_docs=[], terminal_enabled=False, system_prompt="",
            decision_model=decision_model)

    ctx = {"skills": [], "mcp": [], "terminal_installed": False,
           "decision": ["laya"]}
    with_dec = assistant._dynamic_system_prompt(ctx, cfg("laya"), None)
    without = assistant._dynamic_system_prompt(ctx, cfg(""), None)
    assert "Decision layer" in with_dec and "ask_decision" in with_dec
    assert "fall back" in with_dec and "below 0.5" in with_dec
    assert "Decision layer" not in without

    tools, dispatch = assistant._assistant_tool_specs(ctx, cfg("laya"))
    names = {t["function"]["name"] for t in tools}
    assert "ask_decision" in names
    assert dispatch["ask_decision"] == {"kind": "decision", "model": "laya"}
    tools, dispatch = assistant._assistant_tool_specs(ctx, cfg(""))
    assert "ask_decision" not in {t["function"]["name"] for t in tools}


def test_decision_tool_returns_confidence_and_fallback(monkeypatch):
    class Resp:
        status_code = 200
        def json(self):
            return {"answers": {"route": {
                "choice": "route-a", "confidence": 0.72,
                "probabilities": {"route-a": 0.72, "route-b": 0.28}}}}

    seen = {}
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, **k):
            seen["url"] = url
            seen["json"] = k.get("json")
            return Resp()

    monkeypatch.setattr(assistant.httpx, "AsyncClient", lambda *a, **k: Client())
    monkeypatch.setattr(assistant, "_gateway_url", lambda p: "http://x" + p)
    monkeypatch.setattr(assistant, "_gateway_headers", lambda r: {})
    out = json.loads(__import__("asyncio").run(assistant._handle_decision_tool(
        {"state": "two jobs", "question": "which?", "options": ["route-a", "route-b"]},
        "laya", None)))
    assert out["choice"] == "route-a"
    assert out["confidence"] == 0.72
    assert out["inconclusive"] is False
    assert "first-pass" in out["guidance"]
    assert seen["url"].endswith("/v1/systemone")
    assert "chat/completions" not in seen["url"]
    assert seen["json"]["questions"]["route"]["criteria"] == {
        "route-a": None, "route-b": None}


def test_clean_messages_preserves_sanitized_tool_trace():
    out = assistant._clean_messages([{
        "role": "assistant", "content": "done",
        "tools": [{"name": "ask_decision",
                  "args": {"state": "x", "options": ["a", "b"]},
                  "output": "{\"choice\":\"a\"}"}],
    }])
    tools = out[0]["tools"]
    assert tools[0]["name"] == "ask_decision"
    assert '"options"' in tools[0]["args"]
    assert tools[0]["output"] == '{"choice":"a"}'


def test_history_keeps_newest_when_over_limit(monkeypatch):
    """A long chat must drop the OLDEST turns, not the recent ones."""
    monkeypatch.delenv("FARM_ASSISTANT_MAX_MESSAGES", raising=False)
    monkeypatch.setattr(assistant, "_MAX_HISTORY", 5)
    msgs = [{"role": "user", "content": f"m{i}"} for i in range(10)]
    cleaned = assistant._clean_messages(msgs)
    assert [m["content"] for m in cleaned] == ["m5", "m6", "m7", "m8", "m9"]


def test_history_limit_is_configurable(monkeypatch):
    monkeypatch.setenv("FARM_ASSISTANT_MAX_MESSAGES", "3")
    msgs = [{"role": "user", "content": f"m{i}"} for i in range(6)]
    cleaned = assistant._clean_messages(msgs)
    assert [m["content"] for m in cleaned] == ["m3", "m4", "m5"]


def test_history_limit_bad_env_falls_back(monkeypatch):
    monkeypatch.setenv("FARM_ASSISTANT_MAX_MESSAGES", "nope")
    monkeypatch.setattr(assistant, "_MAX_HISTORY", 400)
    assert assistant._max_history() == 400


def test_cloud_model_context_uses_discovered_value(monkeypatch):
    """Cloud models must use their real context (1M), not the 32k fallback."""
    monkeypatch.setattr(assistant.assistant_agents, "cloud_context",
                        lambda mid: 1048576)
    assert assistant._model_context_tokens(
        "ollama:deepseek-v4.1-flash:1017") == 1048576


def test_bulk_delete_empty_render_resets_controls():
    """Mass-delete that empties a list must reset the bulk bar, not leave a
    frozen Delete(N). Source contract for the chat/agent early-return branches."""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "ui", "static", "app.js"), encoding="utf-8") as f:
        js = f.read()
    assert "Empty branch still has to reset the bulk bar" in js
    assert "Reset the bulk controls even when the list is now empty" in js


def test_chat_backend_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant.runtime_paths, "data_dir",
                        lambda: str(tmp_path))
    owner, key = "backend-user", ""
    c = assistant._create_chat(owner, "pinned", key)
    assert c.get("backend") == ""
    assistant._set_chat_backend(owner, c["id"], key, "claude-code")
    assert assistant._chat_backend(owner, key, c["id"]) == "claude-code"
    assert assistant._get_chat(owner, c["id"], key)["backend"] == "claude-code"


def test_backend_refusal_text_names_code():
    txt = assistant._backend_refusal_text(
        "claude-code", {"ok": False, "code": "harness_offline"})
    assert "claude-code" in txt and "offline" in txt


def test_save_memory_uses_brain_when_owner(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path))
    out = asyncio.run(assistant._save_memory(
        "farms", "nomic", "remember the vault path", "Vault", owner="own1"))
    assert "brain" in out
    from farm_addons import memory_brain as mb
    hits = mb.recall("own1", scopes=None, query="vault")
    assert hits and hits[0]["origin"] == "owner"
    assert hits[0]["scope"] == "private:own1"


def test_recall_brain_scope_isolation(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path))
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")
    from farm_addons import memory_brain as mb
    mb.remember("o1", scope="private:o1", kind="fact",
                text="secret plan", origin="owner")
    mb.remember("o1", scope="org:o1", kind="fact",
                text="public plan", origin="owner")
    main = asyncio.run(assistant._recall(
        "", "", "plan", 4, owner="o1",
        scopes=["private:o1", "org:o1"], legacy=False))
    sub = asyncio.run(assistant._recall(
        "", "", "plan", 4, owner="o1",
        scopes=["org:o1", "team:o1"], legacy=False))
    assert {h["scope"] for h in main} == {"private:o1", "org:o1"}
    assert {h["scope"] for h in sub} == {"org:o1"}


def test_memory_retrieval_settings_keys():
    assert {"memory_graph", "memory_rerank"} <= assistant._SETTINGS_KEYS


def test_recall_rerank_applies_local_reranker(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    from farm_addons import memory_brain as mb
    from farm_addons import rerank as rr
    mb.remember("o", scope="org:o", kind="fact", text="alpha fact",
                origin="owner")
    mb.remember("o", scope="org:o", kind="fact", text="beta fact",
                origin="owner")
    seen = {}

    def fake(query, texts):
        seen["texts"] = list(texts)
        return {"order": [1, 0], "scores": [0.0] * len(texts),
                "method": "fake"}

    monkeypatch.setattr(rr, "rerank", fake)
    out = asyncio.run(assistant._recall(
        "", "", "fact", 4, owner="o", scopes=["org:o"], legacy=False,
        rerank=True))
    assert len(seen.get("texts") or []) >= 2
    assert out[0]["text"] == seen["texts"][1]


def test_recall_graph_lane_excludes_superseded(monkeypatch, tmp_path):
    import asyncio, time
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    from farm_addons import memory_brain as mb
    now = time.time()
    mb.remember("o", scope="org:o", kind="fact",
                text="the vault is on nas", origin="owner",
                subject="vault", predicate="is_on", object="nas",
                valid_from=now - 100)
    mb.remember("o", scope="org:o", kind="fact",
                text="the vault is on synology", origin="owner",
                subject="vault", predicate="is_on", object="synology",
                valid_from=now - 50)
    out = asyncio.run(assistant._recall(
        "", "", "vault", 4, owner="o", scopes=["org:o"], legacy=False,
        graph=True))
    texts = [h["text"] for h in out]
    assert any("synology" in t for t in texts)
    assert all("on nas" not in t for t in texts)


def test_recall_includes_board_and_run_scopes(monkeypatch, tmp_path):
    import asyncio, time
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    from farm_addons import memory_brain as mb
    mb.remember("o", scope="board:b1", kind="episode",
                text="board says the vault is on nas", origin="agent",
                session="run", source="s1", created=time.time(),
                unique=True)
    mb.remember("o", scope="run:r1", kind="note",
                text="run says deploy the gateway", origin="agent",
                session="run", created=time.time())
    out = asyncio.run(assistant._recall(
        "", "", "vault", 4, owner="o",
        scopes=["private:o", "org:o", "board:*", "run:*"], legacy=False))
    assert any("vault" in h["text"] for h in out)
    out2 = asyncio.run(assistant._recall(
        "", "", "gateway", 4, owner="o",
        scopes=["private:o", "org:o", "board:*", "run:*"], legacy=False))
    assert any("gateway" in h["text"] for h in out2)


def test_save_memory_structured_feeds_graph(monkeypatch, tmp_path):
    import asyncio, time
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    out = asyncio.run(assistant._save_memory(
        "", "", "the vault is on nas", "Vault", owner="o",
        subject="vault", predicate="is_on", object="nas",
        valid_from="2024-01-01"))
    assert "brain" in out
    from farm_addons import memory_brain as mb
    hits = mb.graph_recall("o", query="vault", scopes=["private:o"],
                           as_of=time.time() + 10)
    assert hits and any(x["object"] == "nas" for x in hits)


def test_recall_as_of_historical_fact(monkeypatch, tmp_path):
    import asyncio, time
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    from farm_addons import memory_brain as mb
    now = time.time()
    mb.remember("o", scope="org:o", kind="fact",
                text="the vault is on nas", origin="owner",
                subject="vault", predicate="is_on", object="nas",
                valid_from=now - 100)
    mb.remember("o", scope="org:o", kind="fact",
                text="the vault is on synology", origin="owner",
                subject="vault", predicate="is_on", object="synology",
                valid_from=now - 50)
    old = asyncio.run(assistant._recall(
        "", "", "vault", 4, owner="o", scopes=["org:o"], legacy=False,
        graph=True, as_of=now - 75))
    cur = asyncio.run(assistant._recall(
        "", "", "vault", 4, owner="o", scopes=["org:o"], legacy=False,
        graph=True, as_of=now))
    assert any("on nas" in h["text"] for h in old)
    assert any("synology" in h["text"] for h in cur)
    assert all("synology" not in h["text"] for h in old)


def test_extract_model_setting_key():
    assert "extract_model" in assistant._SETTINGS_KEYS


def test_review_target_model_override(monkeypatch):
    import assistant_chief as ch
    import routes.assistant as A
    monkeypatch.setattr(ch, "_owner_token", lambda o: "tok")
    monkeypatch.setattr(A, "_load_settings",
                        lambda o, k: {"chat_model": "chat"})
    monkeypatch.setattr(A, "_gateway_url", lambda base: "http://gw")
    t = ch._target("o", model="extract")
    assert t["model"] == "extract" and t["base"] == "http://gw"


def test_recall_skips_legacy_after_brain_hit(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    from farm_addons import memory_brain as mb
    mb.remember("o", scope="private:o", kind="fact",
                text="zazi loves pie", origin="owner")
    called = {"embed": False}

    async def fail_embed(model, texts):
        called["embed"] = True
        raise RuntimeError("embedding backend down")

    monkeypatch.setattr(assistant.ingest, "embed_texts", fail_embed)
    out = asyncio.run(assistant._recall(
        "zazi-assistant-farm", "nomic", "pie", 4, owner="o",
        scopes=["private:o"], legacy=True))
    assert any("pie" in h["text"] for h in out)
    assert called["embed"] is False


def test_recall_legacy_failure_is_nonfatal(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")

    async def fail_embed(model, texts):
        raise RuntimeError("embedding backend down")

    monkeypatch.setattr(assistant.ingest, "embed_texts", fail_embed)
    out = asyncio.run(assistant._recall(
        "zazi-assistant-farm", "nomic", "pie", 4, owner="o",
        scopes=["private:o"], legacy=True))
    assert out == []


def test_recall_reads_obsidian_notes_when_available(monkeypatch, tmp_path):
    import asyncio
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Vault.md").write_text("The vault is on the NAS.\n", encoding="utf-8")
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: str(vault))
    out = asyncio.run(assistant._recall(
        "", "", "vault nas", 4, owner="o",
        scopes=["private:o"], legacy=False))
    assert any(h.get("source", "").startswith("obsidian:") for h in out)


def test_memory_tools_available_with_notes_only(monkeypatch):
    import types
    monkeypatch.setattr(assistant.memory_router, "notes_available",
                        lambda: True)
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    names = {t["function"]["name"] for t in tools}
    assert {"search_memory", "save_memory", "save_note"} <= names
    assert dispatch["search_memory"]["collection"] == ""
    assert dispatch["save_note"]["kind"] == "note_save"


def test_memory_route_fallback_disables_thinking(monkeypatch):
    import asyncio
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"choices": [{"message": {
                "content": '{"lane":"notes","confidence":0.82}'}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["body"] = json
            return FakeResponse()

    monkeypatch.setattr(assistant.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(assistant, "_gateway_url", lambda path: path)
    monkeypatch.setattr(assistant, "_gateway_headers", lambda request: {})
    out = asyncio.run(assistant._memory_route_fallback(
        "ambiguous request", ["brain", "notes"], "qwen3-5-4b-q4-0--config-1",
        type("R", (), {})()))
    assert out["choice"] == "notes"
    assert captured["body"]["chat_template_kwargs"]["enable_thinking"] is False


def test_unified_prompt_is_focused(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="",
        code_mode=True)
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "Request handling" in out
    assert "smallest correct diff" in out
    assert "test/lint/typecheck" in out
    assert "before the first tool call" in out
    assert "Tool batching" in out
    assert "Tool schemas are injected separately" in out
    assert "Todo discipline" in out
    assert "AGENTS.md" in out and "CLAUDE.md" in out


def test_code_mode_setting_is_coerced_to_bool():
    assert assistant._setting_bool("True") is True
    assert assistant._setting_bool("false") is False
    assert assistant._setting_bool(0) is False
    assert "code_mode" in assistant._BOOL_SETTINGS


def test_run_terminal_exposes_timeout_and_clamps():
    import types
    c = types.SimpleNamespace(
        terminal_enabled=True, collection="", embedding_model="",
        mcp_servers=[], skills=[], prompts=[], plugin_tools=[], image="",
        images=[], system_prompt="", chat_id="", model="")
    tools, dispatch = assistant._assistant_tool_specs(
        {"skills": [], "mcp": [], "terminal_installed": True}, c)
    tool = next(t for t in tools
                if t["function"]["name"] == "run_terminal")
    prop = tool["function"]["parameters"]["properties"]["timeout_seconds"]
    assert prop["maximum"] == 600
    assert dispatch["run_terminal"]["kind"] == "terminal"
    assert assistant._terminal_timeout({}) == 120
    assert assistant._terminal_timeout({"timeout_seconds": 9999}) == 600
    assert assistant._terminal_timeout({"timeout_seconds": 1}) == 5


def test_native_machine_tools_are_exposed():
    import types
    c = types.SimpleNamespace(
        collection="", embedding_model="", terminal_enabled=False,
        mcp_servers=[], skills=[], prompts=[], plugin_tools=[],
        image="", images=[], system_prompt="", chat_id="", model="")
    tools, dispatch = assistant._assistant_tool_specs(
        {"skills": [], "mcp": [], "terminal_installed": True}, c)
    names = {t["function"]["name"] for t in tools}
    assert {"machine_list", "machine_select"} <= names
    assert dispatch["machine_list"]["kind"] == "machine"
    assert dispatch["machine_select"]["op"] == "select"


def test_code_prompt_checks_repo_instruction_files(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="",
        code_mode=True)
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "AGENTS.md" in out and "CLAUDE.md" in out


def test_unified_prompt_covers_code_workflow(monkeypatch):
    import types
    monkeypatch.setattr(assistant, "_login_name", lambda request: "tester")
    monkeypatch.setattr(assistant.memory_router, "_vault", lambda *_a: "")
    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="",
        code_mode=True)
    out = assistant._dynamic_system_prompt(
        {"skills": [], "mcp": [], "terminal_installed": False}, c, None)
    assert "Request handling" in out
    assert "AGENTS.md" in out and "CLAUDE.md" in out
    assert "neighboring files" in out
    assert "smallest correct diff" in out
    assert "report the exact commands and results" in out


def test_answered_question_is_announced_to_every_client():
    import asyncio
    import assistant_events

    async def run():
        sub = assistant_events.subscribe("ask-sync-test")
        q = asyncio.Queue()
        task = asyncio.create_task(assistant._ask_user(
            {"question": "Pie?", "options": ["Apple", "Cherry"]}, "", q))
        _kind, ev = await q.get()
        qid = ev["ask_user"]["id"]
        assistant._ASK_PENDING[qid]["future"].set_result(
            {"answers": [{"selected": ["Apple"], "custom": ""}]})
        assert "Apple" in await task
        assert qid not in assistant._ASK_PENDING
        got = [sub.get_nowait() for _ in range(sub.qsize())]
        assistant_events.unsubscribe("ask-sync-test", sub)
        assert {"type": "ask_user_resolved", "id": qid} in got

    asyncio.run(run())


def test_cancelled_question_is_announced_too():
    import asyncio
    import assistant_events

    async def run():
        sub = assistant_events.subscribe("ask-sync-test")
        q = asyncio.Queue()
        task = asyncio.create_task(assistant._ask_user({"question": "Pie?"}, "", q))
        _k, ev = await q.get()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        got = [sub.get_nowait() for _ in range(sub.qsize())]
        assistant_events.unsubscribe("ask-sync-test", sub)
        assert {"type": "ask_user_resolved", "id": ev["ask_user"]["id"]} in got

    asyncio.run(run())


def test_farm_ask_user_returns_mcp_content_blocks(monkeypatch):
    import asyncio
    from mcp import types
    from farm_addons import aggregator

    async def fake_ask(args, user, q):
        await q.put(("event", {"ask_user": {"id": "x", "title": "", "questions": []}}))
        return "Q1: What kind of pie?\nA1: selected: Apple"

    monkeypatch.setattr(assistant, "_ask_user", fake_ask)
    out = asyncio.run(aggregator.call_farm_tool("farm_ask_user", {"question": "Pie?"}))
    assert isinstance(out, list) and all(isinstance(b, types.TextContent) for b in out)
    assert out[0].text.endswith("Apple")


def test_farm_browsing_needs_admin_even_with_a_saved_farm_target(monkeypatch, tmp_path):
    import asyncio
    from fastapi import HTTPException
    monkeypatch.setattr(assistant, "_owner", lambda r: "u")
    monkeypatch.setattr(assistant, "_store_key", lambda r: "")
    monkeypatch.setattr(assistant, "_repo_workspace", lambda *a: str(tmp_path))
    monkeypatch.setattr(assistant, "_terminal_target", lambda *a: "farm")
    monkeypatch.setattr(assistant, "_control_identity", lambda: False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(assistant.repo_files(object(), chat_id="c", path=""))
    assert e.value.status_code == 403
    monkeypatch.setattr(assistant, "_control_identity", lambda: True)
    out = asyncio.run(assistant.repo_files(object(), chat_id="c", path=""))
    assert out["type"] == "dir"


def test_turn_path_stays_in_the_turns_folder():
    p = assistant._turn_path("../../etc", "../passwd")
    assert "/config/assistant/turns/" in p.replace("\\", "/") and ".." not in p


def test_agent_profiles_respect_access_allowlist(monkeypatch):
    monkeypatch.setattr(assistant, "_agents_allow", lambda key: {"developer"})
    profiles = assistant._agent_profiles("p", "sk-probe", include_team=True)
    assert [p["id"] for p in profiles] == ["developer"]


def test_chat_input_accepts_agent_runtime_fields():
    c = assistant.ChatIn(model="m")
    c.agent_memory = {"mode": "isolated"}
    c.prompt_sections = {"tools": True}
    c.agent_capabilities = {"memory": False}
    assert c.agent_memory["mode"] == "isolated"
    assert c.agent_capabilities["memory"] is False


def test_all_false_capabilities_disable_tools():
    assert assistant._caps_disable_tools({"memory": False, "terminal": False})
    assert not assistant._caps_disable_tools({"memory": False, "terminal": True})
    assert not assistant._caps_disable_tools({})
    assert not assistant._caps_disable_tools(None)


def test_style_max_tokens_caps_roleplay():
    assert assistant._style_max_tokens("roleplay") == 512
    assert assistant._style_max_tokens("writing") == 1024
    assert assistant._style_max_tokens("general") == 0
