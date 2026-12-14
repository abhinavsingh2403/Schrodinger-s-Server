"""Tests for automated hybrid evaluation pipeline and counterfactual influence suite."""
from __future__ import annotations

import json
from pathlib import Path

from analysis.evaluate_hybrid import run_hybrid_evaluation


def test_evaluate_hybrid_generates_artifacts_without_mutation(tmp_path: Path) -> None:
    out_dir = tmp_path / "hybrid_results"
    # Run synthetic-only evaluation fast (skipping 100k parquet scan in unit test when disabled)
    summary = run_hybrid_evaluation(
        output_dir=out_dir,
        n_synthetic_sessions=100,
        include_heldout_parquet=False,
    )

    expected_files = [
        "baseline.json",
        "policy_comparison.json",
        "ml_influence.json",
        "latency.json",
        "confusion_matrix.json",
        "EVALUATION_REPORT.md",
        "model_comparison.png",
        "precision_recall_curve.png",
        "budget_vs_recall.png",
        "latency_comparison.png",
        "ml_influence_comparison.png",
        "tier_distribution.png",
    ]
    for name in expected_files:
        target = out_dir / name
        assert target.is_file(), f"Missing output {target}"
        assert target.stat().st_size > 0

    comparison = json.loads((out_dir / "policy_comparison.json").read_text(encoding="utf-8"))
    modes = comparison["operational_replay"]["modes"]
    assert set(modes.keys()) == {"DEFAULT", "RULE_ONLY", "ML_ONLY", "HYBRID"}
    assert modes["DEFAULT"]["upgrades_by_stage"]["S2"] > 0
    assert modes["HYBRID"]["upgrades_by_stage"]["S2"] == 0
    assert modes["HYBRID"]["upgrades_by_stage"]["S3"] > 0
    assert modes["RULE_ONLY"]["ml_influence"]["ml_triggered_upgrades"] == 0

    # When heldout parquet evaluation is omitted/unavailable, status must explicitly be NOT RUN.
    assert comparison["heldout_historical"]["status"] == "NOT RUN"
    assert comparison["event_prefix_live_boundary"]["status"] == "NOT RUN"
