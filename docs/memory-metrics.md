# Memory effectiveness metrics

Judge the brain on four dimensions: **relevance**, **efficiency**,
**accuracy**, and **reliability**. The formal eval scorecard measures quality
against a fixed dataset; live telemetry measures whether real tool calls are
succeeding and how long they take.

## Formal eval scorecard

`src/memory_eval.py` computes a scorecard after every eval run.

| Dimension | Metrics |
|---|---|
| Relevance | Recall@k, Precision@k, MRR, nDCG@k, hit rate |
| Accuracy | Token F1, exact match, optional model judge, answer rate |
| Efficiency | Retrieval mean/p50/p95, answer mean/p95, total p95, context/answer tokens, tokens per question |
| Reliability | Write stored/duplicate/gated/error, write success, retrieval success, answer success, judge success, row errors |

### Scoring

Dimension scores are 0–1. The default composite is explicit and directional:

| Dimension | Weight |
|---|---:|
| Relevance | 35% |
| Accuracy | 35% |
| Efficiency | 15% |
| Reliability | 15% |

- **Relevance** = weighted recall, nDCG, precision, and MRR.
- **Accuracy** = model judge if available, otherwise token F1, otherwise exact match.
- **Efficiency** = half p95-latency score, half tokens-per-question score.
- **Reliability** = write/recall/answer/judge success rates.
- **Overall** = weighted mean × 100.

Default budgets are **p95 ≤ 2500 ms** and **≤ 3000 tokens/question**. Override
them with `FARM_EVAL_LATENCY_BUDGET_MS` and `FARM_EVAL_TOKEN_BUDGET`.

### Run it

```bash
.venv/bin/python scripts/memory_eval.py \
  --dataset longmemeval --path data/longmemeval_s_cleaned.json \
  --limit 20 --questions 100 --k 8 --deep --graph --rerank \
  --out config/evals/lme.json
```

The Markdown report contains the scorecard, relevance/accuracy/efficiency/
reliability tables, and a by-type breakdown. The JSON result contains the raw
rows, summary, scorecard weights, and budgets.

Only compare runs with the same dataset, judge, model, and haystack. Do not
compare these numbers directly to vendor results.

## Live reliability telemetry

The save and recall tools record process-local counters and latency samples:

```http
GET /api/assistant/brain/metrics
```

The same snapshot is included under `metrics` in `GET /api/assistant/brain`.

Tracked fields:

| Area | Fields |
|---|---|
| Writes | attempts, ok, denied, errors, success rate, denial rate, mean/p50/p95 max latency |
| Recalls | attempts, ok, empty, denied, errors, success rate, hit rate, average hits, mean/p50/p95 max latency |
| Extraction | attempts, ok, skipped, errors, facts written, success rate, latency |
| Reliability | mean of available write success, recall success, recall hit rate, extraction success |

Telemetry contains **no memory text, queries, or record IDs**. It is scoped by
owner and resets when the process restarts. Use the formal eval for durable,
reproducible relevance and accuracy measurements.

## Implementation

- `src/memory_eval.py` — scorecard, relevance/rank metrics, latency and write reliability
- `src/farm_addons/memory_metrics.py` — live save/recall/extract telemetry
- `scripts/memory_eval.py` — CLI runner and report output
- `tests/test_memory_eval.py`
- `tests/test_memory_metrics.py`
