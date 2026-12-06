import json

import help_docs


def test_docs_list_includes_core_pages():
    data = json.loads(help_docs.list_docs())
    slugs = {row["slug"] for row in data["docs"]}
    assert "assistant" in slugs
    assert "harness-backends" in slugs
    assert "cloud-providers" in slugs


def test_docs_search_returns_snippets():
    data = json.loads(help_docs.search_docs("usage summary", 3))
    assert data["count"] > 0
    assert any(r["slug"] in ("api", "assistant", "cloud-providers")
               for r in data["results"])
    assert all("snippet" in r and "line" in r for r in data["results"])


def test_docs_read_section():
    text = help_docs.read_doc("cloud-providers", "Usage and remaining")
    assert "usage/summary" in text
    assert "OpenRouter" in text
    assert "Admin" in text and "API key" in text


def test_docs_read_rejects_traversal():
    assert help_docs.read_doc("../../etc/passwd").startswith("[error]")
    assert help_docs.read_doc("../README").startswith("[error]")


def test_docs_unknown_slug():
    assert help_docs.read_doc("not-a-real-doc").startswith("[error]")


def test_native_tool_specs_expose_docs_tools():
    from types import SimpleNamespace
    import routes.assistant as A

    ctx = {"terminal_installed": False, "desktop_agent_connected": False}
    c = SimpleNamespace(terminal_enabled=False, decision_model="",
                        embedding_model="", collection="", skills=None,
                        prompts=None, mcp_servers=None, plugin_tools=None)
    tools, dispatch = A._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert {"docs_list", "docs_search", "docs_read"} <= names
    assert dispatch["docs_search"]["kind"] == "docs"
