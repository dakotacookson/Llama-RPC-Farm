"""Big tool results are stored whole and paged, never silently cut."""
from routes import assistant as A


def test_spill_keeps_the_whole_output(tmp_path, monkeypatch):
    monkeypatch.setattr(A.runtime_paths, "data_dir", lambda: str(tmp_path))
    text = "".join(f"{i:06d}\n" for i in range(20000))  # 140 KB
    shown, meta = A._spill_show("dana", "c1", "read", text)
    assert meta["chars"] == len(text) and len(shown) < 8000
    got, off = "", 0
    while True:
        part = A._read_spill("dana", {"id": meta["id"], "offset": off,
                                      "limit": 60000})
        body = part.split("\n…[", 1)[0]
        got += body
        if "more chars; offset=" not in part:
            break
        off = int(part.rsplit("offset=", 1)[1].rstrip("]"))
    assert text in got


def test_reader_slices_are_not_spilled_again(tmp_path, monkeypatch):
    monkeypatch.setattr(A.runtime_paths, "data_dir", lambda: str(tmp_path))
    big = "y" * 50000
    shown, meta = A._spill_show("dana", "c1", "read_tool_output", big)
    assert shown == big and meta == {}
