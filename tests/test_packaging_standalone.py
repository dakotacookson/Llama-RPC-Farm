"""Phase 10 of SPEC-COMPANION-STANDALONE-MODE-001: license inventory,
bundled catalog snapshots, diagnostics bundle, sidecar entry."""
import io
import json
import os
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "packaging"))

import license_inventory as L  # noqa: E402
from test_standalone import _auth, client, farm_mode, sa  # noqa: E402,F401


@pytest.mark.parametrize("lic,cls", [
    ("MIT", "permissive"), ("Apache-2.0", "permissive"),
    ("BSD License", "permissive"), ("ZPL-2.1", "permissive"),
    ("GNU General Public License v2 (GPLv2)", "strong-copyleft"),
    ("AGPL-3.0-only", "strong-copyleft"),
    ("GNU Lesser General Public License v3 (LGPLv3)", "weak-copyleft"),
    ("MPL-2.0", "weak-copyleft"), ("MIT OR GPL-3.0", "permissive"),
    ("", "unknown"), ("LicenseRef-Proprietary", "unknown"),
])
def test_license_classification(lic, cls):
    assert L.classify(lic) == cls


def test_inventory_covers_what_ships_not_the_whole_venv(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("litellm>=1\n# comment\n")
    names = {L._norm(r["name"]) for r in L.inventory(str(req))}
    assert "litellm" in names
    assert "litellm-enterprise" not in names, "only via litellm[proxy]"
    assert "pyinstaller" not in names, "build tool, not shipped"
    assert any(r["kind"] == "bundled" and "MiniLM" in r["name"]
               for r in L.inventory(str(req)))


def test_the_real_requirements_pass_the_license_gate(tmp_path):
    rc = L.main(["--requirements", os.path.join(ROOT, "requirements.txt"),
                 "--out", str(tmp_path)])
    assert rc == 0
    rows = json.loads((tmp_path / "licenses.json").read_text())
    assert rows and all(not k.startswith("_") for r in rows for k in r)
    notices = (tmp_path / "THIRD_PARTY_NOTICES.txt").read_text()
    assert "== fastapi" in notices.lower() or "== FastAPI" in notices


def test_catalog_snapshot_is_the_offline_fallback(monkeypatch, tmp_path):
    import build_catalogs
    import catalog_cache
    import runtime_paths
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "cfg"))
    catalog_cache.save("plugins", {"ts": 1, "items": [{"name": "p"}]})
    assets = tmp_path / "assets"
    m = build_catalogs.build(str(assets / "catalogs"))
    assert set(m) == {"plugins"} and len(m["plugins"]["sha256"]) == 64
    # a fresh install: no cache, only the bundled snapshot
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "fresh"))
    monkeypatch.setattr(runtime_paths, "asset_dir", lambda: str(assets))
    assert catalog_cache.load("plugins", allow_stale=True)[0]["items"] == [{"name": "p"}]
    assert catalog_cache.status_of("plugins")["bundled"] is True


def test_diagnostics_bundle_is_redacted(client, sa):
    (sa / "sidecar.log").write_text(
        "start\nAuthorization: Bearer launch-token-one\n"
        "provider api_key=sk-abcdefghijklmnopqrstuv\nok\n")
    r = client.get("/api/standalone/diagnostics/bundle", headers=_auth())
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert set(z.namelist()) == {"info.json", "diagnostics.json", "overview.json",
                                 "sidecar.log"}
    blob = b"".join(z.read(n) for n in z.namelist()).decode()
    assert "launch-token-one" not in blob and "sk-abcdefghijklmnop" not in blob
    import standalone
    assert standalone.profile_key() not in blob
    assert "start" in z.read("sidecar.log").decode()
    checks = {c["id"]: c for c in json.loads(z.read("diagnostics.json"))["checks"]}
    assert "vault" in checks


def test_the_bundled_sidecar_is_always_standalone():
    out = subprocess.run(
        [sys.executable, "-c",
         "import os,sys;sys.path[:0]=['packaging','src'];"
         "import builtins;real=builtins.__import__\n"
         "def fake(n,*a,**k):\n"
         "    if n=='app_entry':\n"
         "        import types;m=types.ModuleType('app_entry');m.main=lambda:None;return m\n"
         "    return real(n,*a,**k)\n"
         "builtins.__import__=fake;os.environ['FARM_MODE']='farm';"
         "import sidecar_entry;print(os.environ['FARM_MODE'])"],
        capture_output=True, text=True, cwd=ROOT)
    assert out.stdout.strip() == "standalone", out.stderr
