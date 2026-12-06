"""Formal memory evaluation harness (LongMemEval / LoCoMo / generic).

This is deliberately separate from the runtime: it ingests a dataset into the
real file-first brain under a throw-away owner, runs the real recall lanes, and
optionally asks a model to answer and judge. Datasets are never vendored; load
them from a local path.

Metrics:
- retrieval recall@k (session-level for LongMemEval, evidence-id for LoCoMo)
- token F1 / exact match for QA
- optional model judge (yes/no)
- tokens (estimated) and latency
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from datetime import datetime

from farm_addons import memory_brain


# --------------------------------------------------------------------------- scoring

def normalize(text) -> str:
    s = str(text or "").lower().strip()
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return " ".join(s.split())


def exact_match(pred, gold) -> float:
    return 1.0 if normalize(pred) == normalize(gold) else 0.0


def token_f1(pred, gold) -> float:
    p, g = normalize(pred).split(), normalize(gold).split()
    if not p or not g:
        return 0.0
    common = {}
    for token in p:
        common[token] = common.get(token, 0) + 1
    overlap = 0
    for token in g:
        if common.get(token, 0) > 0:
            common[token] -= 1
            overlap += 1
    if overlap == 0:
        return 0.0
    precision = overlap / len(p)
    recall = overlap / len(g)
    return 2 * precision * recall / (precision + recall)


def estimate_tokens(text) -> int:
    return (len(str(text or "")) + 3) // 4


DEFAULT_LATENCY_BUDGET_MS = float(
    os.environ.get("FARM_EVAL_LATENCY_BUDGET_MS", "2500") or 2500)
DEFAULT_TOKEN_BUDGET = float(
    os.environ.get("FARM_EVAL_TOKEN_BUDGET", "3000") or 3000)
SCORECARD_WEIGHTS = {"relevance": 0.35, "accuracy": 0.35,
                     "efficiency": 0.15, "reliability": 0.15}


def precision_at_k(sources, evidence, k=None) -> float | None:
    """Fraction of returned hits that are evidence, or None without evidence."""
    evidence_set = {str(x) for x in (evidence or [])}
    if not evidence_set:
        return None
    hits = [str(x) for x in (sources or [])]
    if k is not None:
        hits = hits[:max(0, int(k))]
    if not hits:
        return 0.0
    return sum(1 for x in hits if x in evidence_set) / float(len(hits))


def reciprocal_rank(sources, evidence) -> float | None:
    """Rank of the first evidence hit; zero when none is retrieved."""
    evidence_set = {str(x) for x in (evidence or [])}
    if not evidence_set:
        return None
    for i, source in enumerate(sources or [], 1):
        if str(source) in evidence_set:
            return 1.0 / i
    return 0.0


def ndcg_at_k(sources, evidence, k=None) -> float | None:
    """Binary-relevance nDCG over retrieved evidence hits."""
    evidence_set = {str(x) for x in (evidence or [])}
    if not evidence_set:
        return None
    hits = list(sources or [])
    if k is not None:
        hits = hits[:max(0, int(k))]
        limit = max(0, int(k))
    else:
        limit = len(evidence_set)
    relevant = min(len(evidence_set), limit)
    if relevant <= 0:
        return None
    dcg = sum((1.0 / math.log2(i + 1)) for i, source in enumerate(hits, 1)
              if str(source) in evidence_set)
    idcg = sum((1.0 / math.log2(i + 1)) for i in range(1, relevant + 1))
    return dcg / idcg if idcg else 0.0


# --------------------------------------------------------------------------- dates

_DATE_FORMATS = (
    "%Y/%m/%d (%a) %H:%M",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%d %B, %Y",
    "%d %B %Y",
    "%B %d, %Y",
    "%d %b, %Y",
    "%d %b %Y",
)


def parse_date(text):
    raw = str(text or "").strip()
    if not raw:
        return None
    candidates = [raw, raw.replace("on ", "").strip()]
    for cand in candidates:
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(cand, fmt).timestamp()
            except ValueError:
                continue
    match = re.search(
        r"(\d{1,2}:\d{2}\s*[ap]m)\s+on\s+(\d{1,2}\s+\w+,?\s+\d{4})",
        raw, re.I)
    if match:
        for fmt in ("%I:%M %p %d %B, %Y", "%I:%M %p %d %B %Y",
                    "%I:%M %p %d %b, %Y", "%I:%M %p %d %b %Y"):
            try:
                return datetime.strptime(
                    match.group(1) + " " + match.group(2), fmt).timestamp()
            except ValueError:
                continue
    return None


def _base_epoch(items):
    for item in items:
        ts = parse_date(item)
        if ts:
            return ts
    return time.time()


# --------------------------------------------------------------------------- loaders

def _episode(text, created, source="", session=""):
    return {"text": str(text or ""), "created": float(created or 0),
            "source": str(source or ""), "session": str(session or "")}


def _question(qid, question, answer, qtype="", evidence=None, now=None):
    return {"id": str(qid), "question": str(question or ""),
            "answer": "" if answer is None else str(answer),
            "type": str(qtype or ""), "evidence": list(evidence or []),
            "now": float(now or 0) or None}


def from_longmemeval(items, *, limit=None, max_questions=None):
    cases = []
    rows = list(items or [])
    if limit:
        rows = rows[:limit]
    for item in rows:
        qid = str(item.get("question_id") or f"lme-{len(cases)}")
        dates = item.get("haystack_dates") or []
        sessions = item.get("haystack_sessions") or []
        session_ids = item.get("haystack_session_ids") or []
        base = _base_epoch(dates)
        episodes = []
        for i, session in enumerate(sessions):
            created = parse_date(dates[i] if i < len(dates) else None)
            if created is None:
                created = base + i * 86400.0
            sid = str(session_ids[i]) if i < len(session_ids) else f"s{i + 1}"
            for j, turn in enumerate(session or []):
                if not isinstance(turn, dict):
                    continue
                role = str(turn.get("role") or "user")
                content = str(turn.get("content") or "")
                if not content:
                    continue
                episodes.append(_episode(f"{role}: {content}",
                                         created + j,
                                         source=sid))
        qtime = parse_date(item.get("question_date")) or (
            max((e["created"] for e in episodes), default=base))
        qtype = str(item.get("question_type") or "")
        if qid.lower().endswith("_abs"):
            qtype = "abstention"
        q = _question(qid, item.get("question"), item.get("answer"), qtype,
                      item.get("answer_session_ids"), qtime)
        cases.append({"id": qid, "scope": "eval:" + qid,
                      "episodes": episodes, "questions": [q]})
    return _cap_questions(cases, max_questions)


def from_locomo(items, *, limit=None, max_questions=None):
    cases = []
    rows = list(items or [])
    if limit:
        rows = rows[:limit]
    for index, item in enumerate(rows):
        sid = str(item.get("sample_id") or f"locomo-{index}")
        conv = item.get("conversation") or {}
        if not isinstance(conv, dict):
            continue
        keys = []
        for key in conv:
            m = re.fullmatch(r"session_(\d+)", key or "")
            if m:
                keys.append((int(m.group(1)), key))
        keys.sort()
        base = _base_epoch([conv.get(f"{key}_date_time") for _, key in keys])
        episodes = []
        for order, (_n, key) in enumerate(keys):
            created = parse_date(conv.get(f"{key}_date_time"))
            if created is None:
                created = base + order * 86400.0
            for j, turn in enumerate(conv.get(key) or []):
                if not isinstance(turn, dict):
                    continue
                text = str(turn.get("text") or "")
                if not text:
                    continue
                episodes.append(_episode(
                    f"{turn.get('speaker') or 'speaker'}: {text}",
                    created + j, source=str(turn.get("dia_id") or "")))
        questions = []
        for qindex, qa in enumerate(item.get("qa") or []):
            if not isinstance(qa, dict):
                continue
            qtime = max((e["created"] for e in episodes), default=base) + 86400.0
            questions.append(_question(
                f"{sid}:{qindex}", qa.get("question"), qa.get("answer"),
                "category_" + str(qa.get("category") or ""),
                qa.get("evidence"), qtime))
        if episodes:
            cases.append({"id": sid, "scope": "eval:" + sid,
                          "episodes": episodes, "questions": questions})
    return _cap_questions(cases, max_questions)


def _cap_questions(cases, max_questions):
    if not max_questions:
        return cases
    left = int(max_questions)
    for case in cases:
        if left <= 0:
            case["questions"] = []
            continue
        case["questions"] = case["questions"][:left]
        left -= len(case["questions"])
    return cases


def _normalize_generic_case(raw, index):
    episodes = []
    for ep in raw.get("episodes") or []:
        if isinstance(ep, str):
            episodes.append(_episode(ep, time.time()))
        elif isinstance(ep, dict):
            episodes.append(_episode(
                ep.get("text") or ep.get("content"), ep.get("created") or time.time(),
                ep.get("source"), ep.get("session")))
    questions = []
    for q in raw.get("questions") or []:
        if not isinstance(q, dict):
            continue
        questions.append(_question(
            q.get("id") or f"q{len(questions)}", q.get("question"),
            q.get("answer"), q.get("type"), q.get("evidence"),
            q.get("now") or q.get("question_time")))
    cid = str(raw.get("id") or f"case-{index}")
    return {"id": cid, "scope": str(raw.get("scope") or ("eval:" + cid)),
            "episodes": episodes, "questions": questions}


def from_generic(data):
    if isinstance(data, dict) and "cases" in data:
        data = data["cases"]
    if not isinstance(data, list):
        data = [data]
    return [_normalize_generic_case(x, i) for i, x in enumerate(data)
            if isinstance(x, dict)]


def load_dataset(kind, path, *, limit=None, max_questions=None):
    kind = str(kind or "generic").lower()
    if path.endswith(".jsonl"):
        rows = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        data = rows
    else:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    if kind in ("longmemeval", "lme"):
        return from_longmemeval(data, limit=limit,
                                max_questions=max_questions)
    if kind in ("locomo", "lo"):
        return from_locomo(data, limit=limit, max_questions=max_questions)
    return from_generic(data)


# --------------------------------------------------------------------------- run

def ingest(owner, case):
    stats = {"attempts": 0, "stored": 0, "duplicate": 0, "gated": 0,
             "errors": 0, "ms": 0.0}
    for ep in case.get("episodes") or []:
        stats["attempts"] += 1
        started = time.monotonic()
        try:
            result = memory_brain.remember(
                owner, scope=case["scope"], kind="episode",
                text=ep.get("text") or "", origin="owner",
                session="interactive", importance=5,
                source=ep.get("source") or "", created=ep.get("created"),
                unique=True)
            if result.get("duplicate"):
                stats["duplicate"] += 1
            elif result.get("stored"):
                stats["stored"] += 1
            else:
                stats["gated"] += 1
        except Exception:  # noqa: BLE001 - reported as a reliability failure
            stats["errors"] += 1
        finally:
            stats["ms"] += (time.monotonic() - started) * 1000.0
    return stats


def _rrf(lists, k=60):
    scores, items = {}, {}
    for rows in lists:
        for rank, row in enumerate(rows):
            key = row.get("id") or id(row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
            items.setdefault(key, row)
    return [items[key] for key in sorted(scores, key=lambda x: -scores[x])]


def retrieve(owner, scope, query, *, k=8, deep=False, now=None,
             graph=False, hops=1, rerank=False, reranker=None):
    base_k = k * 4 if (graph or rerank) else k
    hits = memory_brain.recall(owner, scopes=[scope], query=query, k=base_k,
                               now=now, as_of=now)
    lanes = [hits]
    if deep:
        lanes.append(memory_brain.deep_recall(owner, scopes=[scope],
                                              query=query, k=base_k, now=now))
    if graph:
        lanes.append(memory_brain.graph_recall(
            owner, query=query, scopes=[scope], as_of=now, hops=hops,
            k=base_k))
    hits = _rrf(lanes) if len(lanes) > 1 else list(hits)
    if rerank:
        if reranker is None:
            from farm_addons import rerank as _rerank
            reranker = _rerank.rerank
        pool = hits[:max(k * 4, 20)]
        result = reranker(query, [h.get("text") or "" for h in pool])
        order = result.get("order") if isinstance(result, dict) else result
        hits = [pool[i] for i in (order or []) if 0 <= int(i) < len(pool)]
    return hits[:k]


def answer_with_model(owner, question, context):
    """Answer from context using the farm's resolved chat model (opt-in)."""
    from assistant_chief import _review_completion, _target
    target = _target(owner)
    if not target or not target.get("base"):
        raise RuntimeError("no model target for evaluator; pass --owner "
                           "for an Assistant identity with a chat model")
    prompt = ("Answer the question using ONLY the context below. Be concise. "
              "If the context is insufficient, answer exactly: I don't know.\n\n"
              f"Context:\n{context[:12000]}\n\nQuestion: {question}\nAnswer:")
    return _review_completion(prompt, target["model"], target["base"],
                              target["headers"])


