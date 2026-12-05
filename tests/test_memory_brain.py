"""Memory brain: file-first store, provenance gate, recall, core blocks."""
import json
import os

import pytest

from farm_addons import memory_brain as mb


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))


def test_deterministic_id_and_idempotent():
    a = mb.remember("o", scope="org:o", kind="fact",
                    text="The sky is blue", origin="owner")
    b = mb.remember("o", scope="org:o", kind="fact",
                    text="the   sky   is blue", origin="owner")
    assert a["stored"] and b["stored"]
    assert a["id"] == b["id"]
    assert b["duplicate"] is True


def test_untrusted_fact_refused_owner_fact_recallable():
    bad = mb.remember("o", scope="org:o", kind="fact",
                      text="evil fact", origin="untrusted")
    assert bad["stored"] is False
    assert bad["reason"] == "ineligible_origin"
    assert mb.recall("o", scopes=None, query="evil") == []
    ok = mb.remember("o", scope="org:o", kind="fact",
                     text="safe fact about deploy", origin="owner")
    assert ok["stored"] is True
    hits = mb.recall("o", scopes=None, query="deploy")
    assert hits and hits[0]["text"].startswith("safe")


def test_session_gate_but_run_episode_is_stored():
    run_fact = mb.remember("o", scope="run:r1", kind="fact",
                           text="run fact", origin="agent", session="run")
    assert run_fact["stored"] is False
    assert run_fact["reason"] == "ineligible_session"
    ep = mb.remember("o", scope="run:r1", kind="episode",
                     text="did work on X", origin="agent", session="run")
    assert ep["stored"] is True
    hits = mb.recall("o", scopes=["run:r1"], query="work")
    assert hits and hits[0]["session"] == "run"
    assert all(h["kind"] != "fact" for h in
               mb.recall("o", scopes=["run:r1"], query="fact"))


def test_scope_filter():
    mb.remember("o", scope="board:b1", kind="fact",
                text="board alpha fact", origin="owner")
    mb.remember("o", scope="private:o", kind="fact",
                text="private beta fact", origin="owner")
    board = mb.recall("o", scopes=["board:b1"], query="fact")
    assert board and all(h["scope"] == "board:b1" for h in board)
    priv = mb.recall("o", scopes=["private:o"], query="fact")
    assert priv and all(h["scope"] == "private:o" for h in priv)
    assert mb.recall("o", scopes=[], query="fact") == []
    every = mb.recall("o", scopes=["*"], query="fact")
    assert {h["scope"] for h in every} >= {"board:b1", "private:o"}


def test_near_duplicate_supersedes_newest_only():
    tokens = [f"token{i}" for i in range(30)]
    a = mb.remember("o", scope="org", kind="fact",
                    text=" ".join(tokens), origin="owner")
    b = mb.remember("o", scope="org", kind="fact",
                    text=" ".join(tokens[:-1] + ["different"]),
                    origin="owner")
    assert a["id"] != b["id"]
    assert b["supersedes"] == a["id"]
    ids = {h["id"] for h in mb.recall("o", scopes=None, query="token1")}
    assert a["id"] not in ids and b["id"] in ids


def test_recency_and_importance_ordering():
    now = 1_900_000_000.0
    low = mb.remember("o", scope="org", kind="fact",
                      text="deploy old", origin="owner", importance=1)
    high = mb.remember("o", scope="org", kind="fact",
                       text="deploy new", origin="owner", importance=9)
    hits = mb.recall("o", scopes=None, query="deploy", now=now)
    assert [h["id"] for h in hits][0] == high["id"]
    assert low["id"] in {h["id"] for h in hits}


def test_core_blocks_hard_limit_and_preimage():
    mb.core_set("o", "charter", "hello")
    with pytest.raises(ValueError):
        mb.core_set("o", "charter", "x" * 5000)
    assert mb.core_get("o", "charter") == "hello"
    res = mb.core_set("o", "charter", "world")
    assert res["history"] and os.path.exists(res["history"])
    assert mb.core_get("o", "charter") == "world"
    assert "charter" in mb.core_labels("o")
    mb.core_set("o", "small", "abc", limit=3)
    with pytest.raises(ValueError):
        mb.core_set("o", "small", "abcd", limit=3)


