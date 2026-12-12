"""Unit tests for Continue mode gating and memory scoping/redaction."""

import pytest


def _fake_request():
    class R:
        cookies = {}
        headers = {}
    return R()


def test_is_quota_error():
    from routes import assistant as A

    assert A._is_quota_error(429, "")
    assert A._is_quota_error(402, "")
    assert A._is_quota_error(400, "insufficient_quota")
    assert A._is_quota_error(400, "rate limit exceeded")
    assert A._is_quota_error(400, "You exceeded your current quota")
    assert not A._is_quota_error(500, "internal server error")
    assert not A._is_quota_error(404, "model not found")


def test_continue_targets_capped_and_disabled(monkeypatch):
    from routes import assistant as A

    order = [f"model-{i}" for i in range(10)]
    monkeypatch.setattr(
        A, "_load_settings",
        lambda owner, key: {"continue_mode": True, "continue_order": order})
    monkeypatch.setattr(A, "_gateway_url", lambda path: "http://gw")
    monkeypatch.setattr(
        A.secrets_vault, "get_ollama_api_key", lambda owner: "")
    targets = A._continue_targets("owner", "key", _fake_request(), "", None)
    assert len(targets) == 6
    assert [t["id"] for t in targets] == order[:6]

    tok = A._CM_DISABLE.set(True)
    try:
        assert A._continue_targets(
            "owner", "key", _fake_request(), "", None) == []
    finally:
        A._CM_DISABLE.reset(tok)


def test_continue_targets_skip_unresolvable_provider(monkeypatch):
    from routes import assistant as A

    monkeypatch.setattr(
        A, "_load_settings",
        lambda owner, key: {"continue_mode": True,
                            "continue_order": ["prov:p:nope",
                                               "ollama:x", "local-a"]})
    monkeypatch.setattr(A, "_gateway_url", lambda path: "http://gw")
    monkeypatch.setattr(A, "_provider_for_model", lambda *a, **k: None)
    monkeypatch.setattr(
        A.secrets_vault, "get_ollama_api_key", lambda owner: "")
    got = A._continue_targets("owner", "key", _fake_request(), "", None)
    assert [t["id"] for t in got] == ["local-a"]


def test_chat_in_no_continue_default():
    from routes.assistant import ChatIn

    assert ChatIn(model="x").no_continue is False
    assert ChatIn(model="x", no_continue=True).no_continue is True


def test_continue_read_timeout_default():
    from routes import assistant as A

    assert float(A._CM_READ_TIMEOUT.get() or 0.0) == 0.0


def test_qdrant_lane_ok(monkeypatch):
    from routes import assistant as A

    monkeypatch.setattr(A.access, "request_qdrant_allow", lambda r: ["c1"])
    monkeypatch.setattr(A, "_user_collection", lambda r: "mine")
    assert A._qdrant_lane_ok("c1", None)
    assert A._qdrant_lane_ok("mine", None)
    assert not A._qdrant_lane_ok("c2", None)
    assert not A._qdrant_lane_ok("", None)

    monkeypatch.setattr(A.access, "request_qdrant_allow", lambda r: None)
    assert A._qdrant_lane_ok("anything", None)

    monkeypatch.setattr(A.access, "request_qdrant_allow", lambda r: set())
    assert not A._qdrant_lane_ok("anything", None)


def test_secret_redaction():
    from farm_addons import memory_brain as B

    raw = ("key sk-abcdefgh12345678 and AKIAABCDEFGHIJKLMNOP "
           "password=hunter22 token: abcdef123456 "
           "-----BEGIN RSA PRIVATE KEY-----\nMIIsecret\n"
           "-----END RSA PRIVATE KEY-----")
    out = B.redact(raw)
    assert "sk-abcdefgh12345678" not in out
    assert "AKIAABCDEFGHIJKLMNOP" not in out
    assert "hunter22" not in out
    assert "abcdef123456" not in out
    assert "MIIsecret" not in out


