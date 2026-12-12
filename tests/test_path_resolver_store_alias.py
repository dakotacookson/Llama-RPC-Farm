"""resolve_for translates a concrete path under a known store root for the consuming machine's OS."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import path_resolver  # noqa: E402

STORES = {"llm-models": {"linux": "/mnt/nas/llm-models", "windows": "\\\\10.0.0.75\\models\\llm-models"}}


def test_linux_mount_path_opens_on_windows(monkeypatch):
    monkeypatch.setattr(path_resolver, "_load_stores", lambda: STORES)
    p = "/mnt/nas/llm-models/dir/x-00001-of-00004.gguf"
    assert path_resolver.resolve_for(p, "windows") == "\\\\10.0.0.75\\models\\llm-models\\dir\\x-00001-of-00004.gguf"
    assert path_resolver.resolve_for(p, "linux") == p
    unc = "\\\\10.0.0.75\\models\\llm-models\\dir\\x.gguf"
    assert path_resolver.resolve_for(unc, "linux") == "/mnt/nas/llm-models/dir/x.gguf"


def test_other_paths_pass_through(monkeypatch):
    monkeypatch.setattr(path_resolver, "_load_stores", lambda: STORES)
    for p in ("/mnt/nas/llm-models2/x.gguf", "/home/u/models/x.gguf", "C:\\models\\x.gguf", ""):
        assert path_resolver.resolve_for(p, "windows") == p
    assert path_resolver.resolve_for("store://llm-models/a.gguf", "linux") == "/mnt/nas/llm-models/a.gguf"
