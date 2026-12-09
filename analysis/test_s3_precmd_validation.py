"""Regression and integrity tests for Sprint 14 independent validation (analysis/s3_precmd_validation.py)."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import numpy as np
import pytest

from analysis.s3_precmd_validation import (
    EXPECTED_ORIGINAL_MODEL_SHA256,
    REPO_ROOT,
    apply_fitted_calibrators_to_test,
    assess_prospective_readiness,
    audit_probability_calibration,
    audit_ranking_and_ties,
    cluster_bootstrap_metrics,
    compute_independent_pr_auc,
    evaluate_client_family_subgroups,
    fit_leakfree_calibrators,
    fit_logistic_recalibration,
    paired_cluster_bootstrap_delta,
    run_feature_ablations,
    verify_frozen_artifacts,
)
from gatekeeper.decision_api import DecisionEngine, S3_SNAPSHOT_SCHEMA_VERSION
from gatekeeper.features import S3_PRECMD_FEATURES, STAGE_ALLOWED_FEATURES


def test_fixed_budget_ranking_and_ceiling_enforcement() -> None:
    scores = [0.9, 0.85, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05]
    labels = [1, 1, 0, 1, 0, 0, 1, 0, 0, 0]
    audit = audit_ranking_and_ties(scores, labels, budgets=(0.10, 0.20, 0.50))
    assert audit["unique_scores"] == 10
    assert audit["budgets"]["10%"]["k_limit"] == 1
    assert audit["budgets"]["10%"]["regimes"]["fractional_expected"]["selected_sessions"] == 1
    assert audit["budgets"]["20%"]["k_limit"] == 2
    assert audit["budgets"]["20%"]["regimes"]["fractional_expected"]["recall"] == 0.5
    assert audit["budgets"]["50%"]["k_limit"] == 5
    for b_info in audit["budgets"].values():
        assert b_info["budget_respected"] is True
        assert b_info["matches_repo_metrics_at_budget"] is True


def test_tied_score_boundary_and_optimistic_pessimistic_bounds() -> None:
    # 20 items: 1 strictly above (pos), 10 tied at 0.50 (4 pos, 6 neg), 9 below (0 pos).
    # At 20% budget, k=4: 1 above + 3 slots from the 10-session tie group.
    scores = [0.9] + [0.5] * 10 + [0.1] * 9
    labels = [1] + [1, 1, 1, 1, 0, 0, 0, 0, 0, 0] + [0] * 9
    skeys = [f"sess_{i:02d}" for i in range(20)]
    audit = audit_ranking_and_ties(scores, labels, session_keys=skeys, budgets=(0.20,))
    b20 = audit["budgets"]["20%"]
    bb = b20["boundary_bin"]
    assert bb["score"] == 0.5
    assert bb["count"] == 10
    assert bb["slots_needed"] == 3
    assert bb["exceeds_remaining_budget"] is True
    regs = b20["regimes"]
    # Fractional: 1 + 4*(3/10) = 2.2 => recall = 2.2/5 = 0.44
    assert abs(regs["fractional_expected"]["tp"] - 2.2) < 1e-4
    # Optimistic: 1 + min(3, 4) = 4 => recall = 0.80
    assert regs["optimistic_bound"]["tp"] == 4.0
    # Pessimistic: 1 + max(0, 3 - 6) = 1 => recall = 0.20
    assert regs["pessimistic_bound"]["tp"] == 1.0
    for rname, rvals in regs.items():
        assert rvals["selected_sessions"] <= b20["k_limit"]
        assert regs["pessimistic_bound"]["tp"] <= rvals["tp"] <= regs["optimistic_bound"]["tp"], rname


def test_deterministic_tie_breaking_invariant_to_row_permutation() -> None:
    rng = np.random.default_rng(7)
    scores = [0.9, 0.9] + [0.4] * 12 + [0.1] * 6
    labels = [1, 0] + [1, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 0] + [0] * 6
    skeys = [f"k_{i:03d}" for i in range(20)]

    a1 = audit_ranking_and_ties(scores, labels, session_keys=skeys, budgets=(0.25,))
    perm = rng.permutation(20)
    a2 = audit_ranking_and_ties(
        [scores[i] for i in perm],
        [labels[i] for i in perm],
        session_keys=[skeys[i] for i in perm],
        budgets=(0.25,),
    )
    assert (
        a1["budgets"]["25%"]["regimes"]["deterministic_session_key_order"]
        == a2["budgets"]["25%"]["regimes"]["deterministic_session_key_order"]
    )
    pr_a = compute_independent_pr_auc(scores, labels, session_keys=skeys)
    assert pr_a["abs_diff_repo_vs_grouped_step"] < 1e-12


def test_client_family_subgroup_metrics_and_single_class_handling() -> None:
    idx_open = S3_PRECMD_FEATURES.index("s1_is_openssh")
    idx_lib = S3_PRECMD_FEATURES.index("s1_is_libssh")
    idx_para = S3_PRECMD_FEATURES.index("s1_is_paramiko")
    idx_go = S3_PRECMD_FEATURES.index("s1_is_go")

    n = 50
    X = np.zeros((n, len(S3_PRECMD_FEATURES)), dtype=np.float64)
    y = np.zeros(n, dtype=np.int64)
    scores = np.linspace(0.05, 0.95, n)
    visitors = [f"v_{i % 15}" for i in range(n)]

    # 20 Go, 15 libssh, 5 OpenSSH, 5 Paramiko (all neg), 5 Unknown
    for i in range(20):
        X[i, idx_go] = 1.0
        y[i] = 1 if i >= 15 else 0
    for i in range(20, 35):
        X[i, idx_lib] = 1.0
        y[i] = 1 if i >= 26 else 0
    for i in range(35, 40):
        X[i, idx_open] = 1.0
        y[i] = 1 if i >= 38 else 0
    for i in range(40, 45):
        X[i, idx_para] = 1.0
        y[i] = 0
    for i in range(45, 50):
        y[i] = 1 if i == 49 else 0

    res = evaluate_client_family_subgroups(X, y, scores, visitors, budget=0.10, n_boot=100, seed=11)
    assert res["multi_family_row_count"] == 0
    subs = res["subgroups"]
    assert sum(subs[f]["n_sessions"] for f in ["Go", "libssh", "OpenSSH", "Paramiko", "Unknown"]) == n
    assert subs["Paramiko"]["within_family_ranking"]["pr_auc"] is None
    assert subs["Paramiko"]["within_family_ranking"]["reason"] == "single_class_subgroup"
    assert subs["Go"]["within_family_ranking"]["pr_auc"] is not None
    # Global top-10% selected budget = ceil(0.10 * 50) = 5.0
    total_global_sel = sum(subs[f]["global_top10_impact"]["expected_selected"] for f in ["Go", "libssh", "OpenSSH", "Paramiko", "Unknown"])
    assert abs(total_global_sel - 5.0) < 1e-3


def test_feature_ablation_zeroes_dropped_feature_importance() -> None:
    rng = np.random.default_rng(42)
    n_tr, n_va, n_te = 200, 80, 80
    X_tr = rng.integers(0, 5, size=(n_tr, len(S3_PRECMD_FEATURES))).astype(np.float64)
    X_va = rng.integers(0, 5, size=(n_va, len(S3_PRECMD_FEATURES))).astype(np.float64)
    X_te = rng.integers(0, 5, size=(n_te, len(S3_PRECMD_FEATURES))).astype(np.float64)

    i_fail = S3_PRECMD_FEATURES.index("s2_failed_logins")
    i_lib = S3_PRECMD_FEATURES.index("s1_is_libssh")
    y_tr = ((X_tr[:, i_fail] >= 3) | (X_tr[:, i_lib] >= 3)).astype(np.int64)
    y_va = ((X_va[:, i_fail] >= 3) | (X_va[:, i_lib] >= 3)).astype(np.int64)
    y_te = ((X_te[:, i_fail] >= 3) | (X_te[:, i_lib] >= 3)).astype(np.int64)

    from analysis.s3_precmd_candidates import NumpyGradientBoostingClassifier
    full = NumpyGradientBoostingClassifier(n_estimators=5, max_depth=2, min_samples_leaf=5, seed=42).fit(X_tr, y_tr)
    res = run_feature_ablations(
        X_tr, y_tr, X_va, y_va, X_te, y_te,
        frozen_model=full,
        hyperparameters={"n_estimators": 5, "learning_rate": 0.1, "max_depth": 2, "min_samples_leaf": 5, "l2_regularization": 5.0},
        seed=42,
    )
    ab_noclient = res["ablations"]["Ablation_no_client_family"]
    for dropped in ["s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go"]:
        assert ab_noclient["feature_importances"][dropped] == 0.0
    ab_beh = res["ablations"]["Ablation_behavioral_only"]
    assert set(ab_beh["kept_features"]) == {"s2_failed_logins", "pre_pty"}
    assert ab_beh["feature_importances"]["s1_ver_len"] == 0.0


def test_calibration_metrics_and_logistic_recalibration() -> None:
    scores_val = [0.9] * 50 + [0.2] * 50
    y_val = [1] * 40 + [0] * 10 + [1] * 5 + [0] * 45
    scores_test = [0.9] * 40 + [0.2] * 40
    y_test = [1] * 12 + [0] * 28 + [1] * 2 + [0] * 38

    cal = audit_probability_calibration(
        scores_val, y_val, scores_test, y_test, train_prevalence=0.45, historical_prior=0.175
    )
    assert cal["raw_test"]["brier_score"] > cal["raw_test"]["constant_prevalence_brier"]
    assert cal["raw_test"]["mean_pred_minus_obs"] > 0.30
    assert cal["raw_test"]["ece_10bin"] > 0.30
    # Calibration intercept and slope fit cleanly on validation probabilities ~ observed odds
    params = fit_logistic_recalibration(scores_val, y_val, fit_slope=True)
    assert isinstance(params["intercept"], float)
    assert params["slope"] > 0.0


def test_no_test_label_leakage_during_calibration() -> None:
    scores_val = [0.85, 0.70, 0.40, 0.25, 0.10] * 20
    y_val = [1, 1, 0, 0, 0] * 20
    scores_test = [0.90, 0.65, 0.35, 0.15] * 15

    bundle_1 = fit_leakfree_calibrators(scores_val, y_val, train_prevalence=0.40, historical_prior=0.0855)
    out_1 = apply_fitted_calibrators_to_test(bundle_1, scores_test)

    # Repeat identically; notice fit_leakfree_calibrators and apply_fitted_calibrators_to_test accept NO y_test.
    bundle_2 = fit_leakfree_calibrators(scores_val, y_val, train_prevalence=0.40, historical_prior=0.0855)
    out_2 = apply_fitted_calibrators_to_test(bundle_2, scores_test)
    assert out_1 == out_2

    # Explicitly assert test evaluation with adversarially flipped labels uses the EXACT same predictions.
    y_true_a = [1, 0, 0, 0] * 15
    y_true_b = [1 - v for v in y_true_a]
    audit_a = audit_probability_calibration(scores_val, y_val, scores_test, y_true_a, train_prevalence=0.40)
    audit_b = audit_probability_calibration(scores_val, y_val, scores_test, y_true_b, train_prevalence=0.40)
    assert audit_a["leakfree_calibrator_spec"] == audit_b["leakfree_calibrator_spec"]


def test_cluster_bootstrap_and_paired_deltas_deterministic() -> None:
    rng = np.random.default_rng(123)
    visitors = [f"vis_{i}" for i in range(60) for _ in range(4)]
    scores_a = np.clip(rng.normal(0.6, 0.2, size=len(visitors)), 0.01, 0.99).tolist()
    scores_b = [0.2] * len(visitors)
    # Give high-score items higher probability of y=1 within visitor clusters
    labels = [1 if s > 0.65 else 0 for s in scores_a]

    cb1 = cluster_bootstrap_metrics(scores_a, labels, visitors, budget=0.10, n_boot=200, seed=99)
    cb2 = cluster_bootstrap_metrics(scores_a, labels, visitors, budget=0.10, n_boot=200, seed=99)
    assert cb1 == cb2
    assert cb1["n_clusters"] == 60
    assert cb1["ci95"]["pr_auc"][0] <= cb1["point"]["pr_auc"] <= cb1["ci95"]["pr_auc"][1]

    pd_res = paired_cluster_bootstrap_delta(scores_a, scores_b, labels, visitors, budget=0.10, n_boot=200, seed=99)
    assert pd_res["pr_auc"]["delta"] > 0.0
    assert pd_res["pr_auc"]["ci95_excludes_zero"] is True


def test_frozen_candidate_and_original_model_integrity() -> None:
    info = verify_frozen_artifacts(REPO_ROOT)
    assert info["original_model_sha256"] == EXPECTED_ORIGINAL_MODEL_SHA256
    assert info["original_model_unchanged"] is True
    assert info["schema_version"] == "s3_precmd_v2"
    assert info["features"] == list(S3_PRECMD_FEATURES)
    assert info["selected_candidate_name"] == "GBDT_50t_d3_lr0.08_unbal"
    assert info["matches_gbdt_weights"] is True


def test_prospective_readiness_handles_incomplete_and_legacy_db(tmp_path: Path) -> None:
    # Fresh empty Sprint 7/12 schema DB via DecisionEngine -> not ready (0 snapshots)
    db_path = tmp_path / "prosp_test.db"
    DecisionEngine(db_path=str(db_path))

    r0 = assess_prospective_readiness(REPO_ROOT, db_path=db_path, min_required_sessions=1, min_required_positives=1)
    assert r0["ready_for_prospective_validation"] is False
    assert "zero_prospective_snapshots_collected" in r0["blockers"]

    # Insert one complete canonical snapshot (legacy + s3_precmd_v2) + one interrupted session.
    v2_feats = {**{k: 0 for k in STAGE_ALLOWED_FEATURES["S3"]}, **{k: 1 for k in S3_PRECMD_FEATURES}}
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT INTO s3_decision_snapshots (
            session_key, visitor_id, stage, snapshot_version, event_seq,
            boundary_event, ordering_guarantee, decision_timestamp, selected_tier, score,
            score_source, threshold_applied, decision_reason, policy_profile, provenance,
            identity_status, features_json, created_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "sess1", "vis1", "S3", S3_SNAPSHOT_SCHEMA_VERSION, 3,
            "cowrie.session.params", "INTERNAL_MONOTONIC_SEQ", "2026-12-09T10:00:00+00:00",
            "T2", 0.5, "ml", 0.5, "test", "DEFAULT", "LAB", "ATTRIBUTED",
            json.dumps(v2_feats), "2026-12-09T10:00:00+00:00",
        ),
    )
    conn.execute(
        """
        INSERT INTO s3_decision_snapshots (
            session_key, visitor_id, stage, snapshot_version, event_seq,
            boundary_event, ordering_guarantee, decision_timestamp, selected_tier, score,
            score_source, threshold_applied, decision_reason, policy_profile, provenance,
            identity_status, features_json, created_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "snap2_sess2", "vis2", "S3", S3_SNAPSHOT_SCHEMA_VERSION, 3,
            "cowrie.session.params", "INTERNAL_MONOTONIC_SEQ", "2026-12-09T10:01:00+00:00",
            "T1", 0.1, "ml", 0.5, "test", "DEFAULT", "LAB", "ATTRIBUTED",
            json.dumps(v2_feats), "2026-12-09T10:01:00+00:00",
        ),
    )
    conn.execute(
        """
        INSERT INTO s3_session_outcomes (
            session_key, visitor_id, value_label, tier_served, cmd_count, has_transfer, has_tcpip,
            outcome_source, s3_snapshot_status, missing_reason, outcome_status, distinct_cmd_count,
            post_s3_event_count, observation_complete, interrupted, outcome_provenance,
            outcome_event_seq, duplicate_events_ignored, identity_status, closed_at_utc, recorded_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "sess1", "vis1", 1, "T2", 6, 0, 0, "post_s3", "CAPTURED", "", "POSITIVE", 6,
            6, 1, 0, "LAB", 9, 0, "ATTRIBUTED", "2026-12-09T10:05:00+00:00", "2026-12-09T10:05:00+00:00",
        ),
    )
    conn.execute(
        """
        INSERT INTO s3_session_outcomes (
            session_key, visitor_id, value_label, tier_served, cmd_count, has_transfer, has_tcpip,
            outcome_source, s3_snapshot_status, missing_reason, outcome_status, distinct_cmd_count,
            post_s3_event_count, observation_complete, interrupted, outcome_provenance,
            outcome_event_seq, duplicate_events_ignored, identity_status, closed_at_utc, recorded_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "snap2_sess2", "vis2", None, "T1", 0, 0, 0, "post_s3", "CAPTURED", "", "INCOMPLETE", 0,
            0, 0, 1, "LAB", 4, 0, "ATTRIBUTED", "2026-12-09T10:02:00+00:00", "2026-12-09T10:02:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    r1 = assess_prospective_readiness(REPO_ROOT, db_path=db_path, min_required_sessions=1, min_required_positives=1)
    assert r1["eligible_complete_s3_precmd_v2"] == 1
    assert r1["eligible_v2_positives"] == 1
    assert r1["incomplete_or_interrupted_excluded"] == 1
    assert r1["schema_alignment"]["gatekeeper_captures_all_12_s3_precmd_v2"] is True
    # Export pipeline still flags legacy 9-feature restriction
    assert r1["ready_for_prospective_validation"] is False
    assert any("REQUIRED_S3_FEATURE_NAMES" in b for b in r1["blockers"])