def test_forget_chat_purges_by_chat_id_and_source(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path))
    from farm_addons import memory_brain as B

    B.remember("u", scope="org", kind="fact", text="provenance",
               source="dream", chat_id="abc")
    B.remember("u", scope="org", kind="fact", text="source-only",
               source="chat:abc")
    B.remember("u", scope="org", kind="fact", text="other",
               source="chat:other", chat_id="other")
    assert B.forget_chat("u", "abc") == 2
    assert {r["text"] for r in B.active_records("u")} == {"other"}


def test_obsidian_allow_fails_closed(monkeypatch):
    from farm_addons import memory_router as M
    import access

    monkeypatch.setattr(access, "request_auth_headers", lambda: {})
    monkeypatch.setattr(access, "is_admin", lambda x: False)
    monkeypatch.setattr(access, "request_token_from_scope", lambda s: "")
    assert M._obsidian_allow() == set()

    monkeypatch.setattr(access, "request_auth_headers",
                        lambda: {"authorization": "Bearer k"})
    monkeypatch.setattr(access, "request_token_from_scope", lambda s: "k")
    monkeypatch.setattr(access, "key_record",
                        lambda t: {"memory": {"obsidian": ["v"]}})
    assert M._obsidian_allow() == {"v"}

    monkeypatch.setattr(access, "key_record", lambda t: {"admin": True})
    assert M._obsidian_allow() is None

    def boom(*_a, **_k):
        raise RuntimeError("nope")

    monkeypatch.setattr(access, "request_auth_headers", boom)
    assert M._obsidian_allow() == set()


def test_automations_disable_continue_mode():
    import inspect
    import assistant_automation

    src = inspect.getsource(assistant_automation._run_agent)
    assert '"no_continue": True' in src


