"""vendor_assets: pinned UI binaries are only ever served when the hash matches."""
import hashlib
import io
import os
from pathlib import Path

import pytest

import vendor_assets


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _patch(monkeypatch, payloads):
    """Serve the given byte payloads for successive urlopen calls."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        data = payloads[len(seen) - 1]
        if isinstance(data, Exception):
            raise data
        return _Resp(data)

    monkeypatch.setattr(vendor_assets.urllib.request, "urlopen", fake_urlopen)
    return seen


@pytest.fixture
def asset(monkeypatch):
    good = b"\0asm-test-payload"
    rel = "vendor/test/x.wasm"
    monkeypatch.setitem(vendor_assets.ASSETS, rel, (
        hashlib.sha256(good).hexdigest(), ("https://a.example/x.wasm", "https://b.example/x.wasm")))
    return rel, good


def test_download_verified_and_cached(tmp_path, monkeypatch, asset):
    rel, good = asset
    seen = _patch(monkeypatch, [good])
    p = vendor_assets.locate(rel, str(tmp_path / "static"), str(tmp_path / "cache"))
    assert Path(p).read_bytes() == good
    assert len(seen) == 1
    # second call uses the cache, no download
    assert vendor_assets.locate(rel, str(tmp_path / "static"), str(tmp_path / "cache")) == p
    assert len(seen) == 1


def test_bad_hash_never_lands_and_falls_back_to_mirror(tmp_path, monkeypatch, asset):
    rel, good = asset
    seen = _patch(monkeypatch, [b"tampered", good])
    d = tmp_path / "dl"
    p = vendor_assets.fetch(rel, str(d / "x.wasm"))
    assert Path(p).read_bytes() == good
    assert seen == ["https://a.example/x.wasm", "https://b.example/x.wasm"]
    assert sorted(os.listdir(d)) == ["x.wasm"]  # no temp files left behind


def test_all_mirrors_bad_raises_and_leaves_nothing(tmp_path, monkeypatch, asset):
    rel, _ = asset
    _patch(monkeypatch, [b"tampered", OSError("down")])
    d = tmp_path / "dl"
    with pytest.raises(vendor_assets.AssetError):
        vendor_assets.fetch(rel, str(d / "x.wasm"))
    assert os.listdir(d) == []


def test_bundled_copy_preferred(tmp_path, monkeypatch, asset):
    rel, _ = asset
    bundled = tmp_path / "static" / "vendor" / "test" / "x.wasm"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"from-release")
    seen = _patch(monkeypatch, [])
    assert vendor_assets.locate(rel, str(tmp_path / "static"), str(tmp_path / "cache")) == str(bundled)
    assert seen == []


def test_app_route_serves_verified_download(tmp_path, monkeypatch, asset):
    """The farm route wins over the /static mount and serves the fetched file."""
    rel, good = asset
    s = tmp_path / "settings.yaml"
    s.write_text("access_keys: {}\n")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(s))
    from fastapi.testclient import TestClient

    import app as app_module
    monkeypatch.setattr(app_module, "data_dir", lambda: str(tmp_path / "data"))
    app_module._vendor_asset_route(rel)
    # the app may already be imported (by an earlier test) with the /static
    # mount registered; production registers these routes before the mount
    app_module.app.router.routes.insert(0, app_module.app.router.routes.pop())
    _patch(monkeypatch, [good])
    r = TestClient(app_module.app).get("/static/" + rel)
    assert r.status_code == 200 and r.content == good
    assert r.headers["content-type"] == "application/wasm"
    _patch(monkeypatch, [b"tampered", b"tampered"])
    (tmp_path / "data" / "cache" / "vendor" / "test" / "x.wasm").unlink()
    r = TestClient(app_module.app).get("/static/" + rel)
    assert r.status_code == 503 and b"tampered" not in r.content
