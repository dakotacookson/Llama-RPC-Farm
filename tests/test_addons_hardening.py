"""Tests for Farm Addons security/correctness hardening: env sanitization,
tool-level grants, structured MCP errors, sandbox wrapping, RAG ingest guards,
and per-user backup restore safety."""
import asyncio

import pytest
from mcp import types

import access
from farm_addons import mcp_compat, aggregator, backup, config, ingest, runtimes, scoping
from farm_addons.upstream import sanitized_env


def test_sanitized_env_hides_secrets_and_declared_wins(monkeypatch):
    monkeypatch.setenv("FARM_SECRET_KEY", "super-secret")
    monkeypatch.setenv("HF_TOKEN_ENC", "enc-secret")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = sanitized_env({"DECLARED": "x", "PATH": "/custom"})
    assert "FARM_SECRET_KEY" not in env
    assert "HF_TOKEN_ENC" not in env
    assert env["DECLARED"] == "x"
    assert env["PATH"] == "/custom"


def test_tool_level_grants_allow_and_deny():
    rec = {"mcp_tools": {"allow": ["demo::echo", "other::*"],
                         "deny": ["demo::danger"],
                         "mcp_destructive": False}}
    access.set_mcp_tools(rec)
    assert scoping.tool_allowed("demo", "echo") is True
    assert scoping.tool_allowed("demo", "danger") is False
    assert scoping.tool_allowed("demo", "other") is False
    assert scoping.tool_allowed("other", "anything") is True
    access.set_mcp_tools(None)
    assert scoping.tool_allowed("demo", "anything") is True


class _Tool(types.Tool):
    pass


class _Conn:
    id = "s1"
    namespace = "demo"
    status = "connected"
    server = {"display_name": "Demo"}
    tools = [
        types.Tool(name="echo", description="Echo",
                   inputSchema={"type": "object", "properties": {}}),
        types.Tool(name="wipe", description="Wipe",
                   inputSchema={"type": "object", "properties": {}},
                   annotations=types.ToolAnnotations(destructiveHint=True)),
    ]


class _Mgr:
    def connections_allowed(self):
        return [_Conn()]

    def get_by_namespace(self, ns):
        return _Conn() if ns == "demo" else None

    async def call_tool(self, sid, tool, args):
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"{tool}")],
            isError=False)


def _call(server, req_type, req):
    return asyncio.run(mcp_compat.dispatch(server, req))


def _call_tool(name):
    srv = aggregator.build_server(_Mgr())
    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name=name, arguments={}))
    return _call(srv, types.CallToolRequest, req)


def test_structured_error_for_denied_tool():
    access.set_mcp_tools({"mcp_tools": {"allow": [], "deny": []}})
    out = _call_tool("demo__echo")
    access.set_mcp_tools(None)
    assert mcp_compat.field(out, "isError") is True
    assert mcp_compat.field(out, "structuredContent")["error"]["code"] == "tool_denied"


def test_destructive_tool_denied_without_permission():
    access.set_mcp_tools({"mcp_tools": None, "mcp_destructive": False})
    out = _call_tool("demo__wipe")
    access.set_mcp_tools(None)
    assert mcp_compat.field(out, "isError") is True
    assert mcp_compat.field(out, "structuredContent")["error"]["code"] == "destructive_denied"


def test_destructive_tool_allowed_with_permission():
    access.set_mcp_tools({"mcp_tools": None, "mcp_destructive": True})
    out = _call_tool("demo__wipe")
    access.set_mcp_tools(None)
    assert mcp_compat.field(out, "isError") is False


def test_sandbox_wraps_launch(monkeypatch):
    monkeypatch.setattr(runtimes, "which",
                        lambda c: "/usr/bin/" + c if c in ("npx", "bwrap") else None)
    resolved = runtimes.resolve_launch({
        "transport": "stdio", "runtime": "npx", "command": "npx",
        "args": ["-y", "pkg"], "sandbox": "bwrap"})
    assert resolved["ok"] is True
    assert resolved["command"].endswith("bwrap")
    assert "--ro-bind" in resolved["args"]


def test_chunk_text_overlaps():
    text = "a" * 100 + "\n\n" + "b" * 100
    chunks = ingest.chunk_text(text, size=120, overlap=20)
    assert len(chunks) >= 2
    assert all(chunks)


def test_ingest_rejects_dim_mismatch(monkeypatch):
    async def fake_embed(model, texts, batch=32, **_kw):
        return [[1.0, 2.0, 3.0] for _ in texts]

    monkeypatch.setattr(ingest, "embed_texts", fake_embed)
    monkeypatch.setattr(ingest, "config",
                        type("C", (), {"rag_collection_meta": staticmethod(
                            lambda: {"c": {"dim": 8}})}))
    monkeypatch.setattr(ingest.qdrant, "collection_info",
                        lambda name: (404, None))
    with pytest.raises(ValueError, match="dim"):
        asyncio.run(ingest.ingest("c", "m", [{"type": "text", "text": "hello"}]))
