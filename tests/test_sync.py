"""Phase 8 of SPEC-COMPANION-STANDALONE-MODE-001: record-level sync.

Both sides run in one process as two identities: ``farm`` serves rounds via
sync_core.serve and ``local`` drives sync_core.run_client against it."""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import sync_core  # noqa: E402


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.delenv("FARM_MODE", raising=False)
    monkeypatch.delenv("FARM_MEMORY_DIR", raising=False)
    # separate machines: each side has its own data + addon config dirs
    dirs = {}
    for side in ("local", "farm"):
        (tmp_path / side / "data").mkdir(parents=True)
        (tmp_path / side / "addons").mkdir()
        dirs[side] = (str(tmp_path / side / "data"), str(tmp_path / side / "addons"))

    def use(side):
        os.environ["LLAMA_FARM_DATA_DIR"], os.environ["FARM_ADDONS_CONFIG_DIR"] = dirs[side]
    monkeypatch.setenv("LLAMA_FARM_DATA_DIR", dirs["local"][0])
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", dirs["local"][1])
    import runtime_paths
    monkeypatch.setattr(runtime_paths, "data_dir",
                        lambda: os.environ["LLAMA_FARM_DATA_DIR"])
    from routes import assistant as A
    farm = sync_core.Ident("farmowner000001", "farm-user-key")
    local = sync_core.Ident("localowner00001", "local-profile-key")
    net = {"up": True, "rounds": []}

    def post(body):
        if not net["up"]:
            raise OSError("offline")
        body = json.loads(json.dumps(body))  # over the wire
        net["rounds"].append(body)
        use("farm")
        try:
            return json.loads(json.dumps(sync_core.serve(farm, body)))
        finally:
            use("local")
    A.on_farm = lambda fn, *a, **k: _on(use, fn, *a, **k)
    return A, farm, local, post, net


def _on(use, fn, *a, **k):
    use("farm")
    try:
        return fn(*a, **k)
    finally:
        use("local")


def _side(A, ident, fn, *a, **k):
    """Run fn on the machine that owns ident."""
    if ident.owner.startswith("farm"):
        return A.on_farm(fn, *a, **k)
    return fn(*a, **k)


def _chat(A, ident, cid, text):
    _side(A, ident, A._save_chat, ident.owner, cid,
          [{"role": "user", "content": text}], key=ident.key)
    time.sleep(0.01)


def _chats(A, ident):
    store = _side(A, ident, A._read_store, ident.owner, ident.key)
    return {c["id"]: c["messages"][-1]["content"]
            for c in store.get("conversations") or [] if c["messages"]}


def test_first_join_moves_local_data_up_and_farm_data_down(env):
    A, farm, local, post, _ = env
    _chat(A, farm, "farmchat", "from the farm")
    _chat(A, local, "localchat", "from the laptop")
    A._save_providers(local.owner, local.key, [{
        "id": "openai", "name": "OpenAI", "base_url": "https://api.example/v1",
        "api_key": "sk-local-secret", "models": ["gpt-x"]}])
    st = sync_core.run_client(local, post)
    assert st["pushed"] >= 2 and st["pulled"] >= 1
    assert _chats(A, farm) == {"farmchat": "from the farm",
                               "localchat": "from the laptop"}
    assert _chats(A, local) == _chats(A, farm)
    # auth items move up to the farm user
    provs = A.on_farm(A._load_providers, farm.owner, farm.key)
    assert provs[0]["api_key"] == "sk-local-secret"
    # and stay out of the index, which holds only hashes
    raw = open(sync_core._index_path(local.owner)).read()
    assert "sk-local-secret" not in raw


def test_second_sync_is_a_no_op(env):
    A, farm, local, post, net = env
    _chat(A, local, "c1", "hi")
    sync_core.run_client(local, post)
    net["rounds"].clear()
    st = sync_core.run_client(local, post)
    assert st["pushed"] == 0 and st["pulled"] == 0
    assert net["rounds"][0]["changes"] == []
    assert sync_core.outbox(local) == []


def test_offline_edits_are_kept_and_uploaded_on_reconnect(env):
    A, farm, local, post, net = env
    _chat(A, local, "c1", "v1")
    sync_core.run_client(local, post)
    net["up"] = False
    _chat(A, local, "c1", "edited offline")
    _chat(A, local, "c2", "new offline")
    with pytest.raises(OSError):
        sync_core.run_client(local, post)
    assert {c["k"] for c in sync_core.outbox(local)} == {"chats/c1", "chats/c2"}
    net["up"] = True
    sync_core.run_client(local, post)
    assert _chats(A, farm) == {"c1": "edited offline", "c2": "new offline"}