def test_harness_native_tools_require_trust(monkeypatch):
    from farm_addons import aggregator
    import access

    monkeypatch.setattr(access, "request_auth_headers",
                        lambda: {"x-farm-harness": "1"})
    monkeypatch.setattr(access, "request_peer", lambda: ("203.0.113.9", 5555))
    monkeypatch.setattr(access, "current_key_record",
                        lambda: {"name": "scoped-user"})
    assert aggregator._is_harness_caller() is False

    monkeypatch.setattr(access, "current_key_record",
                        lambda: {"admin": True})
    assert aggregator._is_harness_caller() is True

    monkeypatch.setattr(access, "current_key_record",
                        lambda: {"native_tools": True})
    assert aggregator._is_harness_caller() is True

    monkeypatch.setattr(access, "request_peer", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(access, "current_key_record", lambda: {})
    assert aggregator._is_harness_caller() is True

    monkeypatch.setattr(access, "request_auth_headers", lambda: {})
    assert aggregator._is_harness_caller() is False


def test_local_acp_same_turn_recreate_guard():
    import inspect
    from routes import assistant as A

    src = inspect.getsource(A._local_backend_stream)
    assert "_retry=False" in src
    assert "backend_local_recreate" in src


def test_parallel_tools_gate():
    from routes import assistant as A

    assert A._parallel_tools_ok("prov:p:m", {}) is True
    assert A._parallel_tools_ok("ollama:m", {}) is True
    assert A._parallel_tools_ok("local-model", {}) is False
    assert A._parallel_tools_ok("local-model", {"parallel_tools": "on"}) is True
    assert A._parallel_tools_ok("prov:p:m", {"parallel_tools": "off"}) is False
    assert A._parallel_tools_ok("local", {"parallel_tools": "auto"}) is False


def test_spill_and_read_tool_output(tmp_path, monkeypatch):
    from routes import assistant as A

    monkeypatch.setattr(A.runtime_paths, "data_dir", lambda: str(tmp_path))
    big = "x" * 20000
    shown, meta = A._spill_show("u", "c", "run_terminal", big)
    assert meta and meta["chars"] == 20000
    assert "read_tool_output" in shown
    assert len(shown) < len(big)
    out = A._read_spill("u", {"id": meta["id"], "offset": 0, "limit": 500})
    assert "chars: 20000" in out or "x" * 50 in out
    assert A._read_spill("u", {"id": "deadbeef"}) .startswith("[error]")


def test_read_tool_output_tool_registered():
    import types
    from routes import assistant as A

    c = types.SimpleNamespace(
        collection="", embedding_model="", skills=[], mcp_servers=[],
        pinned_docs=[], terminal_enabled=False, system_prompt="",
        decision_model="", model="m", chat_id="")
    tools, dispatch = A._assistant_tool_specs(
        {"skills": [], "mcp": [], "terminal_installed": False}, c)
    assert "read_tool_output" in dispatch
    assert dispatch["read_tool_output"]["kind"] == "spill"


def test_turn_journal_roundtrip(tmp_path, monkeypatch):
    from routes import assistant as A

    monkeypatch.setattr(A.runtime_paths, "data_dir", lambda: str(tmp_path))
    A._journal_turn("u", "chat-1", "model-x",
                    [{"role": "user", "content": "hi"},
                     {"role": "assistant", "content": "",
                      "tool_calls": [{"id": "c1"}]}],
                    "running")
    d = A._load_turn("u", "chat-1")
    assert d["status"] == "running"
    assert d["model"] == "model-x"
    assert d["convo"][0]["content"] == "hi"
    assert d["convo"][1]["tool_calls"][0]["id"] == "c1"
    assert A._load_turn("u", "missing") == {}


def test_prompt_cache_and_strict_tool_helpers():
    from routes import assistant as A

    assert A._prompt_cache_mode({}) == "auto"
    assert A._prompt_cache_mode({"prompt_cache": "off"}) == "off"
    assert A._openai_host("https://api.openai.com/v1") is True
    assert A._openai_host("https://openrouter.ai/api") is False
    tools = [
        {"type": "function", "function": {
            "name": "x", "parameters": {
                "type": "object", "properties": {"a": {"type": "string"}},
                "required": ["a"]}}},
        {"type": "function", "function": {
            "name": "y", "parameters": {
                "type": "object", "properties": {"a": {"type": "string"}},
                "required": []}}},
    ]
    out = A._strict_tools(tools)
    assert out[0]["function"]["strict"] is True
    assert out[0]["function"]["parameters"]["additionalProperties"] is False
    assert "strict" not in out[1]["function"]


def test_git_fingerprint_tracks_working_tree_and_commit(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("git"):
        import pytest
        pytest.skip("git not installed")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True,
                       capture_output=True, text=True)

    git("init", "-q")
    git("-c", "user.email=a@b.c", "-c", "user.name=t", "config", "user.email", "a@b.c")
    git("config", "user.name", "t")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-qm", "one")
    from farm_addons import memory_code as M

    fp1 = M.git_fingerprint(str(repo))
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    fp2 = M.git_fingerprint(str(repo))
    assert fp1 != fp2
    git("add", "a.py")
    git("commit", "-qm", "two")
    fp3 = M.git_fingerprint(str(repo))
    assert fp3 != fp2


def test_code_chunking_prefers_symbols_and_excludes_docs():
    from farm_addons.ingest import chunk_code
    from farm_addons import memory_code as M

    assert ".py" in M._CODE_EXTENSIONS
    assert ".md" not in M._CODE_EXTENSIONS
    src = ("def alpha(x):\n    return x + 1\n\n"
           "class Beta:\n    def gamma(self):\n        return 2\n\n"
           "async def delta():\n    return 3\n") * 20
    cs = chunk_code(src, 600, 60, label="pkg/mod.py")
    assert len(cs) >= 2
    assert all(c["headings"][0] == "pkg/mod.py" for c in cs)
    assert any(c["headings"][-1] in ("alpha", "Beta", "delta", "module")
               for c in cs)
    assert max(len(c["text"]) for c in cs) >= 250
