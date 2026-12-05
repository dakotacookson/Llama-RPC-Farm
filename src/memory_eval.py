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
    for ep in case.get("episodes") or []:
        memory_brain.remember(
            owner, scope=case["scope"], kind="episode",
            text=ep.get("text") or "", origin="owner", session="interactive",
            importance=5, source=ep.get("source") or "",
            created=ep.get("created"), unique=True)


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


def _summary(rows):
    def avg(key, subset=None):
        vals = [r[key] for r in (subset if subset is not None else rows)
                if r.get(key) is not None]
        return sum(vals) / len(vals) if vals else None
    return {"n": len(rows),
            "recall_at_k": avg("recall"),
            "f1": avg("f1"),
            "exact": avg("exact"),
            "judged": avg("judged"),
            "tokens": sum(int(r.get("tokens") or 0) for r in rows),
            "latency_ms": avg("latency_ms")}


def run_eval(cases, *, owner=None, k=8, deep=False, answer_fn=None,
             judge_fn=None, graph=False, hops=1, rerank=False,
             reranker=None):
    owner = owner or ("eval-" + uuid.uuid4().hex[:12])
    rows = []
    for case in cases:
        ingest(owner, case)
        for q in case.get("questions") or []:
            started = time.monotonic()
            hits = retrieve(owner, case["scope"], q["question"], k=k,
                            deep=deep, now=q.get("now"), graph=graph,
                            hops=hops, rerank=rerank, reranker=reranker)
            sources = [str(h.get("source") or "") for h in hits]
            evidence = [str(e) for e in (q.get("evidence") or [])]
            recall = (1.0 if set(sources) & set(evidence)
                      else 0.0) if evidence else None
            context = "\n\n".join(
                (str(h.get("text") or "")[:2000]) for h in hits)
            answer = answer_fn(q["question"], context) if answer_fn else ""
            f1 = token_f1(answer, q["answer"]) if answer_fn else None
            exact = exact_match(answer, q["answer"]) if answer_fn else None
            judged = (judge_fn(q["question"], q["answer"], answer)
                      if (judge_fn and answer_fn) else None)
            rows.append({
                "case": case["id"], "id": q["id"], "type": q.get("type"),
                "question": q["question"], "answer": q["answer"],
                "prediction": answer, "hits": len(hits),
                "sources": sources[:k], "evidence": evidence,
                "recall": recall, "f1": f1, "exact": exact,
                "judged": judged,
                "tokens": estimate_tokens(context) + estimate_tokens(answer),
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            })
    types = sorted({r["type"] for r in rows if r.get("type")})
    by_type = {t: _summary([r for r in rows if r["type"] == t]) for t in types}
    return {"owner": owner, "config": {"k": k, "deep": bool(deep),
                                       "graph": bool(graph), "hops": hops,
                                       "rerank": bool(rerank),
                                       "answer": bool(answer_fn),
                                       "judge": bool(judge_fn)},
            "summary": _summary(rows), "by_type": by_type, "rows": rows}


def report_markdown(result):
    s = result["summary"]
    cfg = {"k": 4, "deep": False, "graph": False, "hops": 1,
           "rerank": False, "answer": False, "judge": False}
    cfg.update(result.get("config") or {})
    lines = [
        "# Memory evaluation",
        "",
        f"Config: k={cfg['k']} · deep={cfg['deep']} · graph={cfg['graph']} · "
        f"hops={cfg['hops']} · rerank={cfg['rerank']} · "
        f"answer={cfg['answer']} · judge={cfg['judge']}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Questions | {s['n']} |",
        f"| Recall@{cfg['k']} | {_pct(s['recall_at_k'])} |",
        f"| Token F1 | {_pct(s['f1'])} |",
        f"| Exact match | {_pct(s['exact'])} |",
        f"| Model judge | {_pct(s['judged'])} |",
        f"| Est. tokens | {s['tokens']} |",
        f"| Mean latency | {_ms(s['latency_ms'])} |",
    ]
    if result.get("by_type"):
        lines += ["", "## By type", "", "| Type | n | Recall | F1 |", "|---|---|---|---|"]
        for name, sub in result["by_type"].items():
            lines.append(f"| {name} | {sub['n']} | {_pct(sub['recall_at_k'])} "
                         f"| {_pct(sub['f1'])} |")
    return "\n".join(lines) + "\n"


def _pct(v):
    return "—" if v is None else f"{100 * float(v):.1f}%"


def _ms(v):
    return "—" if v is None else f"{float(v):.1f} ms"