def test_newest_wins_and_the_loser_is_kept_as_a_conflict_copy(env):
    A, farm, local, post, _ = env
    _chat(A, local, "c1", "base")
    sync_core.run_client(local, post)
    _chat(A, local, "c1", "older laptop edit")
    _chat(A, farm, "c1", "newer farm edit")
    st = sync_core.run_client(local, post)
    assert _chats(A, local)["c1"] == "newer farm edit"
    assert _chats(A, farm)["c1"] == "newer farm edit"
    assert st["conflicts"] == 1
    lost = sync_core.conflicts(local)[0]
    assert lost["key"] == "chats/c1" and lost["side"] == "local"
    assert lost["data"]["messages"][-1]["content"] == "older laptop edit"


def test_newer_offline_edit_beats_an_older_farm_edit(env):
    A, farm, local, post, net = env
    _chat(A, local, "c1", "base")
    sync_core.run_client(local, post)
    _chat(A, farm, "c1", "farm edit at 9:00")
    net["up"] = False
    _chat(A, local, "c1", "laptop edit at 10:00, offline")
    net["up"] = True  # reconnect at 11:00
    sync_core.run_client(local, post)
    assert _chats(A, farm)["c1"] == "laptop edit at 10:00, offline"
    lost = A.on_farm(sync_core.conflicts, farm)[0]
    assert lost["side"] == "farm"
    assert lost["data"]["messages"][-1]["content"] == "farm edit at 9:00"


def test_deletes_propagate_both_ways(env):
    A, farm, local, post, _ = env
    _chat(A, local, "a", "x")
    _chat(A, local, "b", "y")
    sync_core.run_client(local, post)
    A._delete_chat(local.owner, "a", local.key)
    A.on_farm(A._delete_chat, farm.owner, "b", farm.key)
    sync_core.run_client(local, post)
    assert _chats(A, farm) == {} and _chats(A, local) == {}


def test_a_newer_edit_beats_an_older_delete(env):
    A, farm, local, post, _ = env
    _chat(A, local, "a", "x")
    sync_core.run_client(local, post)
    A.on_farm(A._delete_chat, farm.owner, "a", farm.key)
    time.sleep(0.01)
    _chat(A, local, "a", "edited after the farm deleted it")
    sync_core.run_client(local, post)
    assert _chats(A, farm)["a"] == "edited after the farm deleted it"


def test_clock_skew_is_normalized(env, monkeypatch):
    A, farm, local, post, net = env
    _chat(A, local, "c1", "base")
    sync_core.run_client(local, post)
    _chat(A, farm, "c1", "farm edit just now")
    # the laptop clock is an hour fast: its older edit looks newer locally
    _chat(A, local, "c1", "laptop edit before that")
    store = A._read_store(local.owner, local.key)
    store["conversations"][0]["updated"] = time.time() + 3600 - 5
    A._write_store(local.owner, store, local.key)
    real = time.time

    def skewed_post(body):
        body["now"] = real() + 3600
        return post(body)
    sync_core.run_client(local, skewed_post)
    assert _chats(A, farm)["c1"] == "farm edit just now"


def test_store_items_settings_and_device_local_fields(env):
    A, farm, local, post, _ = env
    A._save_settings(local.owner, {"assistant_name": "Laptop", "temperature": 0.3,
                                   "terminal_target": "companion"}, local.key)
    A.on_farm(A._save_settings, farm.owner, {"terminal_target": "farm"}, farm.key)
    time.sleep(0.01)
    sync_core.run_client(local, post)
    s = A.on_farm(A._load_settings, farm.owner, farm.key)
    assert s["assistant_name"] == "Laptop" and s["temperature"] == 0.3
    assert s["terminal_target"] == "farm", "device-local setting is not synced"


def test_model_picks_are_per_device(env):
    A, farm, local, post, _ = env
    A._save_settings(local.owner, {"chat_model": "local-omni/lfm3-omni-2b",
                                   "vision_model": "local-omni/lfm3-omni-2b",
                                   "system_prompt": "be brief"}, local.key)
    A.on_farm(A._save_settings, farm.owner, {"chat_model": "farm/qwen3-32b"}, farm.key)
    time.sleep(0.01)
    sync_core.run_client(local, post)
    s = A.on_farm(A._load_settings, farm.owner, farm.key)
    assert s["chat_model"] == "farm/qwen3-32b", "farm keeps its own model pick"
    assert not s.get("vision_model")
    assert s["system_prompt"] == "be brief", "ordinary settings still sync"
    A._save_settings(local.owner, {"bypass_permissions": True,
                                   "mcp_servers": ["laptop-fs"]}, local.key)
    time.sleep(0.01)
    sync_core.run_client(local, post)
    s = A.on_farm(A._load_settings, farm.owner, farm.key)
    assert not s.get("bypass_permissions"), "approval bypass never crosses machines"
    assert "laptop-fs" not in (s.get("mcp_servers") or []), "addon enable lists are per machine"
    assert A._load_settings(local.owner, local.key)["chat_model"] == "local-omni/lfm3-omni-2b"


