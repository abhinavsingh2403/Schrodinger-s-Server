"""Tests for Explainable AI decision records, LR log-odds attributions, and SQLite persistence."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3

from analysis.exp0_rules import PurePythonLogisticRegression
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.decision_explainer import compute_lr_feature_contributions
from gatekeeper.features import STAGE_ALLOWED_FEATURES
from gatekeeper.hybrid_engine import inspect_v4_shadow_compatibility


def test_lr_feature_contributions_match_model_math(tmp_path: Path) -> None:
    model_path = Path(__file__).resolve().parents[1] / "models" / "model_s3.json"
    model, meta = PurePythonLogisticRegression.load_json(model_path)

    feats = {
        "cnt_session_connect": 1,
        "cnt_client_version": 0,
        "cnt_client_kex": 1,
        "cnt_client_fingerprint": 0,
        "cnt_login_failed": 2,
        "cnt_login_success": 1,
        "cnt_client_size": 1,
        "cnt_client_var": 0,
        "cnt_session_params": 10,
    }
    vec = [float(feats[name]) for name in STAGE_ALLOWED_FEATURES["S3"]]
    expected_prob = model.predict_proba_single(vec)

    contrib = compute_lr_feature_contributions(model, STAGE_ALLOWED_FEATURES["S3"], vec)
    assert contrib is not None
    assert contrib["model_family"] == "LogisticRegression"
    assert abs(contrib["predicted_probability"] - expected_prob) < 1e-6

    total_linear = contrib["bias"] + sum(item["contribution"] for item in contrib["contributions"])
    assert abs(total_linear - contrib["linear_score"]) < 1e-4

    # Reconstruct raw probability directly from unrounded log-odds identity.
    clipped = max(-20.0, min(20.0, total_linear))
    reconstructed_prob = 1.0 / (1.0 + math.exp(-clipped))
    assert abs(reconstructed_prob - expected_prob) < 1e-4
    assert "not causal" in contrib["note"].lower()
    assert len(contrib["top_features"]) == 5


def test_decision_explanation_stored_and_returned_without_secrets(tmp_path: Path) -> None:
    db_path = tmp_path / "expl.db"
    engine = DecisionEngine(db_path=db_path, decision_mode="HYBRID", salt=b"expl-salt")
    for i in range(9):
        engine.decide(f"seed_{i}", source_ip=f"198.51.10.{i + 1}", stage="S1", provenance="SYNTHETIC")

    res = engine.decide(
        session_id="sess_expl_01",
        source_ip="203.0.113.77",
        stage="S3",
        features={
            "cnt_session_connect": 1,
            "cnt_client_version": 0,
            "cnt_client_kex": 1,
            "cnt_client_fingerprint": 0,
            "cnt_login_failed": 0,
            "cnt_login_success": 1,
            "cnt_client_size": 0,
            "cnt_client_var": 0,
            "cnt_session_params": 5,
        },
        provenance="SYNTHETIC",
    )
    expl = res["explanation"]
    assert expl["session_id"] == "sess_expl_01"
    assert expl["visitor_id"].startswith("vis_")
    assert "203.0.113.77" not in json.dumps(expl)
    assert expl["decision_mode"] == "HYBRID"
    assert expl["final_tier"] == "T2"
    assert "ML_ABOVE_THRESHOLD" in expl["reason_codes"]
    assert expl["ml_influence_status"] == "ML_UPGRADE_TRIGGERED"
    assert expl["feature_contributions"] is not None

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT e.decision_mode, e.final_tier, e.ml_influence_status, e.reason_codes_json, e.feature_contributions_json "
            "FROM decision_explanations e JOIN decision_log d ON d.id = e.decision_id "
            "WHERE d.session_id = ?",
            ("sess_expl_01",),
        ).fetchone()
    assert row is not None
    assert row[0] == "HYBRID"
    assert row[1] == "T2"
    assert row[2] == "ML_UPGRADE_TRIGGERED"
    assert "ML_ABOVE_THRESHOLD" in json.loads(row[3])
    assert json.loads(row[4])["predicted_probability"] == expl["feature_contributions"]["predicted_probability"]


def test_v4_shadow_compatibility_report_stays_non_invasive() -> None:
    report = inspect_v4_shadow_compatibility()
    assert report["compatible_live"] is False
    assert report["shadow_only"] is True
    assert report["expected_feature_count"] == 34
    assert report["runtime_s3_feature_count"] == 9
    assert len(report["missing_runtime_features"]) > 0
