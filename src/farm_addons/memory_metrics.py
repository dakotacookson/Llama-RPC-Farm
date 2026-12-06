"""Live reliability telemetry for Harness memory tools.

Counts, latency samples, and outcome rates only. No memory text, queries, or
record ids are stored. Metrics are process-local and reset on restart; the
formal eval harness supplies relevance and answer-accuracy measurements.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque

MAX_SAMPLES = 500
_STARTED = time.time()
_LOCK = threading.RLock()
_BUCKETS: dict[str, dict] = {}


def _bucket(owner) -> dict:
    key = str(owner or "_global")
    bucket = _BUCKETS.get(key)
    if bucket is None:
        bucket = {
            "write_attempts": 0,
            "write_ok": 0,
            "write_denied": 0,
            "write_errors": 0,
            "write_ms": deque(maxlen=MAX_SAMPLES),
            "recall_attempts": 0,
            "recall_ok": 0,
            "recall_empty": 0,
            "recall_denied": 0,
            "recall_errors": 0,
            "recall_hits": 0,
            "recall_ms": deque(maxlen=MAX_SAMPLES),
            "extract_attempts": 0,
            "extract_ok": 0,
            "extract_skipped": 0,
            "extract_errors": 0,
            "extract_facts": 0,
            "extract_ms": deque(maxlen=MAX_SAMPLES),
        }
        _BUCKETS[key] = bucket
    return bucket


def record_write(owner, *, ok: bool, ms: float = 0.0,
                 denied: bool = False, error: bool = False) -> None:
    with _LOCK:
        bucket = _bucket(owner)
        bucket["write_attempts"] += 1
        if denied:
            bucket["write_denied"] += 1
            return
        if error or not ok:
            bucket["write_errors"] += 1
        else:
            bucket["write_ok"] += 1
        bucket["write_ms"].append(max(0.0, float(ms or 0.0)))


def record_recall(owner, *, hits: int = 0, ms: float = 0.0,
                   ok: bool = True, denied: bool = False,
                   error: bool = False) -> None:
    with _LOCK:
        bucket = _bucket(owner)
        bucket["recall_attempts"] += 1
        if denied:
            bucket["recall_denied"] += 1
            return
        if error or not ok:
            bucket["recall_errors"] += 1
        else:
            bucket["recall_ok"] += 1
            count = max(0, int(hits or 0))
            bucket["recall_hits"] += count
            if count == 0:
                bucket["recall_empty"] += 1
        bucket["recall_ms"].append(max(0.0, float(ms or 0.0)))


def record_extract(owner, *, ok: bool, facts: int = 0, ms: float = 0.0,
                    skipped: bool = False, error: bool = False) -> None:
    with _LOCK:
        bucket = _bucket(owner)
        bucket["extract_attempts"] += 1
        if skipped:
            bucket["extract_skipped"] += 1
        elif error or not ok:
            bucket["extract_errors"] += 1
        else:
            bucket["extract_ok"] += 1
            bucket["extract_facts"] += max(0, int(facts or 0))
        bucket["extract_ms"].append(max(0.0, float(ms or 0.0)))


def _pct(values, quantile: float):
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    index = min(len(ordered) - 1,
                max(0, int(math.ceil(quantile * len(ordered))) - 1))
    return round(ordered[index], 2)


def _avg(values):
    values = [float(v) for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def _rate(ok, total):
    return round(float(ok) / total, 4) if total else None


def _latency(values):
    return {
        "mean": _avg(values),
        "p50": _pct(values, 0.50),
        "p95": _pct(values, 0.95),
        "max": round(max(values), 2) if values else None,
        "samples": len(values),
    }


def snapshot(owner) -> dict:
    with _LOCK:
        bucket = _bucket(owner)
        write_operational = (bucket["write_ok"] + bucket["write_errors"])
        recall_operational = (bucket["recall_ok"] + bucket["recall_errors"])
        extract_operational = (bucket["extract_ok"] + bucket["extract_errors"])
        write_success = _rate(bucket["write_ok"], write_operational)
        recall_success = _rate(bucket["recall_ok"], recall_operational)
        hit_rate = _rate(bucket["recall_ok"] - bucket["recall_empty"],
                         bucket["recall_ok"])
        extract_success = _rate(bucket["extract_ok"], extract_operational)
        reliability_parts = [v for v in (write_success, recall_success,
                                         hit_rate, extract_success)
                             if v is not None]
        reliability = (round(sum(reliability_parts) / len(reliability_parts), 4)
                       if reliability_parts else None)
        return {
            "owner": str(owner or ""),
            "since": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                   time.gmtime(_STARTED)),
            "writes": {
                "attempts": bucket["write_attempts"],
                "ok": bucket["write_ok"],
                "denied": bucket["write_denied"],
                "errors": bucket["write_errors"],
                "success_rate": write_success,
                "denial_rate": _rate(bucket["write_denied"],
                                      bucket["write_attempts"]),
                "latency_ms": _latency(bucket["write_ms"]),
            },
            "recalls": {
                "attempts": bucket["recall_attempts"],
                "ok": bucket["recall_ok"],
                "empty": bucket["recall_empty"],
                "denied": bucket["recall_denied"],
                "errors": bucket["recall_errors"],
                "success_rate": recall_success,
                "hit_rate": hit_rate,
                "denial_rate": _rate(bucket["recall_denied"],
                                      bucket["recall_attempts"]),
                "avg_hits": _rate(bucket["recall_hits"],
                                   bucket["recall_ok"]),
                "latency_ms": _latency(bucket["recall_ms"]),
            },
            "extract": {
                "attempts": bucket["extract_attempts"],
                "ok": bucket["extract_ok"],
                "skipped": bucket["extract_skipped"],
                "errors": bucket["extract_errors"],
                "facts": bucket["extract_facts"],
                "success_rate": extract_success,
                "latency_ms": _latency(bucket["extract_ms"]),
            },
            "reliability": reliability,
        }


def reset(owner=None) -> None:
    with _LOCK:
        if owner is None:
            _BUCKETS.clear()
        else:
            _BUCKETS.pop(str(owner or "_global"), None)