def test_machine_local_providers_never_sync():
    dl = sync_core.device_local_provider
    assert dl({"id": "local-omni", "base_url": "http://127.0.0.1:5000/v1"})
    assert dl({"id": "x", "kind": "local-omni", "base_url": "https://a.b/v1"})
    assert dl({"id": "ollama", "base_url": "http://localhost:11434/v1"})
    assert dl({"id": "lm", "base_url": "http://127.0.0.1:1234"})
    assert not dl({"id": "openrouter", "base_url": "https://openrouter.ai/api/v1"})
    assert not dl({"id": "lan", "base_url": "http://10.0.0.104:8080/v1"})
    d = {"providers": [
        {"id": "local-omni", "base_url": "http://127.0.0.1:5000/v1", "models": ["m"]},
        {"id": "openrouter", "base_url": "https://openrouter.ai/api/v1", "models": ["m"]}]}
    assert list(sync_core._store_items(d)) == ["providers/openrouter"]


def test_synced_providers_must_be_http(env):
    A, farm, local, post, _ = env
    ident = sync_core.Ident(farm.owner, farm.key) if hasattr(sync_core, "Ident") else farm
    dom = sync_core.DOMAINS["store"]
    A.on_farm(dom.apply_many, ident, [
        ("providers/evil", {"id": "evil", "base_url": "file:///etc/passwd", "models": ["m"]}, 1.0),
        ("providers/ok", {"id": "ok", "base_url": "https://api.example.com/v1", "models": ["m"]}, 1.0)])
    ids = {p["id"] for p in A.on_farm(A._load_providers, farm.owner, farm.key)}
    assert "ok" in ids and "evil" not in ids


def test_memory_episodes_merge_with_owner_scope_rewritten(env):
    A, farm, local, post, _ = env
    from farm_addons import memory_brain as mb
    mb.remember(local.owner, scope="private:" + local.owner, kind="fact",
                text="I prefer dark roast coffee", origin="owner",
                session="interactive")
    A.on_farm(mb.remember, farm.owner, scope="private:" + farm.owner,
              kind="fact", text="My farm has two GPUs", origin="owner",
              session="interactive")
    sync_core.run_client(local, post)
    got = A.on_farm(mb.recall, farm.owner, scopes=["private:" + farm.owner],
                    query="coffee roast", k=3)
    assert any("dark roast" in r["text"] for r in got)
    got = mb.recall(local.owner, scopes=["private:" + local.owner],
                    query="GPUs farm", k=3)
    assert any("two GPUs" in r["text"] for r in got)


def test_boards_and_card_deletes_sync(env):
    A, farm, local, post, _ = env
    import assistant_board as B
    B.ensure_board(local.owner, "b1", "Laptop board")
    card = B.create_card(local.owner, "b1", "Write the report")
    sync_core.run_client(local, post)
    assert A.on_farm(B.get_card, farm.owner, card["id"])["title"] == "Write the report"
    B.delete_card(local.owner, card["id"])
    sync_core.run_client(local, post)
    assert A.on_farm(B.get_card, farm.owner, card["id"]) == {}


def test_automations_sync_with_a_farm_side_key(env):
    A, farm, local, post, _ = env
    import assistant_automation as Au
    import secrets_vault
    job = Au.save_job(local.owner, {"name": "Daily digest", "cron": "0 8 * * *",
                                    "target": "agent", "prompt": "summarize",
                                    "key_enc": secrets_vault.encrypt_value(local.key)})
    sync_core.run_client(local, post)
    got = A.on_farm(Au.get_job, farm.owner, job["id"])
    assert got and got["name"] == "Daily digest"
    assert secrets_vault.decrypt_value(got["key_enc"]) == farm.key
    assert got["next_run"] > time.time()