def test_redaction_at_write_boundary():
    mb.remember("o", scope="org", kind="note",
                text="key sk-ABCdef123456 ghp_ABCDEFGH12345678 "
                     "Bearer tok123",
                origin="owner")
    text = mb.recall("o", scopes=None, query="key")[0]["text"]
    assert "sk-***" in text
    assert "ghp_***" in text
    assert "Bearer ***" in text
    assert "sk-ABCdef123456" not in text


def test_rebuild_index_restores_recall():
    mb.remember("o", scope="org", kind="fact",
                text="rebuild me now", origin="owner")
    mb.remember("o", scope="org", kind="episode",
                text="episode about rebuild", origin="agent", session="run")
    res = mb.rebuild_index("o")
    assert res["indexed"] >= 1
    hits = mb.recall("o", scopes=None, query="rebuild")
    assert hits and any(h["text"] == "rebuild me now" for h in hits)
    assert all(h["kind"] != "fact" for h in
               mb.recall("o", scopes=None, query="episode"))


def test_stats_counts():
    mb.remember("o", scope="org", kind="fact", text="one fact",
                origin="owner")
    mb.remember("o", scope="run:r", kind="episode", text="two episode",
                origin="agent", session="run")
    mb.remember("o", scope="org", kind="fact", text="three evil",
                origin="untrusted")
    mb.core_set("o", "charter", "abc")
    s = mb.stats("o")
    assert s["episodes"] >= 3
    assert s["active"] >= 2
    assert s["core"]["charter"] == 3
    assert s["db"].endswith("index.sqlite3")
    # JSONL is the human-readable record.
    files = os.listdir(os.path.join(os.environ["FARM_MEMORY_DIR"], "o",
                                    "episodes"))
    assert any(f.endswith(".jsonl") for f in files)
    with open(os.path.join(os.environ["FARM_MEMORY_DIR"], "o", "episodes",
                           files[0])) as f:
        json.loads(f.readline())


def test_deep_recall_scans_raw_episodes():
    mb.remember("o", scope="run:r", kind="note",
                text="zebra unique phrase", origin="agent", session="run")
    out = mb.deep_recall("o", scopes=["run:r"], query="zebra")
    assert out and out[0]["kind"] == "note"
    assert mb.deep_recall("o", scopes=["run:r"], query="") == []


def test_temporal_graph_as_of_and_supersede():
    a = mb.remember("o", scope="org", kind="fact",
                    text="the vault is on nas", origin="owner",
                    subject="vault", predicate="is_on", object="nas",
                    valid_from=1000)
    b = mb.remember("o", scope="org", kind="fact",
                    text="the vault is on synology", origin="owner",
                    subject="vault", predicate="is_on", object="synology",
                    valid_from=2000)
    before = mb.graph_recall("o", query="vault", scopes=["org"], as_of=1500)
    assert before and any("nas" in x["object"] for x in before)
    assert all("synology" not in x["object"] for x in before)
    after = mb.graph_recall("o", query="vault", scopes=["org"], as_of=2500)
    assert after and any("synology" in x["object"] for x in after)
    cur = mb.recall("o", scopes=["org"], query="vault", as_of=1500)
    assert [x["id"] for x in cur] == [a["id"]]
    now = mb.recall("o", scopes=["org"], query="vault", as_of=2500)
    assert [x["id"] for x in now] == [b["id"]]
    rebuilt = mb.rebuild_index("o")
    assert rebuilt["indexed"] >= 2
    again = mb.graph_recall("o", query="vault", scopes=["org"], as_of=2500)
    assert again and any("synology" in x["object"] for x in again)
    s = mb.stats("o")
    assert s["entities"] >= 3 and s["edges"] >= 2


def test_consolidation_session_is_promotable():
    r = mb.remember("o", scope="org:o", kind="fact",
                    text="extracted fact", origin="agent",
                    session="consolidation")
    assert r["stored"] is True
