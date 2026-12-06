# Memory evaluations — LongMemEval, LoCoMo, and your own episodes

The brain is measured by `src/memory_eval.py` + `scripts/memory_eval.py`.
See `docs/memory-metrics.md` for the relevance/accuracy/efficiency/reliability
scorecard and live telemetry. It
ingests a real dataset into a **throw-away eval owner** using the production
write/recall paths, then reports retrieval recall and QA quality. Datasets are
not vendored; download them locally.

## Datasets

| Set | Source | Notes |
|---|---|---|
| LongMemEval | https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned | 500 questions; `_s` ~115k tokens, `_m` ~500 sessions, `_oracle` evidence only |
| LoCoMo | https://github.com/snap-research/locomo (`data/locomo10.json`) | 10 conversations; sessions + QA with `dia_id` evidence |
| Generic | your own JSON/JSONL | `{cases:[{id,episodes,questions}]}` |

LongMemEval fields used: `question_id`, `question_type`, `question`, `answer`,
`question_date`, `haystack_session_ids`, `haystack_dates`,
`haystack_sessions` (turns with `role`/`content`), `answer_session_ids`.
LoCoMo fields used: `sample_id`, `conversation.session_<n>` /
`session_<n>_date_time`, turns with `speaker`/`dia_id`/`text`, and `qa[]`
(`question`, `answer`, `evidence`, `category`).

## Metrics

- **Recall@k** — session-level for LongMemEval (any retrieved episode whose
  `source` is in `answer_session_ids`); evidence-id level for LoCoMo
  (`dia_id`). `—` when the dataset has no evidence for a question.
- **Token F1 / exact match** — SQuAD-style normalization; only when answering.
- **Model judge** (optional) — asks the configured farm model for YES/NO.
- **Tokens / latency** — estimated context + answer tokens, per-question ms.

LongMemEval's official judge is GPT-4o; LoCoMo reports F1. **Vendor numbers
are not directly comparable to these runs** unless the dataset, judge, model,
and haystack match. Always report the config; use the same judge for the same
dataset.

## Commands

```bash
# retrieval only (no model; cheap; use this for ablations)
.venv/bin/python scripts/memory_eval.py \
  --dataset longmemeval --path data/longmemeval_s_cleaned.json \
  --limit 20 --questions 100 --k 8 --deep --graph --rerank \
  --out config/evals/lme.json

# QA with the farm model; --owner is the Assistant identity hash
.venv/bin/python scripts/memory_eval.py \
  --dataset locomo --path data/locomo10.json --limit 2 --k 8 \
  --answer model --judge model --owner "$FARM_EVAL_OWNER" \
  --out config/evals/locomo.json

# your own episodes
.venv/bin/python scripts/memory_eval.py \
  --dataset generic --path eval/my-cases.json --k 8
```

The run prints a Markdown table and writes `*.json` + `*.md` when `--out` is
given. The eval owner is fresh per run (`eval-<id>`), and every case uses an
`eval:<case>` scope, so runs never touch real memory.

## Ablations

- `--k` — retrieval budget.
- `--deep` — add Lane 2 (raw episode scan) when the index misses.
- `--graph` / `--hops` — add the temporal entity-graph lane (as-of recall).
- `--rerank` — rerank fused candidates (ONNX cross-encoder if
  `FARM_RERANK_MODEL` is set, else the lexical fallback).
- Later: `--extract` for LLM fact extraction.
- The report records `graph`, `hops`, and `rerank` in the config line.
- Keep the dataset/judge/model fixed when comparing configurations.

## Gating and CI

- Tests (`tests/test_memory_eval.py`) use tiny synthetic cases and never call a
  model or the network. They cover scorers, both dataset adapters, unique
  historical episodes, and a dry run.
- Full datasets are **opt-in** and are not committed. `--answer model` needs
  `--owner`/`FARM_EVAL_OWNER` for a key with a chat model.

## Caveats

- LongMemEval is a chat-history benchmark; this brain is tool-driven. Ingestion
  maps each turn to an episode; recall quality depends on chunking/timestamps.
- Temporal questions benefit from the planned `as_of` graph; today they rely on
  episode timestamps and recency weighting.
- Eval answers are only as good as the answering model; the judge adds another
  model. Store raw predictions (the JSON report) so results are auditable.
