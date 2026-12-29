"""Farm Addons Phase 1 (MCP) unit tests — fast, no network, no live config."""
import asyncio

import pytest
import yaml
from mcp import types

from farm_addons import mcp_compat, aggregator, config, registry, runtimes, scoping


@pytest.fixture
def addons_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FARM_ADDONS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    from farm_addons import endpoints
    monkeypatch.setattr(endpoints, "_tailscale_urls", lambda: [])  # hermetic
    endpoints._cache["at"] = 0.0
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
    resources = [types.Resource(uri="file:///demo/x.txt", name="x.txt",
                                description="demo file", mimeType="text/plain")]
    prompts = [types.Prompt(
        name="greet", description="greeting",
        arguments=[types.PromptArgument(name="who", required=True)])]
    session = _FakeSession()


class _FakeMgr:
    def connections_allowed(self):
        return [_FakeConn()]

    def get_by_namespace(self, ns):
        return _FakeConn() if ns == "demo" else None

    async def call_tool(self, sid, tool, args):
        return await _FakeConn.session.call_tool(tool, args)

    async def read_resource(self, sid, uri):
        return types.ReadResourceResult(contents=[
            types.TextResourceContents(uri=str(uri), text="hello-resource",
                                       mimeType="text/plain")])

    async def get_prompt(self, sid, name, args):
        return types.GetPromptResult(
            description="ok",
            messages=[types.PromptMessage(
                role="user",
                content=types.TextContent(type="text", text="hi"))])


def _call(server, req_type, req):
    return asyncio.run(mcp_compat.dispatch(server, req))


def test_aggregator_namespacing_and_routing(monkeypatch):
    monkeypatch.setattr(aggregator, "_is_harness_caller", lambda: True)
    srv = aggregator.build_server(_FakeMgr())
    res = _call(srv, types.ListToolsRequest,
                types.ListToolsRequest(method="tools/list"))
    names = [t.name for t in res.tools]
    assert "addons_list_servers" in names
    assert "demo__echo" in names
    assert "farm_board_delete" in names
    assert "farm_machine_workspace" in names

    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name="demo__echo", arguments={"x": 1}))
    out = _call(srv, types.CallToolRequest, req)
    assert out.content[0].text.startswith("echo:")


def test_aggregator_denies_unallowed_server(monkeypatch):
    monkeypatch.setattr(scoping, "allowed_server_ids", lambda: {"other"})
    srv = aggregator.build_server(_FakeMgr())
    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name="demo__echo", arguments={}))
    out = _call(srv, types.CallToolRequest, req)
    assert "access denied" in out.content[0].text


def test_security_settings_includes_loopback(addons_dir):
    from farm_addons import asgi
    s = asgi._security_settings()
    assert "localhost:*" in s.allowed_hosts
    assert "127.0.0.1:*" in s.allowed_hosts
    assert s.enable_dns_rebinding_protection is True


def test_security_settings_accepts_the_tls_certificate_names(addons_dir, tmp_path, monkeypatch):
    """A name the farm's certificate is issued for (e.g. a VPN DNS name)
    verifies over HTTPS, so /mcp must not reject it as a rebinding host."""
    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from farm_addons import asgi
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "farm")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("farm.example.ts.net"), x509.DNSName("*.wild.example"),
                x509.IPAddress(ipaddress.ip_address("192.0.2.7"))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = tmp_path / "farm.crt"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("FARM_TLS_CERT", str(pem))
    s = asgi._security_settings()
    assert "farm.example.ts.net:*" in s.allowed_hosts
    assert "farm.example.ts.net" in s.allowed_hosts      # default port, no ":443"
    assert "192.0.2.7:*" in s.allowed_hosts
    assert "https://farm.example.ts.net:*" in s.allowed_origins
    assert not any("*.wild" in h for h in s.allowed_hosts)


