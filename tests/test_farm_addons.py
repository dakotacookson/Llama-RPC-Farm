"""Farm Addons Phase 1 (MCP) unit tests — fast, no network, no live config."""
import asyncio

import pytest
import yaml
from mcp import types

from farm_addons import aggregator, config, registry, runtimes, scoping


@pytest.fixture
def addons_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FARM_ADDONS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    return tmp_path


def test_package_options_mapping(monkeypatch):
    # deterministic: pretend uvx is available (CI may only have pipx)
    monkeypatch.setattr(runtimes, "which", lambda c: f"/usr/bin/{c}")
    opts = runtimes.package_options([
        {"registryType": "npm", "identifier": "@scope/pkg", "version": "1.2.3"},
        {"registryType": "pypi", "identifier": "somepkg", "version": "0.4.0"},
        {"registryType": "oci", "identifier": "ghcr.io/x/y", "version": "2"},
    ])
    by_rt = {o["runtime"]: o for o in opts}
    assert by_rt["npx"]["args"] == ["-y", "@scope/pkg@1.2.3"]
    assert by_rt["uvx"]["args"] == ["somepkg==0.4.0"]
    assert by_rt["docker"]["args"] == ["run", "-i", "--rm", "ghcr.io/x/y:2"]


def test_package_options_hints_args_and_unsupported(monkeypatch):
    monkeypatch.setattr(runtimes, "which", lambda c: f"/usr/bin/{c}")
    opts = runtimes.package_options([
        {"registryType": "pypi", "identifier": "p", "version": "1",
         "runtimeHint": "uvx"},
        {"registryType": "npm", "identifier": "q", "version": "1",
         "packageArguments": [
             {"type": "named", "name": "--port", "value": "8080"},
             {"type": "positional", "valueHint": "dir"}]},
        {"registryType": "cargo", "identifier": "crate"},
    ])
    by_rt = {o["runtime"]: o for o in opts}
    assert by_rt["uvx"]["command"] == "uvx"
    assert "--port=8080" in by_rt["npx"]["args"]
    assert by_rt["npx"]["needs_args"][0]["hint"] == "dir"
    assert by_rt["unsupported"]["supported"] is False


def test_recipes_match_known_backends():
    from farm_addons import recipes
    d1 = recipes.matching({"registry_name": "io.github.x/searxng-mcp-server",
                           "env_schema": [{"name": "SEARXNG_URL"}]})
    assert any(x["id"] == "searxng" for x in d1)
    d2 = recipes.matching({"namespace": "qdrant-tool",
                           "env_schema": [{"name": "QDRANT_URL"}]})
    assert any(x["id"] == "qdrant" for x in d2)


def test_config_server_crud_and_env_masking(addons_dir, monkeypatch):
    monkeypatch.setattr(config.secrets_vault, "encrypt_value",
                        lambda s: "S" + str(s)[::-1])
    monkeypatch.setattr(config.secrets_vault, "decrypt_value",
                        lambda s: str(s)[1:][::-1] if str(s).startswith("S") else str(s))
    server = {
        "id": "abc", "namespace": "demo", "display_name": "Demo",
        "transport": "stdio", "runtime": "npx", "command": "npx",
        "args": ["-y", "x"], "env_enc": {"TOKEN": config.encrypt_secret("sekret")},
        "enabled": True,
    }
    config.save_server(server)
    raw = open(config.config_path(), encoding="utf-8").read()
    assert "enc:" in raw and "sekret" not in raw
    pub = config.public_server(config.get_server("abc"))
    assert pub["env_keys"] == ["TOKEN"]
    assert "env_enc" not in pub
    assert config.server_env(config.get_server("abc"))["TOKEN"] == "sekret"
    assert config.delete_server("abc") is True
    assert config.get_server("abc") is None


