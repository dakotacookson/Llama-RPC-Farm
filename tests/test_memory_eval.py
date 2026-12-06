"""Formal memory evaluation harness: scoring, adapters, and a dry run."""
import json
import os
import time

import memory_eval as ev
from farm_addons import memory_brain as mb


def test_scores():
    assert ev.normalize("The Vault, on NAS!") == "vault on nas"
    assert ev.exact_match("NAS", "nas") == 1.0
    assert ev.token_f1("on the nas", "the nas") > 0.6
    assert ev.token_f1("", "nas") == 0.0


def test_parse_dates():
    assert ev.parse_date("2023/05/20 (Sat) 02:21")
    assert ev.parse_date("8 May, 2023")
    assert ev.parse_date("1:56 pm on 8 May, 2023")
    assert ev.parse_date("not a date") is None


def test_longmemeval_adapter():
    cases = ev.from_longmemeval([{
        "question_id": "q1",
        "question_type": "single-session-user",
        "question": "Where is the vault?",
        "answer": "nas",
        "question_date": "2023/05/20 (Sat) 02:21",
        "haystack_session_ids": ["s1", "s2"],
        "haystack_dates": ["2023/05/01 (Mon) 10:00",
                           "2023/05/10 (Wed) 10:00"],
        "haystack_sessions": [
            [{"role": "user", "content": "the vault is on nas"}],
            [{"role": "user", "content": "unrelated"}],
        ],
        "answer_session_ids": ["s1"],
    }])
    assert len(cases) == 1
    case = cases[0]
    assert case["scope"] == "eval:q1"
    assert case["episodes"][0]["source"] == "s1"
    assert case["questions"][0]["evidence"] == ["s1"]
    assert len(case["episodes"]) == 2


def test_locomo_adapter():
    cases = ev.from_locomo([{
        "sample_id": "conv-x",
        "conversation": {
            "speaker_a": "A", "speaker_b": "B",
            "session_1_date_time": "1:56 pm on 8 May, 2023",
            "session_1": [{"speaker": "A", "dia_id": "D1:1",
                           "text": "the vault is on nas"}],
            "session_2_date_time": "2:00 pm on 9 May, 2023",
            "session_2": [{"speaker": "B", "dia_id": "D2:1",
                           "text": "unrelated"}],
        },
        "qa": [{"question": "Where is the vault?", "answer": "nas",
                "evidence": ["D1:1"], "category": 1}],
    }])
    assert len(cases) == 1
    assert cases[0]["episodes"][0]["source"] == "D1:1"
    assert cases[0]["questions"][0]["evidence"] == ["D1:1"]


def test_unique_historical_episodes(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    a = mb.remember("o", scope="eval:c", kind="episode", text="same turn",
                    origin="owner", session="interactive", created=1000,
                    unique=True)
    b = mb.remember("o", scope="eval:c", kind="episode", text="same turn",
                    origin="owner", session="interactive", created=2000,
                    unique=True)
    assert a["id"] != b["id"]
    hits = mb.recall("o", scopes=["eval:c"], query="same turn", k=5,
                     now=3000)
    assert len(hits) == 2


def test_run_eval_retrieval_and_f1(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    now = time.time()
    cases = [{
        "id": "case1", "scope": "eval:case1",
        "episodes": [{"text": "the vault is on nas", "created": now,
                      "source": "s1"}],
        "questions": [{"id": "q1", "question": "Where is the vault?",
                       "answer": "nas", "type": "single",
                       "evidence": ["s1"], "now": now + 1}],
    }]
    result = ev.run_eval(
        cases, k=4,
        answer_fn=lambda q, ctx: "nas" if "nas" in ctx else "unknown")
    assert result["summary"]["n"] == 1
    assert result["summary"]["recall_at_k"] == 1.0
    assert result["summary"]["f1"] == 1.0
    assert result["rows"][0]["hits"] >= 1


def test_generic_and_report(tmp_path):
    path = tmp_path / "generic.json"
    path.write_text(json.dumps({"cases": [{
        "id": "g", "episodes": ["hello world"],
        "questions": [{"id": "q", "question": "hello", "answer": "world"}],
    }]}), encoding="utf-8")
    cases = ev.load_dataset("generic", str(path))
    assert cases[0]["scope"] == "eval:g"
    md = ev.report_markdown({
        "config": {"k": 4, "deep": False, "answer": False, "judge": False},
        "summary": {"n": 1, "recall_at_k": 1.0, "f1": None, "exact": None,
                    "judged": None, "tokens": 10, "latency_ms": 1.0},
        "by_type": {},
    })
    assert "Recall@4" in md and "100.0%" in md


def test_retrieve_graph_as_of_and_rerank(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    mb.remember("o", scope="eval:c", kind="fact",
                text="the vault is on nas", origin="owner",
                subject="vault", predicate="is_on", object="nas",
                valid_from=1000, source="s1")
    mb.remember("o", scope="eval:c", kind="fact",
                text="the vault is on synology", origin="owner",
                subject="vault", predicate="is_on", object="synology",
                valid_from=2000, source="s2")
    hits = ev.retrieve("o", "eval:c", "where is the vault", k=4, now=2500,
                       graph=True)
    sources = {h.get("source") for h in hits}
    assert "s2" in sources
    assert "s1" not in sources
    reranked = ev.retrieve(
        "o", "eval:c", "where is the vault", k=4, now=2500, graph=True,
        rerank=True,
        reranker=lambda q, t: {"order": list(reversed(range(len(t)))),
                               "scores": [0.0] * len(t), "method": "fake"})
    assert reranked and len(reranked) <= 4


def test_rank_metrics():
    sources = ["x", "s1", "s2", "s3"]
    evidence = ["s1", "s3"]
    assert ev.precision_at_k(sources, evidence, 4) == 0.5
    assert ev.reciprocal_rank(sources, evidence) == 0.5
    expected = ((1 / __import__("math").log2(3))
                + (1 / __import__("math").log2(5))) / (
                    1 + (1 / __import__("math").log2(3)))
    assert abs(ev.ndcg_at_k(sources, evidence, 4) - expected) < 1e-9
    assert ev.precision_at_k([], evidence) == 0.0
    assert ev.reciprocal_rank([], evidence) == 0.0
    assert ev.precision_at_k(sources, []) is None
    assert ev.ndcg_at_k(sources, []) is None


def test_run_eval_scorecard_and_reliability(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    now = time.time()
    cases = [{
        "id": "case1", "scope": "eval:case1",
        "episodes": [{"text": "the vault is on nas", "created": now,
                      "source": "s1"}],
        "questions": [{"id": "q1", "question": "Where is the vault?",
                       "answer": "nas", "type": "single",
                       "evidence": ["s1"], "now": now + 1}],
    }]
    result = ev.run_eval(cases, k=4,
                         answer_fn=lambda q, ctx: "nas" if "nas" in ctx else "?")
    summary = result["summary"]
    assert summary["precision_at_k"] == 1.0
    assert summary["mrr"] == 1.0
    assert summary["ndcg_at_k"] == 1.0
    assert summary["hit_rate"] == 1.0
    assert summary["retrieval_success_rate"] == 1.0
    assert summary["answer_success_rate"] == 1.0
    assert summary["write"]["success_rate"] == 1.0
    assert summary["total_p95_ms"] is not None
    assert result["scorecard"]["overall"] is not None
    md = ev.report_markdown(result)
    assert "## Scorecard" in md
    assert "Reliability" in md
    assert "Tokens / question" in md