def test_security_settings_without_tls_cert(addons_dir, monkeypatch):
    from farm_addons import asgi
    monkeypatch.delenv("FARM_TLS_CERT", raising=False)
    assert asgi._cert_hosts() == set()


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


def test_skill_ownership_and_scoping(tmp_path, monkeypatch):
    from farm_addons import skills
    store = tmp_path / "skills"
    store.mkdir()
    owners = tmp_path / "skills_owners.yaml"
    monkeypatch.setattr(skills, "_dir", lambda: str(store))
    monkeypatch.setattr(skills, "owners_path", lambda: str(owners))

    skills.create_skill("Global One", "shared skill", "")
    skills.create_skill("Alice One", "alice skill", "")
    skills.set_owner("alice-one", "sk-alice", "Alice")
    skills.create_skill("Bob One", "bob skill", "")
    skills.set_owner("bob-one", "sk-bob", "Bob")

    assert skills.global_slugs() == {"global-one"}
    assert skills.owned_slugs(skills.owner_id("sk-alice")) == {"alice-one"}

    alice = skills.scope_for_record({"admin": False, "skills": None}, "sk-alice")
    # not bob's private skill; the built-in guide is always present
    assert alice == {"global-one", "alice-one", "farm-skills-api"}
    bob_none = skills.scope_for_record({"admin": False, "skills": []}, "sk-bob")
    assert bob_none == {"bob-one", "farm-skills-api"}
    alice_granted = skills.scope_for_record(
        {"admin": False, "skills": ["bob-one"]}, "sk-alice")
    assert alice_granted == {"alice-one", "bob-one", "farm-skills-api"}
    assert skills.scope_for_record({"admin": True, "skills": []}, "sk-x") is None

    skills.delete_skill("alice-one")
    assert skills.owner_of("alice-one") is None


def test_builtin_skill_is_readonly_and_rendered_per_user():
    from types import SimpleNamespace
    from farm_addons import builtin_skills
    assert builtin_skills.is_builtin("farm-skills-api")
    req = SimpleNamespace(url=SimpleNamespace(scheme="http", port=8199,
                                             hostname="127.0.0.1"))
    text = builtin_skills.render("farm-skills-api", req, "sk-user-123")
    assert "sk-user-123" in text
    assert "{{FARM_KEY}}" not in text and "{{FARM_URL}}" not in text
    assert ":8199" in text


def test_aggregator_resources_forwarded():
    srv = aggregator.build_server(_FakeMgr())
    res = _call(srv, types.ListResourcesRequest,
                types.ListResourcesRequest(method="resources/list"))
    names = [r.name for r in res.resources]
    assert any("x.txt" in n for n in names)
    uri = res.resources[0].uri
    read = _call(srv, types.ReadResourceRequest, types.ReadResourceRequest(
        method="resources/read",
        params=types.ReadResourceRequestParams(uri=uri)))
    assert read.contents[0].text == "hello-resource"


def test_aggregator_prompts_forwarded():
    srv = aggregator.build_server(_FakeMgr())
    res = _call(srv, types.ListPromptsRequest,
                types.ListPromptsRequest(method="prompts/list"))
    names = [p.name for p in res.prompts]
    assert "demo__greet" in names
    got = _call(srv, types.GetPromptRequest, types.GetPromptRequest(
        method="prompts/get",
        params=types.GetPromptRequestParams(name="demo__greet",
                                            arguments={"who": "x"})))
    assert got.description == "ok"
    assert got.messages[0].content.text == "hi"

def test_aggregator_hides_native_tools_for_external(monkeypatch):
    monkeypatch.setattr(aggregator, "_is_harness_caller", lambda: False)
    srv = aggregator.build_server(_FakeMgr())
    res = _call(srv, types.ListToolsRequest,
                types.ListToolsRequest(method="tools/list"))
    names = [t.name for t in res.tools]
    assert "addons_list_servers" not in names
    assert "farm_board_delete" not in names
    assert "farm_machine_workspace" not in names
    assert "demo__echo" in names

