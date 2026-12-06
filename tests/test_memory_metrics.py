"""Live memory telemetry: save/recall outcome and latency aggregation."""
from farm_addons import memory_metrics as mm


def test_snapshot_counts_and_latency():
    mm.reset()
    mm.record_write("o", ok=True, ms=10)
    mm.record_write("o", ok=False, error=True, ms=20)
    mm.record_write("o", ok=False, denied=True)
    mm.record_recall("o", hits=0, ms=5)
    mm.record_recall("o", hits=3, ms=15)
    mm.record_recall("o", ok=False, error=True, ms=25)
    mm.record_extract("o", ok=True, facts=2, ms=50)

    snap = mm.snapshot("o")
    writes = snap["writes"]
    recalls = snap["recalls"]
    assert writes["attempts"] == 3
    assert writes["ok"] == 1
    assert writes["errors"] == 1
    assert writes["denied"] == 1
    assert writes["success_rate"] == 0.5
    assert writes["latency_ms"]["p50"] == 10.0
    assert recalls["attempts"] == 3
    assert recalls["ok"] == 2
    assert recalls["empty"] == 1
    assert recalls["errors"] == 1
    assert recalls["hit_rate"] == 0.5
    assert recalls["avg_hits"] == 1.5
    assert recalls["latency_ms"]["p95"] == 25.0
    assert snap["extract"]["facts"] == 2
    assert snap["reliability"] is not None


def test_snapshot_is_owner_scoped():
    mm.reset()
    mm.record_write("a", ok=True, ms=1)
    mm.record_write("b", ok=False, error=True, ms=2)
    assert mm.snapshot("a")["writes"]["ok"] == 1
    assert mm.snapshot("b")["writes"]["errors"] == 1
