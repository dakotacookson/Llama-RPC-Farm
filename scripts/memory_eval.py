#!/usr/bin/env python3
"""Run the formal memory evaluation harness.

Dataset files are not vendored. LongMemEval:
  https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned
LoCoMo:
  https://github.com/snap-research/locomo (data/locomo10.json)

Examples:
  python scripts/memory_eval.py --dataset longmemeval --path data/longmemeval_s_cleaned.json \
    --limit 20 --questions 100 --k 8 --deep --out config/evals/lme.json
  python scripts/memory_eval.py --dataset locomo --path data/locomo10.json \
    --limit 2 --k 8 --answer model --judge model --owner "$FARM_EVAL_OWNER" \
    --out config/evals/locomo.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import memory_eval  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Evaluate the Harness memory brain")
    ap.add_argument("--dataset", required=True,
                    choices=["longmemeval", "locomo", "generic"])
    ap.add_argument("--path", required=True, help="dataset JSON/JSONL path")
    ap.add_argument("--limit", type=int, default=0,
                    help="max cases/samples (0 = all)")
    ap.add_argument("--questions", type=int, default=0,
                    help="max questions overall (0 = all)")
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--deep", action="store_true",
                    help="also scan raw episodes when the index misses")
    ap.add_argument("--graph", action="store_true",
                    help="add the temporal entity-graph lane (as-of recall)")
    ap.add_argument("--hops", type=int, default=1,
                    help="graph expansion hops (default 1)")
    ap.add_argument("--rerank", action="store_true",
                    help="rerank fused candidates (ONNX if installed, else lexical)")
    ap.add_argument("--answer", choices=["none", "model"], default="none",
                    help="retrieval-only, or answer with the farm model")
    ap.add_argument("--judge", choices=["f1", "model"], default="f1")
    ap.add_argument("--owner", default=os.environ.get("FARM_EVAL_OWNER", ""),
                    help="Assistant owner hash for model answer/judge")
    ap.add_argument("--out", default="", help="write JSON + Markdown report")
    args = ap.parse_args()

    try:
        cases = memory_eval.load_dataset(
            args.dataset, args.path,
            limit=args.limit or None,
            max_questions=args.questions or None)
    except FileNotFoundError:
        raise SystemExit(
            f"dataset not found: {args.path}\n"
            "LongMemEval: https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned\n"
            "LoCoMo: https://github.com/snap-research/locomo (data/locomo10.json)")
    except json.JSONDecodeError as e:
        raise SystemExit(f"could not parse {args.path}: {e}")
    if not cases:
        raise SystemExit("no cases loaded (check --dataset/--path)")

    answer_fn = judge_fn = None
    if args.answer == "model":
        if not args.owner:
            raise SystemExit("--answer model needs --owner or FARM_EVAL_OWNER")
        answer_fn = lambda q, ctx: memory_eval.answer_with_model(  # noqa: E731
            args.owner, q, ctx)
    if args.judge == "model":
        if not args.owner:
            raise SystemExit("--judge model needs --owner or FARM_EVAL_OWNER")
        judge_fn = lambda q, gold, pred: memory_eval.judge_with_model(  # noqa: E731
            args.owner, q, gold, pred)

    result = memory_eval.run_eval(
        cases, k=args.k, deep=args.deep, answer_fn=answer_fn,
        judge_fn=judge_fn, graph=args.graph, hops=args.hops,
        rerank=args.rerank)
    markdown = memory_eval.report_markdown(result)
    print(markdown)

    if args.out:
        out = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        md_path = os.path.splitext(out)[0] + ".md"
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(markdown)
        print(f"wrote {out}\nwrote {md_path}")


if __name__ == "__main__":
    main()
