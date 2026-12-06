"""Phase 6 of SPEC-COMPANION-STANDALONE-MODE-001: Harness Settings → Local
(overview, diagnostics, data backups with staged restore)."""
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import standalone  # noqa: E402
import standalone_backup as B  # noqa: E402
from test_standalone import _auth, client, farm_mode, sa  # noqa: E402,F401


def _profile(root):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "settings.yaml").write_text("a: 1\n")
    (root / "harness").mkdir(exist_ok=True)
    (root / "harness" / "chats.json").write_text('{"chat": "hello"}')
    (root / "generated" / "qdrant" / "storage").mkdir(parents=True)
    (root / "generated" / "qdrant" / "storage" / "big.bin").write_bytes(b"x" * 10)
    (root / "standalone-runtime.json").write_text("{}")
    (root / "standalone.lock").write_text("")
    (root / "sidecar.log").write_text("log")


def test_backup_keeps_profile_data_and_skips_volatile_state(tmp_path):
    _profile(tmp_path)
    b = B.create(str(tmp_path))
    with zipfile.ZipFile(tmp_path / "backups" / b["name"]) as z:
        names = set(z.namelist())
    assert {"config/settings.yaml", "harness/chats.json", "BACKUP.json"} <= names
    assert not any(n.startswith(("generated/qdrant", "backups")) for n in names)
    assert not names & {"standalone-runtime.json", "standalone.lock", "sidecar.log"}
    if os.name != "nt":
        assert (tmp_path / "backups" / b["name"]).stat().st_mode & 0o077 == 0
    assert B.list_backups(str(tmp_path))[0]["name"] == b["name"]


def test_backup_names_cannot_escape_the_backup_dir(tmp_path):
    for bad in ("../settings.yaml", "/etc/passwd", "x.txt", ""):
        with pytest.raises((ValueError, FileNotFoundError)):
            B.path_of(bad, str(tmp_path))


def test_staged_restore_replaces_data_and_keeps_the_previous_copy(tmp_path):
    _profile(tmp_path)
    b = B.create(str(tmp_path))["name"]
    (tmp_path / "harness" / "chats.json").write_text('{"chat": "changed later"}')
    (tmp_path / "harness" / "new.json").write_text("{}")
    B.stage_restore(b, str(tmp_path))
    assert B.pending(str(tmp_path)) == b
    out = B.apply_pending_restore(str(tmp_path))
    assert out["ok"] and out["restored"] == b
    assert json.loads((tmp_path / "harness" / "chats.json").read_text()) == {"chat": "hello"}
    assert not (tmp_path / "harness" / "new.json").exists()
    assert not (tmp_path / "BACKUP.json").exists()
    assert B.pending(str(tmp_path)) == ""
    # the replaced data is itself a backup, so a bad restore is reversible
    prev = out["previous"]
    with zipfile.ZipFile(tmp_path / "backups" / prev) as z:
        assert json.loads(z.read("harness/chats.json")) == {"chat": "changed later"}
    assert (tmp_path / "standalone.lock").exists()


def test_restore_rejects_unsafe_archives(tmp_path):
    (tmp_path / "backups").mkdir()
    evil = tmp_path / "backups" / "backup-evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../outside.txt", "nope")
    with pytest.raises(ValueError, match="unsafe"):
        B.stage_restore("backup-evil.zip", str(tmp_path))
    assert not (tmp_path.parent / "outside.txt").exists()


def test_prepare_env_applies_a_staged_restore_once(sa, monkeypatch):
    (sa / "harness").mkdir(exist_ok=True)
    (sa / "harness" / "chats.json").write_text("v1")
    b = B.create(str(sa))["name"]
    (sa / "harness" / "chats.json").write_text("v2")
    B.stage_restore(b, str(sa))
    standalone._apply_pending_restore(str(sa))
    assert (sa / "harness" / "chats.json").read_text() == "v1"
    assert standalone.LAST_RESTORE["ok"] is True
    assert standalone._LOCK_HANDLE is None, "lock released for the real start"


def test_restore_waits_while_another_sidecar_holds_the_profile(sa):
    (sa / "harness").mkdir(exist_ok=True)
    (sa / "harness" / "chats.json").write_text("v1")
    b = B.create(str(sa))["name"]
    (sa / "harness" / "chats.json").write_text("v2")
    B.stage_restore(b, str(sa))
    import subprocess
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys,time;sys.path.insert(0,'src');import standalone;"
        f"assert standalone.acquire_lock({str(sa)!r});print('held',flush=True);"
        "time.sleep(30)")], stdout=subprocess.PIPE, text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        assert holder.stdout.readline().strip() == "held"
        standalone._apply_pending_restore(str(sa))
        assert (sa / "harness" / "chats.json").read_text() == "v2"
        assert B.pending(str(sa)) == b, "still staged for the next start"
    finally:
        holder.kill()
        holder.wait()


def test_local_api_is_absent_on_a_farm(farm_mode):
    from fastapi import HTTPException
    from routes import standalone_api
    with pytest.raises(HTTPException) as e:
        standalone_api._require_standalone()
    assert e.value.status_code == 404


def test_overview_and_diagnostics_in_standalone(client):
    o = client.get("/api/standalone/overview", headers=_auth())
    assert o.status_code == 200, o.text
    body = o.json()
    assert body["profile"]["profile_id"] and body["chat_models"] == 0
    assert body["sync"]["paired"] is False
    d = client.get("/api/standalone/diagnostics", headers=_auth()).json()
    by_id = {c["id"]: c for c in d["checks"]}
    assert by_id["providers"]["status"] == "fail"
    assert "Providers" in by_id["providers"]["fix"]
    assert by_id["data_dir"]["status"] == "ok"
    assert d["status"] == "fail"


def test_backup_api_round_trip(client, sa):
    r = client.post("/api/standalone/backups", headers=_auth())
    assert r.status_code == 200, r.text
    name = r.json()["name"]
    listed = client.get("/api/standalone/backups", headers=_auth()).json()
    assert [b["name"] for b in listed["backups"]] == [name]
    dl = client.get(f"/api/standalone/backups/{name}", headers=_auth())
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert client.post(f"/api/standalone/backups/{name}/restore",
                       headers=_auth()).json()["restart_required"] is True
    assert client.get("/api/standalone/backups", headers=_auth()).json()[
        "restore_pending"] == name
    assert client.delete("/api/standalone/restore", headers=_auth()).json()["ok"]
    assert client.delete(f"/api/standalone/backups/{name}", headers=_auth()).json()["ok"]
    assert client.get("/api/standalone/backups/nope.zip", headers=_auth()).status_code == 404


def test_local_api_requires_the_launch_token(client):
    assert client.get("/api/standalone/overview").status_code == 401


def test_local_section_renders_only_in_standalone(client):
    html = client.get("/", headers=_auth()).text
    assert 'data-asst-sec="local"' in html and 'data-asst-panel="local"' in html
    assert 'id="asst-local-qdrant-install"' in html
