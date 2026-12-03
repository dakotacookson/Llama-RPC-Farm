"""Artifacts: multi-select (whole-card), bulk zip download, one-click delete.

The Artifacts tab lets a user select any number of rows (or All) and download
them as one zip, or delete them immediately. Selection is whole-card, not a
radio/checkbox control, and no native confirm() gate is used.

Backend zip logic is unit-tested with a stubbed artifact_download; UI behavior
is pinned as greppable contracts (no JS harness).
"""
import io
import os
import zipfile

from farm_addons import terminal

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_artifacts_zip_packages_selected(monkeypatch):
    monkeypatch.setattr(terminal, "artifact_download",
                        lambda uid, p: ("data:" + p).encode())
    data = terminal.artifacts_zip("u", ["a.txt", "dir/b.md", "a.txt"])
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert set(zf.namelist()) == {"a.txt", "dir/b.md"}
    assert zf.read("a.txt") == b"data:a.txt"


def test_artifacts_zip_rejects_empty_and_bad_paths(monkeypatch):
    monkeypatch.setattr(terminal, "artifact_download",
                        lambda uid, p: b"x")
    for bad in ([], ["../escape.txt"]):
        try:
            terminal.artifacts_zip("u", bad)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)


def test_artifacts_zip_route_registered():
    routes = _src(os.path.join("src", "routes", "addons_terminal.py"))
    assert "/api/addons/terminal/artifacts/zip" in routes
    assert "terminal.artifacts_zip" in routes
    assert 'media_type="application/zip"' in routes


def test_artifact_rows_are_whole_card_selects():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert 'data-artifact-row=' in js
    assert 'role="checkbox"' in js
    assert "data-artifact-check" not in js
    assert "function _asstArtifactToggle" in js


def test_artifact_bulk_download_uses_zip():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "/api/addons/terminal/artifacts/zip" in js
    assert "function _asstDownloadSelectedArtifacts" in js


def test_artifact_delete_has_no_confirm():
    js = _src(os.path.join("ui", "static", "app.js"))
    for name in ("_asstDeleteArtifacts", "_asstDeleteArtifact"):
        body = js.split(f"async function {name}", 1)[1].split("\nfunction ", 1)[0]
        assert "confirm(" not in body


def test_artifacts_bulk_ui_and_css():
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    assert 'id="asst-artifacts-select-all"' in tpl
    assert 'id="asst-artifacts-select-toggle"' in tpl
    assert 'id="asst-artifacts-download"' in tpl
    assert 'id="asst-artifacts-delete"' in tpl
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".asst-artifact.selected" in css
