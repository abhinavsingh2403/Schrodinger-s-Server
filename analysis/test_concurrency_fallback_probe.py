"""Synthetic durations straddle the deadline and test the inclusive percentile rank."""
from analysis.concurrency_fallback_probe import summarize


def test_summary():
    assert summarize([15, 20, 25], 20) == dict(p50_ms=20, p95_ms=25, max_ms=25, over_deadline=1)
