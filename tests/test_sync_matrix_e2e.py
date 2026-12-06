"""Phase 11: the offline/reconnect/conflict matrix S1-S7 of
SPEC-COMPANION-STANDALONE-MODE-001 §9.1, end to end: a real local Harness
sidecar process syncing with a real HTTPS sync endpoint (tests/e2e/
sync_farm.py), the farm going up and down to simulate a laptop going
offline. Slow (~1 min); opt in with FARM_E2E=1.

In-process coverage of the same rules: tests/test_sync.py,
tests/test_sync_idempotency.py.
"""
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import pytest

pytestmark = pytest.mark.skipif(os.environ.get("FARM_E2E") != "1",
                                reason="end-to-end; set FARM_E2E=1")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FARM_KEY = "e2e-farm-user-key"


def _port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class World:
    def __init__(self, tmp):
        self.tmp, self.port = tmp, _port()
        self.farm_url = f"https://127.0.0.1:{self.port}"
        self.farm_proc = self.side_proc = None
        self.token = "e2e-launch-1"

    # farm ------------------------------------------------------------
    def farm_up(self):
        self.farm_proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "tests", "e2e", "sync_farm.py"),
             str(self.tmp / "farm"), str(self.port)],
            stdout=subprocess.DEVNULL, stderr=open(self.tmp / "farm.log", "ab"))
        for _ in range(100):
            try:
                self.farm("GET", "/debug/chats")
                return
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError("farm did not start: " + (self.tmp / "farm.log").read_text()[-2000:])

    def farm_down(self):
        self.farm_proc.terminate()
        self.farm_proc.wait(10)

    def farm(self, method, path, body=None):
        r = httpx.request(method, self.farm_url + path, json=body, verify=False,
                          headers={"Authorization": "Bearer " + FARM_KEY}, timeout=20)
        r.raise_for_status()
        return r.json()

    @property
    def pin(self):
        return (self.tmp / "farm" / "pin.txt").read_text().strip()

    # sidecar ---------------------------------------------------------
    def side_up(self, token):
        self.token = token
        data = self.tmp / "local"
        rt = data / "standalone-runtime.json"
        if rt.exists():
            rt.unlink()
        env = dict(os.environ, FARM_MODE="standalone", LLAMA_FARM_DATA_DIR=str(data),
                   FARM_VAULT_KEY_DIR=str(self.tmp / "local-vk"),
                   FARM_STANDALONE_TOKEN=token, FARM_VAULT_KEYCHAIN="off")
        self.side_proc = subprocess.Popen(
            [sys.executable, "src/app.py"], cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=open(self.tmp / "side.log", "ab"))
        for _ in range(300):
            if rt.exists():
                self.url = json.loads(rt.read_text())["url"]
                return
            time.sleep(0.2)
        raise RuntimeError("sidecar did not start: " + (self.tmp / "side.log").read_text()[-2000:])

    def side_down(self):
        self.side_proc.terminate()
        self.side_proc.wait(20)

    def local(self, method, path, body=None, ok=True):
        r = httpx.request(method, self.url + path, json=body, timeout=60,
                          headers={"Authorization": "Bearer " + self.token})
        if ok:
            r.raise_for_status()
        return r

    def chat(self, cid, text):
        self.local("POST", f"/api/assistant/chats/{cid}",
                   {"messages": [{"role": "user", "content": text}]})
        time.sleep(0.05)

    def local_text(self, cid):
        r = self.local("GET", f"/api/assistant/chats/{cid}", ok=False)
        return r.json()["messages"][-1]["content"] if r.status_code == 200 else None

    def sync(self):
        return self.local("POST", "/api/standalone/sync/now").json()["stats"]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.side_up("e2e-launch-1")
    yield w
    for p in (w.side_proc, w.farm_proc):
        if p and p.poll() is None:
            p.kill()


