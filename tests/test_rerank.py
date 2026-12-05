"""Tiny reranker: lexical fallback and stable ordering."""
from farm_addons import rerank as rr


def test_lexical_fallback_orders_relevant_first(monkeypatch):
    monkeypatch.setattr(rr, "_onnx_scores", lambda q, t: None)
    out = rr.rerank("where is the vault on nas",
                    ["unrelated note", "the vault is on nas"])
    assert out["method"] == "lexical"
    assert out["order"][0] == 1
    assert len(out["scores"]) == 2


def test_empty_and_top_k(monkeypatch):
    monkeypatch.setattr(rr, "_onnx_scores", lambda q, t: None)
    assert rr.rerank("x", [])["order"] == []
    out = rr.rerank("a b c", ["a", "b", "c"], top_k=2)
    assert len(out["order"]) == 2


def test_reset_clears_cached_state():
    rr._STATE = True
    rr.reset()
    assert rr._STATE is None
