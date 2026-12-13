"""Farm-native file search stays bounded and never blocks the server."""
import asyncio
import os
import threading

import fs_backend


def _tree(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "homelab.md").write_text("homelab notes\n")
    (tmp_path / "a" / "b" / "my-homelab.txt").write_text("rack\nhomelab\n")
    (tmp_path / "node_modules" / "x" / "homelab.js").write_text("homelab\n")
    (tmp_path / "a" / "model.gguf").write_bytes(b"GGUF\0" + b"homelab" * 10)
    return str(tmp_path)


def test_glob_recursive_matches_top_level_and_prunes_skip_dirs(tmp_path):
    base = _tree(tmp_path)
    out = fs_backend._local("glob", {"pattern": "**/*homelab*", "path": base})
    names = sorted(os.path.basename(p) for p in out["paths"])
    assert names == ["homelab.md", "my-homelab.txt"]
    assert not out["truncated"]


def test_glob_without_recursion_is_plain_glob(tmp_path):
    base = _tree(tmp_path)
    out = fs_backend._local("glob", {"pattern": "*.md", "path": base})
    assert [os.path.basename(p) for p in out["paths"]] == ["homelab.md"]


def test_grep_skips_binary_and_big_files(tmp_path, monkeypatch):
    base = _tree(tmp_path)
    big = tmp_path / "a" / "big.log"
    big.write_text("homelab\n" * 10)
    monkeypatch.setattr(fs_backend, "GREP_MAX_FILE", 40)
    out = fs_backend._local("grep", {"pattern": "homelab", "path": base})
    files = {os.path.basename(m["path"]) for m in out["matches"]}
    assert files == {"homelab.md", "my-homelab.txt"}


def test_glob_stops_at_the_time_budget(tmp_path, monkeypatch):
    base = _tree(tmp_path)
    monkeypatch.setattr(fs_backend, "GLOB_BUDGET_S", -1.0)
    out = fs_backend._local("glob", {"pattern": "**/*", "path": base})
    assert out["truncated"] and "stopped after" in out["note"]


def test_farm_file_ops_run_off_the_event_loop(monkeypatch):
    seen = {}

    def fake_local(op, args):
        seen["thread"] = threading.current_thread() is threading.main_thread()
        return {"ok": True}

    monkeypatch.setattr(fs_backend, "_local", fake_local)
    out = asyncio.run(fs_backend.fs_call("glob", {}, target="farm"))
    assert out == {"ok": True} and seen["thread"] is False


def test_read_line_ranges_walk_a_big_file(tmp_path):
    f = tmp_path / "big.log"
    f.write_text("".join(f"line {i}\n" for i in range(1, 2501)))
    seen, start = [], 1
    while True:
        out = fs_backend._local("read", {"path": str(f), "start_line": start,
                                         "max_lines": 1000})
        seen += out["content"].split("\n")
        if "next_line" not in out:
            break
        start = out["next_line"]
    assert len(seen) == 2500
    assert seen[0] == "1\tline 1" and seen[-1] == "2500\tline 2500"


def test_read_line_cuts_giant_lines(tmp_path):
    f = tmp_path / "min.json"
    f.write_text("x" * 50000 + "\nok\n")
    out = fs_backend._local("read", {"path": str(f), "start_line": 1})
    first, second = out["content"].split("\n")
    assert "line cut, 50000 chars" in first and second == "2\tok"


def test_read_byte_offsets(tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("abcdefghij")
    out = fs_backend._local("read", {"path": str(f), "max_bytes": 4})
    assert out["content"] == "abcd" and out["next_offset"] == 4
    out = fs_backend._local("read", {"path": str(f), "offset": 8})
    assert out["content"] == "ij" and "next_offset" not in out
