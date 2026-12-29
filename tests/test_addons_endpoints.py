"""Where clients reach /mcp: tailscale serve and public URLs are trusted
(no private CA), recommended first, and accepted by the MCP Host check."""
import pytest

from farm_addons import endpoints


@pytest.fixture
def addons_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FARM_ADDONS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    return tmp_path


@pytest.fixture(autouse=True)
def _no_host_tailscale(monkeypatch):
    # never read the test host's real tailscale state
    monkeypatch.setattr(endpoints, "_tailscale_urls", lambda: [])
    endpoints._cache["at"] = 0.0

PORTS = {8198, 8199}


def test_tailscale_serve_route_to_mcp_is_found():
    st = {"Web": {"farm.example.ts.net:443": {"Handlers": {
        "/": {"Proxy": "http://localhost:8090"},
        "/mcp": {"Proxy": "http://127.0.0.1:8198/mcp"}}}}}
    assert endpoints.parse_tailscale_serve(st, PORTS) == ["https://farm.example.ts.net/mcp"]


def test_tailscale_serve_root_to_farm_https_port_counts():
    st = {"Web": {"farm.example.ts.net:8443": {"Handlers": {
        "/": {"Proxy": "https+insecure://localhost:8199"}}}}}
    assert endpoints.parse_tailscale_serve(st, PORTS) == ["https://farm.example.ts.net:8443/mcp"]


def test_tailscale_serve_to_other_services_is_ignored():
    st = {"Web": {"farm.example.ts.net:443": {"Handlers": {
        "/": {"Proxy": "http://localhost:8090"},           # model gateway, no /mcp
        "/mcp": {"Proxy": "http://192.0.2.9:8198/mcp"}}}}}  # not this host
    assert endpoints.parse_tailscale_serve(st, PORTS) == []


def test_public_url_is_trusted_and_first(addons_dir, monkeypatch):
    from farm_addons import config
    cfg = config.load()
    cfg["endpoint"]["public_url"] = "farm.example.com"
    config.save(cfg)
    monkeypatch.setattr(endpoints, "tailscale_urls", lambda refresh=False: ["https://t.example.ts.net/mcp"])
    assert endpoints.trusted_urls() == ["https://farm.example.com/mcp", "https://t.example.ts.net/mcp"]


def test_host_patterns_cover_default_and_explicit_ports():
    assert endpoints.host_patterns(["https://farm.example.ts.net/mcp"]) == {
        "farm.example.ts.net", "farm.example.ts.net:*"}


def test_mcp_host_check_accepts_trusted_names(addons_dir, monkeypatch):
    from farm_addons import asgi
    monkeypatch.setattr(endpoints, "tailscale_urls", lambda refresh=False: ["https://t.example.ts.net/mcp"])
    s = asgi._security_settings()
    assert "t.example.ts.net" in s.allowed_hosts and "t.example.ts.net:*" in s.allowed_hosts
    assert "https://t.example.ts.net" in s.allowed_origins


def test_recommended_endpoint_prefers_trusted(addons_dir, monkeypatch):
    from starlette.requests import Request
    from routes import addons_status
    req = Request({"type": "http", "scheme": "https", "server": ("farm", 8199),
                   "path": "/api/addons/clients", "headers": [(b"host", b"farm:8199")]})
    monkeypatch.setattr(endpoints, "trusted_urls", lambda refresh=False: ["https://t.example.ts.net/mcp"])
    ch = addons_status.endpoint_choices(req)
    assert ch["recommended"] == "https://t.example.ts.net/mcp"
    monkeypatch.setattr(endpoints, "trusted_urls", lambda refresh=False: [])
    ch = addons_status.endpoint_choices(req)
    assert ch["recommended"] in (ch["lan"], ch["https"]) and ch["recommended"]