def judge_with_model(owner, question, gold, pred):
    from assistant_chief import _review_completion, _target
    target = _target(owner)
    if not target or not target.get("base"):
        raise RuntimeError("no model target for judge")
    prompt = ("Is this answer correct? Reply YES or NO only.\n"
              f"Question: {question}\nGold: {gold}\nAnswer: {pred}")
    text = _review_completion(prompt, target["model"], target["base"],
                              target["headers"])
    return 1.0 if str(text).strip().lower().startswith("y") else 0.0


def _write_summary(stats):
    attempts = int(stats.get("attempts") or 0)
    stored = int(stats.get("stored") or 0)
    duplicate = int(stats.get("duplicate") or 0)
    gated = int(stats.get("gated") or 0)
    errors = int(stats.get("errors") or 0)
    successful = stored + duplicate
    return {
        "attempts": attempts,
        "stored": stored,
        "duplicate": duplicate,
        "gated": gated,
        "errors": errors,
        "success_rate": (successful / attempts) if attempts else None,
        "avg_ms": round(float(stats.get("ms") or 0.0) / attempts, 2)
        if attempts else None,
    }


def _summary(rows, write=None):
    def avg(key, subset=None):
        vals = [r[key] for r in (subset if subset is not None else rows)
                if r.get(key) is not None]
        return sum(vals) / len(vals) if vals else None

    def total(key):
        return sum(float(r.get(key) or 0) for r in rows)

    n = len(rows)
    total_tokens = total("tokens")
    summary = {
        "n": n,
        "recall_at_k": avg("recall"),
        "precision_at_k": avg("precision"),
        "mrr": avg("mrr"),
        "ndcg_at_k": avg("ndcg"),
        "hit_rate": avg("hit_rate"),
        "f1": avg("f1"),
        "exact": avg("exact"),
        "judged": avg("judged"),
        "answer_rate": avg("answer_rate"),
        "tokens": total_tokens,
        "context_tokens": total("context_tokens"),
        "answer_tokens": total("answer_tokens"),
        "tokens_per_question": round(total_tokens / n, 2) if n else None,
        "latency_ms": avg("latency_ms"),
        "retrieval_ms": avg("retrieval_ms"),
        "retrieval_p50_ms": _percentile([r.get("retrieval_ms") for r in rows],
                                        0.50),
        "retrieval_p95_ms": _percentile([r.get("retrieval_ms") for r in rows],
                                        0.95),
        "answer_ms": avg("answer_ms"),
        "answer_p95_ms": _percentile([r.get("answer_ms") for r in rows],
                                     0.95),
        "total_p95_ms": _percentile([r.get("latency_ms") for r in rows],
                                    0.95),
        "retrieval_success_rate": avg("retrieval_ok"),
        "answer_success_rate": avg("answer_ok"),
        "judge_success_rate": avg("judge_ok"),
        "errors": sum(1 for r in rows if r.get("error")),
    }
    if write is not None:
        summary["write"] = _write_summary(write)
    return summary