def _tls_server(tmp_path):
    """A one-thread HTTPS server with a fresh self-signed cert."""
    import datetime
    import hashlib
    import ssl
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "farm")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(k.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(k, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"acks":[],"pull":[],"cursor":0,"more":false}')

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    pin = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return srv, pin, seen


def test_tls_pin_is_checked_before_the_key_is_sent(tmp_path):
    import httpx
    import standalone_sync as S
    srv, pin, seen = _tls_server(tmp_path)
    url = f"https://127.0.0.1:{srv.server_address[1]}/api/assistant/sync"
    try:
        got = {}
        with S._client(url, "00" * 32, got) as c:
            with pytest.raises((httpx.ConnectError, ssl_error())):
                c.post(url, json={}, headers={"Authorization": "Bearer secret"})
        assert seen == [], "the key never reached a server with the wrong cert"
        got = {}
        with S._client(url, pin, got) as c:
            assert c.post(url, json={}, headers={"Authorization": "Bearer ok"}).status_code == 200
        assert seen == ["Bearer ok"] and got["pin"] == pin
        # no pin: a self-signed cert must fail normal verification
        with S._client(url, "", {}) as c:
            with pytest.raises((httpx.ConnectError, ssl_error())):
                c.post(url, json={}, headers={"Authorization": "Bearer nope"})
        assert seen == ["Bearer ok"]
    finally:
        srv.shutdown()


def ssl_error():
    import ssl
    return ssl.SSLError


def test_farm_sync_route_is_absent_on_a_sidecar(monkeypatch):
    from fastapi import HTTPException
    from routes import sync_api
    monkeypatch.setenv("FARM_MODE", "standalone")
    with pytest.raises(HTTPException) as e:
        sync_api._farm_only()
    assert e.value.status_code == 404


def test_pair_status_and_unpair_endpoints(monkeypatch, tmp_path):
    import httpx
    from test_standalone import _auth
    import test_standalone as T
    import standalone_sync as S
    sa_gen = T.sa.__wrapped__(monkeypatch, tmp_path)
    next(sa_gen)
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "addons"))
    calls = []

    def handler(req):
        calls.append(req.headers.get("authorization"))
        return httpx.Response(200, json={"acks": [], "pull": [], "cursor": 1,
                                         "more": False, "farm": "farm"})
    monkeypatch.setattr(S, "_client", lambda url, pin, seen, timeout=60.0:
                        httpx.Client(transport=httpx.MockTransport(handler)))
    from fastapi.testclient import TestClient
    import app as app_module
    c = TestClient(app_module.app, base_url="http://127.0.0.1")
    monkeypatch.setenv("FARM_STANDALONE_CONTROL", "ctl-secret")
    ctl = dict(_auth(), **{"X-Companion-Control": "ctl-secret"})
    assert c.get("/api/standalone/sync", headers=_auth()).json() == {"paired": False}
    # the Harness page (launch token only) can neither pair nor unpair:
    # sync is the companion's decision
    r = c.post("/api/standalone/sync/pair", headers=_auth(),
               json={"url": "https://farm.example:8000", "key": "farm-key-1"})
    assert r.status_code == 403 and "companion" in r.text
    assert c.post("/api/standalone/sync/pair", headers=dict(_auth(), **{"X-Companion-Control": "guess"}),
                  json={"url": "https://farm.example:8000", "key": "k"}).status_code == 403
    assert c.delete("/api/standalone/sync", headers=_auth()).status_code == 403
    r = c.post("/api/standalone/sync/pair", headers=ctl,
               json={"url": "https://farm.example:8000", "key": "farm-key-1"})
    assert r.status_code == 200, r.text
    assert r.json()["paired"] is True and calls == ["Bearer farm-key-1"]
    state = open(tmp_path / "data" / "sync.json").read()
    assert "farm-key-1" not in state, "farm key is stored encrypted"
    r = c.post("/api/standalone/sync/now", headers=_auth())
    assert r.status_code == 200, r.text
    assert r.json()["status"]["last"]
    assert c.post("/api/standalone/sync/pair", headers=ctl,
                  json={"url": "ftp://x", "key": "k"}).status_code == 400
    assert c.delete("/api/standalone/sync", headers=ctl).json() == {"paired": False}


def test_concurrent_chat_saves_never_lose_a_message(env):
    """Many saves at once (agents, automations, the UI) all land: every
    read-modify-write of the store holds the store lock."""
    import threading
    A, _farm, local, _post, _ = env
    with A._store_lock:
        d = A._read_store(local.owner, local.key)
        d["conversations"] = [{"id": "c1", "title": "t", "messages": [],
                               "created": 1, "updated": 1}]
        A._write_store(local.owner, d, local.key)
    N = 16
    def add(i):
        for j in range(5):
            assert A._append_chat_message(local.owner, local.key, "c1",
                                          {"role": "user", "content": f"m{i}-{j}"})
    ts = [threading.Thread(target=add, args=(i,)) for i in range(N)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    chat = A._find_chat(A._read_store(local.owner, local.key), "c1")
    got = {m["content"] for m in chat["messages"]}
    assert len(got) == N * 5, f"lost {N * 5 - len(got)} of {N * 5} concurrent saves"
