"""#5: an unpaired peer agent only accepts /pair with the one-time code it
shows locally (log + a file the user can open). Before this, the first
/pair on the LAN claimed the peer."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "peer_agent"))

from llama_peer_agent.config import AgentConfig  # noqa: E402
from llama_peer_agent import config as agent_config  # noqa: E402
from llama_peer_agent import server as agent_server  # noqa: E402

TOKEN = "fresh-token-0000000000000000000000"


@pytest.fixture
def unpaired(tmp_path, monkeypatch):
    code_file = tmp_path / "code.txt"
    monkeypatch.setenv("PEER_AGENT_PAIRING_CODE_FILE", str(code_file))
    monkeypatch.delenv("PEER_AGENT_PAIR_FROM", raising=False)
    saved = []
    monkeypatch.setattr(agent_config, "save_token", saved.append)
    config = AgentConfig(token="", host="127.0.0.1", port=0, discovery=False)
    config.token_hash = ""
    srv = agent_server.create_server(config)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield port, code_file, saved
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)
        agent_server._close_pairing()


def _pair(port, body):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/pair", data=json.dumps(body).encode(),
        method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _code(code_file):
    for line in code_file.read_text().splitlines():
        s = line.strip()
        if len(s) == 9 and s[4] == "-":
            return s
    raise AssertionError("no code in file")


def test_code_written_to_a_private_file(unpaired):
    _port, code_file, _ = unpaired
    assert code_file.exists()
    assert oct(os.stat(code_file).st_mode & 0o777) == "0o600"
    assert _code(code_file) == agent_server._PAIRING_CODE


def test_pair_without_code_refused_and_not_counted(unpaired):
    port, code_file, saved = unpaired
    for _ in range(10):   # background retries never close the window
        st, body = _pair(port, {"token": TOKEN})
        assert st == 403 and "pairing code required" in body["error"]
    assert saved == []
    st, body = _pair(port, {"token": TOKEN, "code": _code(code_file)})
    assert st == 200 and body["paired"] is True


def test_correct_code_pairs_once_and_removes_file(unpaired):
    port, code_file, saved = unpaired
    code = _code(code_file).lower().replace("-", "")   # forgiving input
    st, body = _pair(port, {"token": TOKEN, "code": code})
    assert st == 200 and len(saved) == 1
    assert not code_file.exists()
    st, body = _pair(port, {"token": TOKEN, "code": code})
    assert st in (400, 401)


def test_wrong_codes_close_the_window(unpaired):
    port, code_file, saved = unpaired
    real = _code(code_file)
    for i in range(agent_server._PAIRING_MAX_FAILS):
        st, body = _pair(port, {"token": TOKEN, "code": "ZZZZ-ZZZ" + str(i)})
        assert st == 403
    assert "too many" in body["error"]
    assert not code_file.exists()
    st, _ = _pair(port, {"token": TOKEN, "code": real})
    assert st in (400, 401)       # window closed: even the right code fails
    assert saved == []


def test_pair_from_restricted_to_listed_ips(unpaired, monkeypatch):
    port, code_file, saved = unpaired
    monkeypatch.setenv("PEER_AGENT_PAIR_FROM", "10.9.9.9")
    st, body = _pair(port, {"token": TOKEN, "code": _code(code_file)})
    assert st == 403 and "address" in body["error"]
    monkeypatch.setenv("PEER_AGENT_PAIR_FROM", "10.9.9.9, 127.0.0.1")
    st, _ = _pair(port, {"token": TOKEN, "code": _code(code_file)})
    assert st == 200


def test_health_reports_pairing_but_never_the_code(unpaired):
    port, code_file, _ = unpaired
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",
                                timeout=5) as r:
        text = r.read().decode()
    assert json.loads(text)["pairing"] is True
    assert _code(code_file) not in text