def _weighted(parts):
    available = [(float(value), float(weight)) for value, weight in parts
                 if value is not None and float(weight) > 0]
    if not available:
        return None
    total_weight = sum(weight for _value, weight in available)
    return sum(value * weight for value, weight in available) / total_weight


def scorecard(summary, *, latency_budget_ms=DEFAULT_LATENCY_BUDGET_MS,
              token_budget=DEFAULT_TOKEN_BUDGET):
    """Turn the raw eval summary into a directional, weighted scorecard.

    Weights and budgets are explicit so comparisons use the same assumptions.
    This is a decision aid, not an absolute quality guarantee.
    """
    relevance = _weighted([
        (summary.get("recall_at_k"), 0.45),
        (summary.get("ndcg_at_k"), 0.30),
        (summary.get("precision_at_k"), 0.15),
        (summary.get("mrr"), 0.10),
    ])
    accuracy = summary.get("judged")
    if accuracy is None:
        accuracy = summary.get("f1")
    if accuracy is None:
        accuracy = summary.get("exact")
    latency = summary.get("total_p95_ms")
    if latency is None:
        latency = summary.get("latency_ms")
    latency_score = None
    if latency is not None:
        latency_score = max(0.0, 1.0 - min(1.0, float(latency)
                                          / float(latency_budget_ms)))
    tokens = summary.get("tokens_per_question")
    token_score = None
    if tokens is not None:
        token_score = max(0.0, 1.0 - min(1.0, float(tokens)
                                        / float(token_budget)))
    efficiency = _weighted([(latency_score, 0.5), (token_score, 0.5)])
    write = summary.get("write") or {}
    reliability = _weighted([
        (summary.get("retrieval_success_rate"), 0.30),
        (summary.get("answer_success_rate"), 0.25),
        (summary.get("judge_success_rate"), 0.15),
        (write.get("success_rate"), 0.30),
    ])
    overall = _weighted([
        (relevance, SCORECARD_WEIGHTS["relevance"]),
        (accuracy, SCORECARD_WEIGHTS["accuracy"]),
        (efficiency, SCORECARD_WEIGHTS["efficiency"]),
        (reliability, SCORECARD_WEIGHTS["reliability"]),
    ])
    return {
        "relevance": relevance,
        "accuracy": accuracy,
        "efficiency": efficiency,
        "reliability": reliability,
        "overall": round(overall * 100.0, 1) if overall is not None else None,
        "weights": dict(SCORECARD_WEIGHTS),
        "budgets": {"latency_p95_ms": latency_budget_ms,
                    "tokens_per_question": token_budget},
    }