def test_matrix_s1_to_s7(world):
    w = world
    # S1 never-joined device works fully local-only
    w.chat("c-local", "laptop v1")
    assert w.local_text("c-local") == "laptop v1"
    assert w.local("GET", "/api/standalone/sync").json() == {"paired": False}

    w.farm_up()
    w.farm("POST", "/debug/chats/c-farm",
           {"messages": [{"role": "user", "content": "farm v1"}]})
    # a wrong pin never sends the key
    r = w.local("POST", "/api/standalone/sync/pair",
                {"url": w.farm_url, "key": FARM_KEY, "pin": "00" * 32}, ok=False)
    assert r.status_code == 495

    # S2 first login uploads local records (adopt) and pulls the farm's
    st = w.local("POST", "/api/standalone/sync/pair",
                 {"url": w.farm_url, "key": FARM_KEY, "pin": w.pin}).json()
    assert st["paired"]
    w.sync()
    assert w.farm("GET", "/debug/chats") == {"c-local": "laptop v1", "c-farm": "farm v1"}
    assert w.local_text("c-farm") == "farm v1"

    # S3 offline edits sync up on the next connection
    w.farm_down()
    w.chat("c-off", "written offline")
    r = w.local("POST", "/api/standalone/sync/now", ok=False)
    assert r.status_code == 502
    assert w.local("GET", "/api/standalone/sync").json()["pending"] == 1
    w.farm_up()
    assert w.sync()["pushed"] == 1
    assert w.farm("GET", "/debug/chats")["c-off"] == "written offline"

    # S4 same record edited on both sides: newest wins both ways, loser kept
    w.farm("POST", "/debug/chats/c-farm", {"messages": [{"role": "user", "content": "farm t1"}]})
    w.farm_down()
    time.sleep(0.2)
    w.chat("c-farm", "laptop t2 offline")
    w.farm_up()
    w.sync()
    assert w.farm("GET", "/debug/chats")["c-farm"] == "laptop t2 offline"
    w.farm_down()
    w.chat("c-local", "laptop t3 offline")
    w.farm_up()
    time.sleep(0.2)
    w.farm("POST", "/debug/chats/c-local", {"messages": [{"role": "user", "content": "farm t4"}]})
    st = w.sync()
    assert st["conflicts"] == 1 and w.local_text("c-local") == "farm t4"
    lost = w.local("GET", "/api/standalone/sync/conflicts").json()["conflicts"]
    assert lost[0]["data"]["messages"][-1]["content"] == "laptop t3 offline"

    # S5 offline delete beats an older farm edit; loses to a newer one
    w.farm("POST", "/debug/chats/c-off", {"messages": [{"role": "user", "content": "farm edit"}]})
    w.farm_down()
    time.sleep(0.2)
    w.local("POST", "/api/assistant/chats/bulk-delete", {"ids": ["c-off"]})
    w.farm_up()
    w.sync()
    assert "c-off" not in w.farm("GET", "/debug/chats")
    w.chat("c-del", "doomed")
    w.sync()
    w.farm_down()
    w.local("POST", "/api/assistant/chats/bulk-delete", {"ids": ["c-del"]})
    w.farm_up()
    time.sleep(0.2)
    w.farm("POST", "/debug/chats/c-del", {"messages": [{"role": "user", "content": "rescued later"}]})
    w.sync()
    assert w.farm("GET", "/debug/chats")["c-del"] == "rescued later"
    assert w.local_text("c-del") == "rescued later"

    # S6 repeated offline/online cycles never duplicate anything
    before = w.farm("GET", "/debug/chats")
    for _ in range(3):
        w.farm_down()
        w.farm_up()
        assert w.sync() == {"pushed": 0, "pulled": 0, "conflicts": 0, "rounds": 1}
    assert w.farm("GET", "/debug/chats") == before

    # S7 a restart (e.g. the TUI starting the sidecar with a new launch
    # token) resumes the same sync link; the background worker catches up
    w.side_down()
    w.farm("POST", "/debug/chats/c-new", {"messages": [{"role": "user", "content": "made while closed"}]})
    w.side_up("e2e-launch-2")
    assert w.local("GET", "/api/standalone/sync").json()["paired"]
    for _ in range(60):
        if w.local_text("c-new") == "made while closed":
            break
        time.sleep(0.5)
    assert w.local_text("c-new") == "made while closed"
