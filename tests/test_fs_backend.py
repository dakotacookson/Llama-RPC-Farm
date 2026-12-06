import asyncio
import json

import fs_backend


def test_farm_fs_core_ops(monkeypatch, tmp_path):
    monkeypatch.setattr(fs_backend, "_root", lambda: str(tmp_path))
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("hello world\nbye\n", encoding="utf-8")
    listed = asyncio.run(fs_backend.fs_call(
        "list_dir", {"path": ""}, target="farm"))
    assert any(e["name"] == "sub" for e in listed["entries"])
    read = asyncio.run(fs_backend.fs_call(
        "read", {"path": "sub/a.txt"}, target="farm"))
    assert "hello world" in read["content"]
    globbed = asyncio.run(fs_backend.fs_call(
        "glob", {"pattern": "**/*.txt"}, target="farm"))
    assert "sub/a.txt" in globbed["paths"]
    grepped = asyncio.run(fs_backend.fs_call(
        "grep", {"pattern": "bye"}, target="farm"))
    assert grepped["matches"][0]["line"] == 2
    asyncio.run(fs_backend.fs_call(
        "edit", {"path": "sub/a.txt", "old_text": "bye", "new_text": "later"},
        target="farm"))
    assert "later" in (tmp_path / "sub" / "a.txt").read_text()


def test_farm_fs_unsupported_op_is_clear(monkeypatch, tmp_path):
    monkeypatch.setattr(fs_backend, "_root", lambda: str(tmp_path))
    try:
        asyncio.run(fs_backend.fs_call("patch", {"patch": ""}, target="farm"))
    except Exception as e:
        assert "not supported" in str(e)
    else:
        raise AssertionError("patch should not be silently accepted")
