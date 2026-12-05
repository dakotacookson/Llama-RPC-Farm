"""Async decision queue: ask, answer, expiry defaults, and memory."""
import time

import assistant_decisions as d
from farm_addons import memory_brain as mb


def test_decision_ask_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    item = d.ask("o", "Deploy now?", options=["yes", "no"],
                 default="no", ttl=3600)
    assert item and item["status"] == "pending"
    assert d.list_open("o")[0]["id"] == item["id"]
    out = d.answer("o", item["id"], "yes")
    assert out and out["status"] == "answered" and out["answer"] == "yes"
    assert d.list_open("o") == []
    hits = mb.recall("o", scopes=["private:o"], query="Deploy",
                     kinds=["decision"])
    assert hits and "yes" in hits[0]["text"]


def test_decision_expiry_applies_default(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    item = d.ask("o", "Which target?", default="hold", ttl=60)
    changed = d.sweep("o", now=time.time() + 999)
    assert changed and changed[0]["id"] == item["id"]
    assert changed[0]["answer"] == "hold"
    hits = mb.recall("o", scopes=["private:o"], query="target",
                     kinds=["decision"])
    assert hits and "hold" in hits[0]["text"]


def test_decision_expiry_without_default(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    item = d.ask("o", "No default", ttl=60)
    changed = d.sweep("o", now=time.time() + 999)
    assert changed and changed[0]["answer"] is None
    assert d.list_open("o") == []
