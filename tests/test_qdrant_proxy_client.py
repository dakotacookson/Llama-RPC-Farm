"""Server-side Qdrant calls re-enter the PUBLIC proxy endpoint."""
import json
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import access
from farm_addons import qdrant


class _Resp:
    def __init__(self, body):
        self.status = 200
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capture(monkeypatch, body):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data.decode())
        seen["auth"] = req.headers.get("Authorization")
        return _Resp(body)

    monkeypatch.setattr(qdrant.urllib.request, "urlopen", fake_urlopen)
    return seen


def test_point_calls_go_through_public_proxy(monkeypatch):
    monkeypatch.setenv("FARM_QDRANT_PROXY_URL", "http://farm.test:8199")
    monkeypatch.setattr(access, "request_auth_headers",
                        lambda: {"authorization": "Bearer test"})
    seen = _capture(monkeypatch, {"result": {"points": [{"id": 1}]}})
    st, out = qdrant.request(
        "POST", "/collections/c1/points/scroll", {"limit": 1})
    assert st == 200 and out["result"]["points"][0]["id"] == 1
    assert seen["url"] == "http://farm.test:8199/api/addons/qdrant/proxy"
    assert seen["body"]["method"] == "POST"
    assert seen["body"]["path"] == "/collections/c1/points/scroll"
    assert seen["body"]["track"] is True
    assert seen["auth"] == "Bearer test"


def test_visualizer_reads_stay_direct(monkeypatch):
    monkeypatch.setenv("FARM_QDRANT_PROXY_URL", "http://farm.test:8199")
    monkeypatch.setattr(access, "request_auth_headers",
                        lambda: {"authorization": "Bearer test"})
    monkeypatch.setattr(qdrant, "settings",
                        lambda: {"url": "http://qdrant.test:6333",
                                 "api_key": ""})
    seen = _capture(monkeypatch, {"result": {"points": []}})
    qdrant.request("POST", "/collections/c1/points/scroll", {},
                   track=False)
    assert seen["url"] == "http://qdrant.test:6333/collections/c1/points/scroll"


def test_client_config_is_proxy_only_and_tracks():
    from routes import addons_qdrant
    txt = addons_qdrant.QD_CLIENT_TEMPLATE
    assert "/api/addons/qdrant/proxy" in txt
    assert ":6333" in txt and "QDRANT_URL" in txt
    assert "track" in txt and "Memory Visualizer" in txt
