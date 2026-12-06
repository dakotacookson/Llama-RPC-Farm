"""Phase 4 of SPEC-COMPANION-STANDALONE-MODE-001: OpenAI-compatible providers
as the standalone inference source (routing, roles, keyless local presets,
readable errors)."""
import asyncio
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import provider_route  # noqa: E402
from farm_addons import ingest  # noqa: E402
from routes import assistant as A  # noqa: E402

PROV = {"id": "local", "model": "fake-embed", "base_url": "http://127.0.0.1:9/v1",
        "api_key": "sk-x", "kind": "openai", "internal": False, "context": 8192}


@pytest.fixture
def resolver(monkeypatch):
    seen = []

    def fake(owner, key, model):
        seen.append((owner, key, model))
        return dict(PROV, model=model.split(":", 2)[2]) \
            if model.startswith("prov:local:") else None
    monkeypatch.setattr(provider_route, "_RESOLVER", fake)
    provider_route.bind("owner1", "key1")
    return seen


@pytest.mark.parametrize("base,want", [
    ("http://h:1/v1", "http://h:1/v1/embeddings"),
    ("http://h:1/v1/", "http://h:1/v1/embeddings"),
    ("http://h:1", "http://h:1/v1/embeddings"),
    ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/embeddings"),
    ("https://g/v1beta/openai", "https://g/v1beta/openai/embeddings"),
    ("http://h:1/v1/chat/completions", "http://h:1/v1/embeddings"),
])
def test_url_for(base, want):
    assert provider_route.url_for({"base_url": base}, "/v1/embeddings") == want


def test_headers_only_send_a_key_when_set():
    assert "authorization" not in provider_route.headers_for({"api_key": ""})
    assert provider_route.headers_for({"api_key": "k"})["authorization"] == "Bearer k"


def test_target_routes_provider_models_and_leaves_others(resolver):
    assert provider_route.target("qwen3-8b", "/v1/embeddings") is None
    url, headers, name = provider_route.target("prov:local:fake-embed", "/v1/embeddings")
    assert url == "http://127.0.0.1:9/v1/embeddings"
    assert headers["authorization"] == "Bearer sk-x"
    assert name == "fake-embed"
    assert resolver[-1] == ("owner1", "key1", "prov:local:fake-embed")


def test_unknown_provider_model_never_goes_to_the_gateway(resolver):
    with pytest.raises(provider_route.ProviderUnavailable, match="Providers"):
        provider_route.target("prov:gone:m", "/v1/embeddings")


def test_standalone_background_work_uses_the_profile_identity(monkeypatch):
    import contextvars
    import standalone
    seen = []
    monkeypatch.setattr(provider_route, "_RESOLVER",
                        lambda o, k, m: seen.append((o, k)) or dict(PROV))
    monkeypatch.setattr(standalone, "enabled", lambda: True)
    monkeypatch.setattr(standalone, "profile_key", lambda: "local-abc")
    # a fresh context = no request bound the identity (scheduler, automation)
    contextvars.Context().run(provider_route.resolve, "prov:local:m")
    import hashlib
    assert seen == [(hashlib.sha256(b"assistant:local-abc").hexdigest()[:16],
                     "local-abc")]


def test_ingest_embeds_provider_models_at_the_provider(resolver):
    calls = []

    def handler(req: httpx.Request):
        calls.append((str(req.url), req.headers.get("authorization"),
                      req.read().decode()))
        return httpx.Response(200, json={"data": [
            {"index": 0, "embedding": [0.1, 0.2]}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await ingest._embed_batch(c, "prov:local:fake-embed", ["hi"])
    assert asyncio.run(go()) == [[0.1, 0.2]]
    url, auth, body = calls[0]
    assert url == "http://127.0.0.1:9/v1/embeddings"
    assert auth == "Bearer sk-x"
    assert '"model": "fake-embed"' in body or '"model":"fake-embed"' in body


def test_ingest_keeps_the_farm_upstream_for_farm_models(resolver):
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await ingest._embed_batch(c, "nomic-embed", ["hi"])
    asyncio.run(go())
    assert calls == [ingest._upstream() + "/v1/embeddings"]


def test_merge_provider_models_by_role():
    ctx = {"chat": [], "embedding": [], "vision": []}
    A._merge_provider_models(ctx, [{
        "id": "p", "models": ["chat-a", "emb-b", "vis-c"],
        "embedding_models": ["emb-b"], "vision_models": ["vis-c"]}])
    assert ctx["chat"] == ["prov:p:chat-a", "prov:p:vis-c"]
    assert ctx["embedding"] == ["prov:p:emb-b"]
    assert ctx["vision"] == ["prov:p:vis-c"]


def test_save_providers_keeps_only_roles_that_name_listed_models(monkeypatch):
    store = {}
    monkeypatch.setattr(A, "_load_providers", lambda o, k: [])
    monkeypatch.setattr(A, "_read_store", lambda o, k: {})
    monkeypatch.setattr(A, "_write_store", lambda o, d, k: store.update(d))
    A._save_providers("o", "k", [{
        "id": "lm", "base_url": "http://127.0.0.1:1234/v1", "models": ["a", "e"],
        "embedding_models": ["e", "not-listed"], "vision_models": []}])
    p = store["providers"][0]
    assert p["embedding_models"] == ["e"]
    assert "vision_models" not in p
    assert p["api_key"] == ""  # keyless local server is allowed


def test_catalog_offers_keyless_local_presets():
    ids = {p["id"]: p for p in A._PROVIDER_CATALOG}
    for pid, port in (("ollama-local", "11434"), ("lmstudio", "1234")):
        assert ids[pid]["auth"] == "none"
        assert ids[pid]["base_url"] == f"http://127.0.0.1:{port}/v1"


def test_no_model_server_message_by_mode(monkeypatch):
    import standalone
    monkeypatch.setattr(standalone, "enabled", lambda: True)
    assert "Providers" in A._no_model_server_msg()
    monkeypatch.setattr(standalone, "enabled", lambda: False)
    assert A._no_model_server_msg() == "swap not running — Launch All first"


def test_provider_error_text(monkeypatch):
    class Req:
        pass
    monkeypatch.setattr(A, "_owner", lambda r: "o")
    monkeypatch.setattr(A, "_store_key", lambda r: "k")
    monkeypatch.setattr(A, "_provider_for_model",
                        lambda o, k, m: dict(PROV) if m == "prov:local:x" else None)
    txt = A._provider_error_text("prov:local:x", httpx.ConnectError("boom"), Req())
    assert "could not be reached" in txt and "127.0.0.1:9" in txt
    assert "timed out" in A._provider_error_text(
        "prov:local:x", httpx.ReadTimeout("slow"), Req())
    assert "no longer configured" in A._provider_error_text(
        "prov:gone:x", httpx.ConnectError("boom"), Req())
    # farm models and non-network errors keep the existing message
    assert A._provider_error_text("qwen3", httpx.ConnectError("x"), Req()) == ""
    assert A._provider_error_text("prov:local:x", ValueError("x"), Req()) == ""


def test_gui_provider_form_has_role_fields_and_keyless_save():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "ui", "templates", "index.html"), encoding="utf-8").read()
    js = open(os.path.join(root, "ui", "static", "app.js"), encoding="utf-8").read()
    assert 'id="asst-provider-emb"' in html and 'id="asst-provider-vision"' in html
    assert "embedding_models: inModels(" in js
    assert 'presetAuth === "none"' in js
    assert "Connect a model provider" in js and 'data-open-providers' in js