def run_eval(cases, *, owner=None, k=8, deep=False, answer_fn=None,
             judge_fn=None, graph=False, hops=1, rerank=False,
             reranker=None):
    owner = owner or ("eval-" + uuid.uuid4().hex[:12])
    rows = []
    write_total = {"attempts": 0, "stored": 0, "duplicate": 0, "gated": 0,
                   "errors": 0, "ms": 0.0}
    for case in cases:
        write_part = ingest(owner, case)
        for key, value in write_part.items():
            write_total[key] = write_total.get(key, 0) + value
        for q in case.get("questions") or []:
            started = time.monotonic()
            retrieval_error = ""
            retrieval_started = time.monotonic()
            try:
                hits = retrieve(owner, case["scope"], q["question"], k=k,
                                deep=deep, now=q.get("now"), graph=graph,
                                hops=hops, rerank=rerank, reranker=reranker)
            except Exception as exc:  # noqa: BLE001 - recorded as a failure
                hits = []
                retrieval_error = str(exc)
            retrieval_ms = (time.monotonic() - retrieval_started) * 1000.0
            sources = [str(h.get("source") or "") for h in hits]
            evidence = [str(e) for e in (q.get("evidence") or [])]
            if retrieval_error:
                recall = precision = rr = ndcg = None
            else:
                recall = (1.0 if set(sources) & set(evidence)
                          else 0.0) if evidence else None
                precision = precision_at_k(sources, evidence, k)
                rr = reciprocal_rank(sources, evidence)
                ndcg = ndcg_at_k(sources, evidence, k)
            context = "\n\n".join(
                (str(h.get("text") or "")[:2000]) for h in hits)
            context_tokens = estimate_tokens(context)
            answer_started = time.monotonic()
            answer = ""
            answer_error = ""
            f1 = exact = judged = None
            if answer_fn:
                try:
                    result = answer_fn(q["question"], context)
                    answer = "" if result is None else str(result)
                    f1 = token_f1(answer, q["answer"])
                    exact = exact_match(answer, q["answer"])
                except Exception as exc:  # noqa: BLE001
                    answer_error = str(exc)
            answer_ms = (time.monotonic() - answer_started) * 1000.0
            judge_error = ""
            if judge_fn and answer_fn and not answer_error:
                try:
                    judged = judge_fn(q["question"], q["answer"], answer)
                except Exception as exc:  # noqa: BLE001
                    judge_error = str(exc)
            error = retrieval_error or answer_error or judge_error
            total_ms = (time.monotonic() - started) * 1000.0
            answer_ok = None
            if answer_fn:
                answer_ok = 0.0 if answer_error else 1.0
            judge_ok = None
            if judge_fn and answer_fn:
                judge_ok = 0.0 if judge_error else 1.0
            rows.append({
                "case": case["id"], "id": q["id"], "type": q.get("type"),
                "question": q["question"], "answer": q["answer"],
                "prediction": answer, "hits": len(hits),
                "sources": sources[:k], "evidence": evidence,
                "recall": recall, "precision": precision, "mrr": rr,
                "ndcg": ndcg, "hit_rate": 1.0 if hits else 0.0,
                "f1": f1, "exact": exact, "judged": judged,
                "answer_rate": (1.0 if answer.strip() else 0.0)
                if answer_fn else None,
                "retrieval_ok": 0.0 if retrieval_error else 1.0,
                "answer_ok": answer_ok, "judge_ok": judge_ok,
                "context_tokens": context_tokens,
                "answer_tokens": estimate_tokens(answer),
                "tokens": context_tokens + estimate_tokens(answer),
                "retrieval_ms": round(retrieval_ms, 2),
                "answer_ms": round(answer_ms, 2),
                "latency_ms": round(total_ms, 2),
                "error": error,
            })
    summary = _summary(rows, write_total)
    types = sorted({r["type"] for r in rows if r.get("type")})
    by_type = {t: _summary([r for r in rows if r["type"] == t])
               for t in types}
    return {"owner": owner, "config": {"k": k, "deep": bool(deep),
                                       "graph": bool(graph), "hops": hops,
                                       "rerank": bool(rerank),
                                       "answer": bool(answer_fn),
                                       "judge": bool(judge_fn)},
            "summary": summary, "scorecard": scorecard(summary),
            "by_type": by_type, "rows": rows}


