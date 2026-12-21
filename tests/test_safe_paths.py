"""safe_paths: request-built paths never leave their folder."""
import os

import pytest

import safe_paths
from safe_paths import UnsafePath, under, within


def test_under_allows_children_and_base(tmp_path):
    assert under(str(tmp_path), "a", "b.md") == os.path.join(os.path.realpath(tmp_path), "a", "b.md")
    assert under(str(tmp_path), "") == os.path.realpath(tmp_path)


@pytest.mark.parametrize("bad", ["..", "../x", "a/../../x", "/etc/passwd"])
def test_under_refuses_escape(tmp_path, bad):
    with pytest.raises(UnsafePath):
        under(str(tmp_path / "store"), bad)


def test_under_refuses_symlink_escape(tmp_path):
    (tmp_path / "store").mkdir()
    (tmp_path / "outside").mkdir()
    os.symlink(tmp_path / "outside", tmp_path / "store" / "link")
    with pytest.raises(UnsafePath):
        under(str(tmp_path / "store"), "link", "f")


def test_within_prefix_sibling_is_not_inside(tmp_path):
    (tmp_path / "store").mkdir()
    (tmp_path / "store2").mkdir()
    assert within(str(tmp_path / "store" / "m.gguf"), [str(tmp_path / "store")])
    with pytest.raises(UnsafePath):
        within(str(tmp_path / "store2" / "m.gguf"), [str(tmp_path / "store")])


def test_within_skips_empty_roots(tmp_path):
    with pytest.raises(UnsafePath):
        within("/etc/passwd", ["", None])


def test_import_roots_include_home():
    assert os.path.expanduser("~") in safe_paths.local_import_roots()