def test_access_keys_parse_mcp_servers(monkeypatch, tmp_path):
    import access
    p = tmp_path / "settings.yaml"
    p.write_text(yaml.safe_dump({"access_keys": {
        "sk-a": {"name": "a", "models": [], "mcp_servers": ["s1", "s2"]},
        "sk-b": {"name": "b"},
    }}), encoding="utf-8")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(p))
    monkeypatch.setattr(access, "_settings_path", lambda: str(p))
    keys = access.access_keys()
    assert keys["sk-a"]["mcp_servers"] == {"s1", "s2"}
    assert keys["sk-b"]["mcp_servers"] is None


def test_scoping_contextvar():
    import access
    access.set_mcp_allow({"s1"})
    assert scoping.allowed_server_ids() == {"s1"}
    access.set_mcp_allow(None)
    assert scoping.allowed_server_ids() is None


class _FakeSession:
    async def call_tool(self, name, args):
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"{name}:{args}")],
            isError=False)


class _FakeConn:
    id = "s1"
    namespace = "demo"
    status = "connected"
    server = {"display_name": "Demo"}
    tools = [types.Tool(name="echo", description="Echo",
                        inputSchema={"type": "object", "properties": {}})]
    session = _FakeSession()


class _FakeMgr:
    def connections_allowed(self):
        return [_FakeConn()]

    def get_by_namespace(self, ns):
        return _FakeConn() if ns == "demo" else None

    async def call_tool(self, sid, tool, args):
        return await _FakeConn.session.call_tool(tool, args)


def _call(server, req_type, req):
    return asyncio.run(server.request_handlers[req_type](req))


def test_aggregator_namespacing_and_routing():
    srv = aggregator.build_server(_FakeMgr())
    res = _call(srv, types.ListToolsRequest,
                types.ListToolsRequest(method="tools/list"))
    names = [t.name for t in res.root.tools]
    assert "addons_list_servers" in names
    assert "demo__echo" in names

    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name="demo__echo", arguments={"x": 1}))
    out = _call(srv, types.CallToolRequest, req)
    assert out.root.content[0].text.startswith("echo:")


def test_aggregator_denies_unallowed_server(monkeypatch):
    monkeypatch.setattr(scoping, "allowed_server_ids", lambda: {"other"})
    srv = aggregator.build_server(_FakeMgr())
    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name="demo__echo", arguments={}))
    out = _call(srv, types.CallToolRequest, req)
    assert "access denied" in out.root.content[0].text


def test_security_settings_includes_loopback(addons_dir):
    from farm_addons import asgi
    s = asgi._security_settings()
    assert "localhost:*" in s.allowed_hosts
    assert "127.0.0.1:*" in s.allowed_hosts
    assert s.enable_dns_rebinding_protection is True


def test_registry_normalize_shape():
    item = {"server": {"name": "io.github.x/y", "description": "D",
                       "packages": [{"registryType": "npm", "identifier": "y"}]},
            "_meta": {"io.modelcontextprotocol.registry/official": {
                "isLatest": True, "status": "active", "version": "1.0.0"}}}
    n = registry.normalize(item)
    assert n["name"] == "io.github.x/y"
    assert n["version"] == "1.0.0"
    assert n["packages"][0]["identifier"] == "y"


def test_registry_browse_all_paginates(monkeypatch):
    calls = []

    async def fake_search(q, limit=50, cursor=None, client=None):
        calls.append(cursor)
        if cursor is None:
            return {"results": [{"name": "a"}], "next_cursor": "c1"}
        if cursor == "c1":
            return {"results": [{"name": "b"}], "next_cursor": "c2"}
        return {"results": [{"name": "c"}], "next_cursor": ""}

    monkeypatch.setattr(registry, "search", fake_search)
    out = asyncio.run(registry.browse_all("", max_items=10))
    assert [x["name"] for x in out["results"]] == ["a", "b", "c"]
    assert calls == [None, "c1", "c2"]


def test_viz_project_always_returns_three_axes():
    from farm_addons import viz
    one, _ = viz.project([[1.0, 2.0, 3.0]])
    assert len(one) == 1 and len(one[0]) == 3
    two, _ = viz.project([[1.0, 2.0, 3.0], [2.0, 3.0, 4.0]])
    assert len(two) == 2 and all(len(p) == 3 for p in two)
