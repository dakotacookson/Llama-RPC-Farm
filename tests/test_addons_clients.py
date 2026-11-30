"""MCP client config covers the popular tools and substitutes URL/key."""
from routes import addons_status


def test_clients_cover_popular_tools():
    clients = addons_status._client_snippets("http://farm:8199/mcp")
    names = " ".join(c["name"] for c in clients).lower()
    for tool in ("opencode", "cursor", "claude code", "codex", "hermes",
                 "openclaw", "gemini", "cline", "roo code", "windsurf"):
        assert tool in names, tool
    assert all("http://farm:8199/mcp" in c["snippet"] for c in clients)
    assert all("<farm-key>" in c["snippet"] for c in clients)
    assert all("<URL>" not in c["snippet"] for c in clients)