def report_markdown(result):
    s = result["summary"]
    cfg = {"k": 4, "deep": False, "graph": False, "hops": 1,
           "rerank": False, "answer": False, "judge": False}
    cfg.update(result.get("config") or {})
    score = result.get("scorecard") or scorecard(s)
    write = s.get("write") or {}
    lines = [
        "# Memory evaluation",
        "",
        f"Config: k={cfg['k']} · deep={cfg['deep']} · graph={cfg['graph']} · "
        f"hops={cfg['hops']} · rerank={cfg['rerank']} · "
        f"answer={cfg['answer']} · judge={cfg['judge']}",
        "",
        "## Scorecard",
        "",
        "| Dimension | Score | Main signal |",
        "|---|---|---|",
        f"| Relevance | {_pct(score.get('relevance'))} | recall, precision, MRR, nDCG |",
        f"| Accuracy | {_pct(score.get('accuracy'))} | judge or token F1 |",
        f"| Efficiency | {_pct(score.get('efficiency'))} | p95 latency and tokens |",
        f"| Reliability | {_pct(score.get('reliability'))} | save/recall/answer success |",
        f"| **Overall** | **{_points(score.get('overall'))}** | weighted directional |",
        "",
        f"Budgets: p95 ≤ {score['budgets']['latency_p95_ms']:.0f} ms · "
        f"≤ {score['budgets']['tokens_per_question']:.0f} tokens/question. "
        "Weights are explicit in the JSON result.",
        "",
        "## Relevance",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Questions | {s.get('n', 0)} |",
        f"| Recall@{cfg['k']} | {_pct(s.get('recall_at_k'))} |",
        f"| Precision@{cfg['k']} | {_pct(s.get('precision_at_k'))} |",
        f"| MRR | {_pct(s.get('mrr'))} |",
        f"| nDCG@{cfg['k']} | {_pct(s.get('ndcg_at_k'))} |",
        f"| Hit rate | {_pct(s.get('hit_rate'))} |",
        "",
        "## Accuracy",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Token F1 | {_pct(s.get('f1'))} |",
        f"| Exact match | {_pct(s.get('exact'))} |",
        f"| Model judge | {_pct(s.get('judged'))} |",
        f"| Answer rate | {_pct(s.get('answer_rate'))} |",
        "",
        "## Speed and efficiency",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Retrieval mean | {_ms(s.get('retrieval_ms'))} |",
        f"| Retrieval p50 / p95 | {_ms(s.get('retrieval_p50_ms'))} / "
        f"{_ms(s.get('retrieval_p95_ms'))} |",
        f"| Answer mean / p95 | {_ms(s.get('answer_ms'))} / "
        f"{_ms(s.get('answer_p95_ms'))} |",
        f"| Total p95 | {_ms(s.get('total_p95_ms'))} |",
        f"| Est. tokens | {s.get('tokens', 0)} |",
        f"| Tokens / question | {_num(s.get('tokens_per_question'))} |",
        "",
        "## Reliability",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Writes stored / duplicate / gated / error | "
        f"{write.get('stored', 0)} / {write.get('duplicate', 0)} / "
        f"{write.get('gated', 0)} / {write.get('errors', 0)} |",
        f"| Write success | {_pct(write.get('success_rate'))} |",
        f"| Retrieval success | {_pct(s.get('retrieval_success_rate'))} |",
        f"| Answer success | {_pct(s.get('answer_success_rate'))} |",
        f"| Judge success | {_pct(s.get('judge_success_rate'))} |",
        f"| Row errors | {s.get('errors', 0)} |",
    ]
    if result.get("by_type"):
        lines += ["", "## By type", "", "| Type | n | Recall | F1 |",
                  "|---|---|---|---|"]
        for name, sub in result["by_type"].items():
            lines.append(f"| {name} | {sub['n']} | {_pct(sub.get('recall_at_k'))} "
                         f"| {_pct(sub.get('f1'))} |")
    return "\n".join(lines) + "\n"


def _percentile(values, quantile):
    ordered = sorted(float(v) for v in values if v is not None)
    if not ordered:
        return None
    index = min(len(ordered) - 1,
                max(0, int(math.ceil(quantile * len(ordered))) - 1))
    return round(ordered[index], 2)


def _pct(value):
    return "—" if value is None else f"{100 * float(value):.1f}%"


def _ms(value):
    return "—" if value is None else f"{float(value):.1f} ms"


def _points(value):
    return "—" if value is None else f"{float(value):.1f} / 100"


def _num(value):
    return "—" if value is None else f"{float(value):.1f}"
