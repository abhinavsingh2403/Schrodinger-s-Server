"""Baseline diagnosis regression tests on unmodified DEFAULT policy."""
from __future__ import annotations

from pathlib import Path

from analysis.baseline_diagnosis import run_baseline_diagnosis
from gatekeeper.decision_api import DecisionEngine


def test_default_s2_login_rule_consumes_budget_before_s3_ml(tmp_path: Path) -> None:
    """Demonstrate that in DEFAULT mode, R1_login_success (0.70 == tau_v2.S2) spends budget at S2 before S3 ML."""
    db_path = tmp_path / "baseline_diag.db"
    engine = DecisionEngine(db_path=db_path, salt=b"diag-salt")

    assert engine.policy_profile == "DEFAULT"
    assert engine.policy.get_threshold_t2("S2") == 0.70

    # First 9 sessions fill denominator so session #10 unlocks floor(0.10 * 10) = 1 slot.
    for i in range(9):
        res_s1 = engine.decide(f"sess_{i}", source_ip=f"192.0.2.{i + 1}", stage="S1", features={}, provenance="SYNTHETIC")
        assert res_s1["tier"] == "T1"

    # Session 10 authenticates at S2: R1_login_success scores 0.70 >= 0.70 and takes the sole T2 slot.
    res_s2 = engine.decide(
        "sess_9",
        source_ip="192.0.2.10",
        stage="S2",
        features={"cnt_login_success": 1, "cnt_login_failed": 0},
        current_tier="T1",
        provenance="SYNTHETIC",
    )
    assert res_s2["score_source"] == "rule_r1_login_success"
    assert res_s2["score"] == 0.70
    assert res_s2["threshold_applied"] == 0.70
    assert res_s2["tier"] == "T2"

    # Session 11 reaches S3 with a high-scoring ML feature vector, but the budget slot was already spent at S2.
    high_ml_feats = {
        "cnt_session_connect": 1,
        "cnt_client_version": 0,
        "cnt_client_kex": 1,
        "cnt_client_fingerprint": 0,
        "cnt_login_failed": 0,
        "cnt_login_success": 1,
        "cnt_client_size": 1,
        "cnt_client_var": 0,
        "cnt_session_params": 10,
    }
    res_s3 = engine.decide(
        "sess_10",
        source_ip="192.0.2.11",
        stage="S3",
        features=high_ml_feats,
        current_tier="T1",
        provenance="SYNTHETIC",
    )
    assert res_s3["score_source"] == "ml_model_s3"
    assert res_s3["score"] > res_s3["threshold_applied"]
    assert res_s3["tier"] == "T1"
    assert res_s3["budget"]["blocked"] is True


def test_offline_baseline_experiment_metrics_valid(tmp_path: Path) -> None:
    """Verify deterministic offline baseline diagnosis produces real non-hardcoded counts."""
    report = run_baseline_diagnosis(n_sessions=120, db_path=tmp_path / "exp.db")
    assert report["total_unique_sessions"] >= 100
    assert report["total_available_upgrade_slots"] == 12
    assert report["upgrades_triggered_at_s2"] > 0
    assert report["upgrades_triggered_at_s3"] == 0
    assert report["ml_recommendations"] > 0
    assert report["budget_blocked_recommendations"] > 0
    assert report["final_t1_sessions"] + report["final_t2_sessions"] == report["total_unique_sessions"]
