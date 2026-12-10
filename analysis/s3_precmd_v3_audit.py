"""Sprint 18 — Scientific verification and generalization audit of `s3_precmd_v3` vs frozen `s3_precmd_v2`.

Read-only verification against frozen models and Parquet splits (`train`, `validation`, `test`):
1. Exact mathematical audit of Brier, ECE, PR-AUC, and validation-only Platt calibration.
2. Deep audit of `s2_pw_len` availability, semantics, campaign/client proxy behavior, and fold stability.
3. Client-family subgroup & Leave-One-Family-Out (LOFO) holdout experiments + Go/Paramiko root-cause audit.
4. Operational escalation budget audit at 1%, 5%, and 10% (including deterministic vs fractional tie regimes).
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np

from analysis.exp0_evaluation_metrics import compute_calibration_metrics
from analysis.exp0_rules import metrics_at_budget, pr_auc_score
from analysis.s3_precmd_candidates import NumpyGradientBoostingClassifier, load_candidate_model
from analysis.s3_precmd_dataset import DEFAULT_DATASET_SALT, _iter_json_lines
from analysis.s3_precmd_recovery import (
    HybridBlendModel,
    SchemaGradientBoostingModel,
    SchemaRandomForestModel,
    V3_SAFE_DISCRETE_FEATURES,
    _visitor_folds,
    load_recovery_model,
    load_schema_parquet_split,
)
from analysis.s3_precmd_validation import (
    apply_logistic_recalibration,
    audit_ranking_and_ties,
    classify_client_families,
    compute_independent_pr_auc,
    evaluate_client_family_subgroups,
    verify_frozen_artifacts,
)
from gatekeeper.features import S3_PRECMD_SCHEMA_VERSION, S3_PRECMD_V3_FEATURES, S3_PRECMD_V3_SCHEMA_VERSION
from gatekeeper.visitor_memory import derive_visitor_id

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_V2_DIR = PROJECT_ROOT / "results" / "exp1_precmd_dataset_20261209"
DEFAULT_V3_DIR = PROJECT_ROOT / "results" / "exp4_precmd_recovery_20261210"
DEFAULT_V2_MODEL = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2" / "selected_candidate.json"
DEFAULT_V3_MODEL = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v3" / "selected_candidate.json"
DEFAULT_REC_EVAL = PROJECT_ROOT / "results" / "exp4_precmd_recovery_20261210" / "recovery_evaluation.json"
DEFAULT_EVENT_DIR = PROJECT_ROOT / "data" / "event_prefix_study"


def _build_fresh_v3_blend() -> HybridBlendModel:
    return HybridBlendModel(
        gbdt=SchemaGradientBoostingModel(
            active_features=S3_PRECMD_V3_FEATURES,
            n_estimators=60,
            learning_rate=0.07,
            max_depth=3,
            min_samples_leaf=100,
            l2_regularization=50.0,
            class_weight="balanced",
        ),
        rf=SchemaRandomForestModel(
            active_features=S3_PRECMD_V3_FEATURES,
            n_estimators=50,
            max_depth=6,
            min_samples_leaf=60,
            max_features=4,
            class_weight="balanced",
        ),
        alpha_gbdt=0.60,
    )


def _build_fresh_v3_safe() -> SchemaGradientBoostingModel:
    return SchemaGradientBoostingModel(
        active_features=V3_SAFE_DISCRETE_FEATURES,
        n_estimators=60,
        learning_rate=0.07,
        max_depth=3,
        min_samples_leaf=100,
        l2_regularization=50.0,
        class_weight="balanced",
    )


def audit_evaluation_correctness(
    *,
    y_tr: np.ndarray,
    y_va: np.ndarray,
    y_te: np.ndarray,
    v2_te_scores: List[float],
    v3_te_raw: List[float],
    v3_te_cal: List[float],
    v3_va_raw: List[float],
    rec_eval: Mapping[str, Any],
) -> Dict[str, Any]:
    """Verify constant-prevalence Brier decomposition, PR-AUC, ECE, and Platt isolation."""
    p_train = float(np.mean(y_tr))
    p_val = float(np.mean(y_va))
    p_test = float(np.mean(y_te))

    const_train_pred = [p_train] * len(y_te)
    const_test_pred = [p_test] * len(y_te)

    brier_const_train_calc = compute_calibration_metrics(const_train_pred, y_te.tolist())["brier_score"]
    brier_oracle_test_base = round(p_test * (1.0 - p_test), 6)
    bias_sq = round((p_train - p_test) ** 2, 6)
    decomposed_sum = round(p_test * (1.0 - p_test) + (p_train - p_test) ** 2, 6)
    reported_const_brier = float(rec_eval["heldout_test_baselines"]["Baseline_constant_prevalence"]["calibration"]["brier_score"])

    v2_pr_audit = compute_independent_pr_auc(v2_te_scores, y_te.tolist())
    v3_pr_audit = compute_independent_pr_auc(v3_te_cal, y_te.tolist())

    v2_cal = compute_calibration_metrics(v2_te_scores, y_te.tolist())
    v3_raw_cal = compute_calibration_metrics(v3_te_raw, y_te.tolist())
    v3_platt_cal = compute_calibration_metrics(v3_te_cal, y_te.tolist())

    return {
        "train_prevalence": round(p_train, 6),
        "validation_prevalence": round(p_val, 6),
        "test_prevalence": round(p_test, 6),
        "constant_train_prev_brier": {
            "reported": reported_const_brier,
            "recomputed": brier_const_train_calc,
            "irreducible_test_variance_p_1minusp": brier_oracle_test_base,
            "prevalence_shift_squared_error": bias_sq,
            "exact_sum": decomposed_sum,
            "matches_exact": abs(reported_const_brier - decomposed_sum) <= 1e-6,
        },
        "pr_auc_independent_verification": {
            "v2": v2_pr_audit,
            "v3_calibrated": v3_pr_audit,
            "v2_matches_reported": abs(v2_pr_audit["independent_grouped_step_ap"] - rec_eval["heldout_test_models"]["Frozen_Sprint13_V2_GBDT"]["pr_auc"]) <= 1e-6,
            "v3_matches_reported": abs(v3_pr_audit["independent_grouped_step_ap"] - rec_eval["heldout_test_models"]["V3_Full_Blend_0.6G_0.4R"]["pr_auc"]) <= 1e-6,
        },
        "calibration_comparison_on_test": {
            "v2_raw": v2_cal,
            "v3_raw": v3_raw_cal,
            "v3_validation_platt": v3_platt_cal,
            "oracle_test_prevalence_brier": compute_calibration_metrics(const_test_pred, y_te.tolist())["brier_score"],
        },
    }


def audit_pw_len_and_fold_stability(
    *,
    X_tr3: np.ndarray,
    y_tr: np.ndarray,
    X_va3: np.ndarray,
    y_va: np.ndarray,
    X_te3: np.ndarray,
    y_te: np.ndarray,
    X_tr2: np.ndarray,
    X_va2: np.ndarray,
    X_te2: np.ndarray,
    rows_tr3: Sequence[Mapping[str, Any]],
    rows_va3: Sequence[Mapping[str, Any]],
    rows_te3: Sequence[Mapping[str, Any]],
    event_dir: Path = DEFAULT_EVENT_DIR,
) -> Dict[str, Any]:
    """Inspect `s2_pw_len` raw password-presence rate, family dependence, and 5-fold importance stability."""
    # 1. Check password field presence on cowrie.login.success in all 3 day archives (strictly S2 auth audit)
    pw_presence: Dict[str, Dict[str, Any]] = {}
    for split_name, day, rows in [("train", "2025-07-07", rows_tr3), ("validation", "2025-08-03", rows_va3), ("test", "2025-08-09", rows_te3)]:
        target_keys = {str(r["session_key"]) for r in rows}
        seen_sess = set()
        sess_with_login_success = set()
        sess_with_pw_field = set()
        sess_with_empty_pw = set()
        p = Path(event_dir) / f"{day}.json.gz"
        if p.is_file():
            for ev in _iter_json_lines(p):
                if ev.get("eventid") != "cowrie.login.success":
                    continue
                raw_sid = ev.get("session")
                if not raw_sid:
                    continue
                sensor = str(ev.get("sensor") or "").strip()
                skey = derive_visitor_id(f"precmd_session:{sensor}:{str(raw_sid).strip()}", DEFAULT_DATASET_SALT)
                if skey not in target_keys:
                    continue
                sess_with_login_success.add(skey)
                if "password" in ev and ev["password"] is not None:
                    sess_with_pw_field.add(skey)
                    if str(ev["password"]) == "":
                        sess_with_empty_pw.add(skey)
        pw_presence[split_name] = {
            "total_sessions": len(target_keys),
            "sessions_with_login_success": len(sess_with_login_success),
            "sessions_with_password_field": len(sess_with_pw_field),
            "sessions_without_password_field": len(sess_with_login_success - sess_with_pw_field),
            "sessions_with_empty_password": len(sess_with_empty_pw),
        }

    # 2. Quantify s2_pw_len distribution & positive rates across (split, family)
    pw_idx = S3_PRECMD_V3_FEATURES.index("s2_pw_len")
    pw_by_split_fam: Dict[str, Dict[str, Any]] = {}
    for sp, X3, y, X2 in [("train", X_tr3, y_tr, X_tr2), ("validation", X_va3, y_va, X_va2), ("test", X_te3, y_te, X_te2)]:
        fams, _ = classify_client_families(X2)
        sp_map: Dict[str, Any] = {}
        for target_fam in ("Go", "libssh", "OpenSSH", "Paramiko", "Unknown"):
            idx = [i for i, f in enumerate(fams) if f == target_fam]
            if not idx:
                continue
            buckets = defaultdict(lambda: [0, 0])
            for i in idx:
                pl = int(X3[i, pw_idx])
                buckets[pl][0] += 1
                buckets[pl][1] += int(y[i])
            top_b = [
                {"pw_len": int(pl), "n": int(c), "pos": int(p), "pos_rate": round(p / c, 6)}
                for pl, (c, p) in sorted(buckets.items(), key=lambda kv: -kv[1][0])[:6]
            ]
            # Eta-squared (variance of s2_pw_len explained by client_family) computed below globally too
            sp_map[target_fam] = {
                "n": len(idx),
                "mean_pw_len": round(float(np.mean(X3[idx, pw_idx])), 4),
                "top_buckets": top_b,
            }
        # Overall family-to-pw_len R^2 (ANOVA eta^2)
        vals = X3[:, pw_idx]
        tot_var = float(np.var(vals))
        between = 0.0
        gmean = float(np.mean(vals))
        for target_fam in ("Go", "libssh", "OpenSSH", "Paramiko", "Unknown"):
            idx = [i for i, f in enumerate(fams) if f == target_fam]
            if idx:
                between += (len(idx) / len(vals)) * ((float(np.mean(vals[idx])) - gmean) ** 2)
        pw_by_split_fam[sp] = {
            "family_explained_variance_eta2": round(between / tot_var, 6) if tot_var > 0 else 0.0,
            "families": sp_map,
        }

    # 3. 5-fold visitor-grouped feature importance stability in train
    vis_tr = [str(r["visitor_id"]) for r in rows_tr3]
    fold_tr = _visitor_folds(vis_tr, n_folds=5)
    fold_imps: List[Dict[str, float]] = []
    for fk in range(5):
        m = _build_fresh_v3_blend().fit(X_tr3[fold_tr != fk], y_tr[fold_tr != fk])
        fold_imps.append(m.feature_summary())

    stability: Dict[str, Dict[str, float]] = {}
    for feat in S3_PRECMD_V3_FEATURES:
        arr = np.asarray([fi[feat] for fi in fold_imps], dtype=np.float64)
        stability[feat] = {
            "mean": round(float(np.mean(arr)), 6),
            "std": round(float(np.std(arr)), 6),
            "min": round(float(np.min(arr)), 6),
            "max": round(float(np.max(arr)), 6),
        }

    return {
        "password_field_presence": pw_presence,
        "pw_len_by_split_and_family": pw_by_split_fam,
        "five_fold_visitor_importance_stability": stability,
    }


def audit_client_families_and_holdouts(
    *,
    X_tr3: np.ndarray,
    y_tr: np.ndarray,
    X_va3: np.ndarray,
    y_va: np.ndarray,
    X_te3: np.ndarray,
    y_te: np.ndarray,
    X_tr2: np.ndarray,
    X_va2: np.ndarray,
    X_te2: np.ndarray,
    rows_tr3: Sequence[Mapping[str, Any]],
    rows_va3: Sequence[Mapping[str, Any]],
    rows_te3: Sequence[Mapping[str, Any]],
    v2_model: Any,
    v3_model: HybridBlendModel,
) -> Dict[str, Any]:
    """Run Leave-One-Client-Family-Out holdouts and inspect Go/Paramiko root causes on test."""
    fams_tr, _ = classify_client_families(X_tr2)
    fams_va, _ = classify_client_families(X_va2)
    fams_te, _ = classify_client_families(X_te2)

    vis_te = [str(r["visitor_id"]) for r in rows_te3]
    vis_va = [str(r["visitor_id"]) for r in rows_va3]

    # 1. Diagnose Go & Paramiko on validation vs test for V2 and V3
    v2_te = np.asarray(v2_model.predict_proba(X_te2), dtype=np.float64)
    v3_te = np.asarray(v3_model.predict_proba(X_te3), dtype=np.float64)
    v2_va = np.asarray(v2_model.predict_proba(X_va2), dtype=np.float64)
    v3_va = np.asarray(v3_model.predict_proba(X_va3), dtype=np.float64)

    q90_v2_te = float(np.quantile(v2_te, 0.90))
    q90_v3_te = float(np.quantile(v3_te, 0.90))
    q90_v2_va = float(np.quantile(v2_va, 0.90))
    q90_v3_va = float(np.quantile(v3_va, 0.90))

    # Inspect unique feature combinations inside Go and Paramiko on test
    go_te_idx = [i for i, f in enumerate(fams_te) if f == "Go"]
    go_pw_dist = defaultdict(lambda: [0, 0, 0.0, 0.0])  # n, pos, mean_v2, mean_v3
    for i in go_te_idx:
        key = (int(X_te3[i, S3_PRECMD_V3_FEATURES.index("s1_kex_count")]), int(X_te3[i, S3_PRECMD_V3_FEATURES.index("s2_pw_len")]), int(X_te3[i, S3_PRECMD_V3_FEATURES.index("pre_pty")]))
        go_pw_dist[key][0] += 1
        go_pw_dist[key][1] += int(y_te[i])
        go_pw_dist[key][2] += float(v2_te[i])
        go_pw_dist[key][3] += float(v3_te[i])

    go_top_profiles = [
        {
            "s1_kex_count": k[0],
            "s2_pw_len": k[1],
            "pre_pty": k[2],
            "n": int(v[0]),
            "pos": int(v[1]),
            "pos_rate": round(v[1] / v[0], 6),
            "mean_v2": round(v[2] / v[0], 6),
            "mean_v3_cal": round(v[3] / v[0], 6),
        }
        for k, v in sorted(go_pw_dist.items(), key=lambda kv: -kv[1][0])[:12]
    ]

    # Inspect Go positive distribution in V3 top bins vs V2 top bins inside Go
    go_pos_ranks_v3 = sorted([float(v3_te[i]) for i in go_te_idx if y_te[i] == 1], reverse=True)
    go_pos_ranks_v2 = sorted([float(v2_te[i]) for i in go_te_idx if y_te[i] == 1], reverse=True)

    # Paramiko inspection
    para_diag: Dict[str, Any] = {}
    for sp_name, fams, X3, y, s_v2, s_v3, q_v2, q_v3 in [
        ("validation", fams_va, X_va3, y_va, v2_va, v3_va, q90_v2_va, q90_v3_va),
        ("test", fams_te, X_te3, y_te, v2_te, v3_te, q90_v2_te, q90_v3_te),
    ]:
        p_idx = [i for i, f in enumerate(fams) if f == "Paramiko"]
        if not p_idx:
            continue
        kex_profiles = Counter(
            (
                int(X3[i, S3_PRECMD_V3_FEATURES.index("s1_kex_count")]),
                int(X3[i, S3_PRECMD_V3_FEATURES.index("s1_cipher_count")]),
                int(X3[i, S3_PRECMD_V3_FEATURES.index("s1_algo_sum")]),
                int(X3[i, S3_PRECMD_V3_FEATURES.index("s2_pw_len")]),
            )
            for i in p_idx
        )
        para_diag[sp_name] = {
            "n_sessions": len(p_idx),
            "n_positives": int(sum(int(y[i]) for i in p_idx)),
            "global_top10_cutoff_v2": round(q_v2, 6),
            "global_top10_cutoff_v3_cal": round(q_v3, 6),
            "v2_scores_summary": {"min": round(float(np.min(s_v2[p_idx])), 6), "median": round(float(np.median(s_v2[p_idx])), 6), "max": round(float(np.max(s_v2[p_idx])), 6)},
            "v3_cal_scores_summary": {"min": round(float(np.min(s_v3[p_idx])), 6), "median": round(float(np.median(s_v3[p_idx])), 6), "max": round(float(np.max(s_v3[p_idx])), 6)},
            "v2_fraction_ge_q90": round(float(np.mean(s_v2[p_idx] >= q_v2)), 6),
            "v3_fraction_ge_q90": round(float(np.mean(s_v3[p_idx] >= q_v3)), 6),
            "profiles_kex_cipher_algosum_pwlen": {str(k): int(v) for k, v in kex_profiles.items()},
        }

    # 2. Leave-One-Client-Family-Out (LOFO) generalization experiment
    # Train on `train` excluding target family F, evaluate ONLY on held-out family F in `test` (plus global test)
    lofo_results: Dict[str, Any] = {}
    for target_fam in ("Go", "libssh", "Unknown"):
        keep_tr = np.asarray([f != target_fam for f in fams_tr], dtype=bool)
        te_fam_mask = np.asarray([f == target_fam for f in fams_te], dtype=bool)
        if not np.any(te_fam_mask) or len(set(y_tr[keep_tr].tolist())) < 2:
            continue

        # Fit fresh V2-style GBDT without target family
        v2_lofo = NumpyGradientBoostingClassifier(
            n_estimators=50, learning_rate=0.08, max_depth=3, min_samples_leaf=20, l2_regularization=1.0, class_weight=None
        ).fit(X_tr2[keep_tr], y_tr[keep_tr])
        v3_lofo = _build_fresh_v3_blend().fit(X_tr3[keep_tr], y_tr[keep_tr])
        v3_safe_lofo = _build_fresh_v3_safe().fit(X_tr3[keep_tr], y_tr[keep_tr])

        sc_v2_fam = np.asarray(v2_lofo.predict_proba(X_te2[te_fam_mask]), dtype=np.float64)
        sc_v3_fam = np.asarray(v3_lofo.predict_raw_proba(X_te3[te_fam_mask]), dtype=np.float64)
        sc_v3s_fam = np.asarray(v3_safe_lofo.predict_raw_proba(X_te3[te_fam_mask]), dtype=np.float64)

        sc_v2_all = v2_lofo.predict_proba(X_te2)
        sc_v3_all = v3_lofo.predict_raw_proba(X_te3)
        sc_v3s_all = v3_safe_lofo.predict_raw_proba(X_te3)

        y_fam = y_te[te_fam_mask].tolist()
        lofo_results[f"holdout_{target_fam}"] = {
            "train_remaining_rows": int(np.sum(keep_tr)),
            "heldout_test_family_rows": int(np.sum(te_fam_mask)),
            "heldout_test_family_positives": int(sum(y_fam)),
            "heldout_family_base_rate": round(sum(y_fam) / len(y_fam), 6),
            "within_heldout_family_pr_auc": {
                "v2_lofo": round(pr_auc_score(sc_v2_fam.tolist(), y_fam), 6),
                "v3_full_lofo": round(pr_auc_score(sc_v3_fam.tolist(), y_fam), 6),
                "v3_safe_no_pwlen_lofo": round(pr_auc_score(sc_v3s_fam.tolist(), y_fam), 6),
            },
            "global_test_pr_auc": {
                "v2_lofo": round(pr_auc_score(sc_v2_all, y_te.tolist()), 6),
                "v3_full_lofo": round(pr_auc_score(sc_v3_all, y_te.tolist()), 6),
                "v3_safe_no_pwlen_lofo": round(pr_auc_score(sc_v3s_all, y_te.tolist()), 6),
            },
        }

    return {
        "go_diagnosis_on_test": {
            "top_profiles": go_top_profiles,
            "v3_positive_score_quantiles": {
                "min": round(float(min(go_pos_ranks_v3)), 6),
                "median": round(float(np.median(go_pos_ranks_v3)), 6),
                "p90": round(float(np.quantile(go_pos_ranks_v3, 0.90)), 6),
                "max": round(float(max(go_pos_ranks_v3)), 6),
            },
            "v2_positive_score_quantiles": {
                "min": round(float(min(go_pos_ranks_v2)), 6),
                "median": round(float(np.median(go_pos_ranks_v2)), 6),
                "p90": round(float(np.quantile(go_pos_ranks_v2, 0.90)), 6),
                "max": round(float(max(go_pos_ranks_v2)), 6),
            },
        },
        "paramiko_diagnosis": para_diag,
        "leave_one_client_family_out": lofo_results,
    }


def audit_operational_budgets(
    *,
    y_te: np.ndarray,
    rows_te3: Sequence[Mapping[str, Any]],
    v2_scores: List[float],
    v3_cal_scores: List[float],
    v3_safe_cal_scores: List[float],
) -> Dict[str, Any]:
    """Compare V2, V3, and V3_safe across 1%, 5%, and 10% budgets including tie sensitivity."""
    skeys = [str(r["session_key"]) for r in rows_te3]
    y_list = y_te.tolist()
    budgets = (0.01, 0.05, 0.10)
    out: Dict[str, Any] = {}
    for name, sc in [("Frozen_V2", v2_scores), ("Selected_V3_Calibrated", v3_cal_scores), ("V3_Safe_NoPwLen_Calibrated", v3_safe_cal_scores)]:
        tie_audit = audit_ranking_and_ties(sc, y_list, session_keys=skeys, budgets=budgets, top_n_bins=10)
        b_summary = {}
        for b in budgets:
            b_lbl = f"{int(round(b * 100))}%"
            m = metrics_at_budget(sc, y_list, b)
            reg = tie_audit["budgets"][b_lbl]
            b_summary[b_lbl] = {
                "selected_sessions": m["selected_sessions"],
                "tp": m["tp"],
                "fp": m["fp"],
                "fn": m["fn"],
                "tn": m["tn"],
                "precision": m["precision"],
                "recall": m["recall"],
                "f1_score": m["f1_score"],
                "boundary_tie_exceeds_budget": reg["boundary_bin"]["exceeds_remaining_budget"],
                "boundary_bin_count": reg["boundary_bin"]["count"],
                "deterministic_session_key_recall": reg["regimes"]["deterministic_session_key_order"]["recall"],
                "optimistic_recall": reg["regimes"]["optimistic_bound"]["recall"],
                "pessimistic_recall": reg["regimes"]["pessimistic_bound"]["recall"],
            }
        out[name] = {
            "pr_auc": tie_audit["pr_auc_audit"]["independent_grouped_step_ap"],
            "unique_scores": tie_audit["unique_scores"],
            "largest_tie_group": tie_audit["largest_tie_groups"][0] if tie_audit["largest_tie_groups"] else None,
            "budgets": b_summary,
        }
    return out


def run_sprint18_audit(
    *,
    v2_dir: Path = DEFAULT_V2_DIR,
    v3_dir: Path = DEFAULT_V3_DIR,
    v2_model_path: Path = DEFAULT_V2_MODEL,
    v3_model_path: Path = DEFAULT_V3_MODEL,
    rec_eval_path: Path = DEFAULT_REC_EVAL,
    event_dir: Path = DEFAULT_EVENT_DIR,
    out_path: Path = DEFAULT_V3_DIR / "sprint18_verification.json",
) -> Dict[str, Any]:
    frozen_before = verify_frozen_artifacts(PROJECT_ROOT)
    v3_sha_before = hashlib.sha256(Path(v3_model_path).read_bytes()).hexdigest()

    X_tr3, y_tr, rows_tr3 = load_schema_parquet_split(Path(v3_dir) / f"train_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    X_va3, y_va, rows_va3 = load_schema_parquet_split(Path(v3_dir) / f"validation_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    X_te3, y_te, rows_te3 = load_schema_parquet_split(Path(v3_dir) / f"test_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)

    X_tr2, _, _ = load_schema_parquet_split(Path(v2_dir) / f"train_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_va2, _, _ = load_schema_parquet_split(Path(v2_dir) / f"validation_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_te2, _, _ = load_schema_parquet_split(Path(v2_dir) / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)

    v2_model, _ = load_candidate_model(v2_model_path)
    v3_model = load_recovery_model(v3_model_path)
    v3_safe_model = _build_fresh_v3_safe().fit(X_tr3, y_tr)
    rec_eval = json.loads(Path(rec_eval_path).read_text(encoding="utf-8"))

    from analysis.s3_precmd_validation import fit_logistic_recalibration
    safe_va = v3_safe_model.predict_raw_proba(X_va3)
    v3_safe_model.platt_calibrator = fit_logistic_recalibration(safe_va, y_va.tolist())

    v2_te = v2_model.predict_proba(X_te2)
    v3_te_raw = v3_model.predict_raw_proba(X_te3)
    v3_te_cal = v3_model.predict_proba(X_te3)
    v3_va_raw = v3_model.predict_raw_proba(X_va3)
    v3_safe_te_cal = v3_safe_model.predict_proba(X_te3)

    sec1 = audit_evaluation_correctness(
        y_tr=y_tr, y_va=y_va, y_te=y_te,
        v2_te_scores=v2_te, v3_te_raw=v3_te_raw, v3_te_cal=v3_te_cal, v3_va_raw=v3_va_raw,
        rec_eval=rec_eval,
    )
    sec2 = audit_pw_len_and_fold_stability(
        X_tr3=X_tr3, y_tr=y_tr, X_va3=X_va3, y_va=y_va, X_te3=X_te3, y_te=y_te,
        X_tr2=X_tr2, X_va2=X_va2, X_te2=X_te2,
        rows_tr3=rows_tr3, rows_va3=rows_va3, rows_te3=rows_te3, event_dir=event_dir,
    )
    sec3 = audit_client_families_and_holdouts(
        X_tr3=X_tr3, y_tr=y_tr, X_va3=X_va3, y_va=y_va, X_te3=X_te3, y_te=y_te,
        X_tr2=X_tr2, X_va2=X_va2, X_te2=X_te2,
        rows_tr3=rows_tr3, rows_va3=rows_va3, rows_te3=rows_te3,
        v2_model=v2_model, v3_model=v3_model,
    )
    sec4 = audit_operational_budgets(
        y_te=y_te, rows_te3=rows_te3,
        v2_scores=v2_te, v3_cal_scores=v3_te_cal, v3_safe_cal_scores=v3_safe_te_cal,
    )

    frozen_after = verify_frozen_artifacts(PROJECT_ROOT)
    v3_sha_after = hashlib.sha256(Path(v3_model_path).read_bytes()).hexdigest()

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "artifact_integrity": {
            "original_model_sha256": frozen_after["original_model_sha256"],
            "frozen_v2_sha256": frozen_after["selected_candidate_sha256"],
            "selected_v3_sha256": v3_sha_after,
            "all_unchanged": (
                frozen_before["hashes"] == frozen_after["hashes"]
                and v3_sha_before == v3_sha_after
            ),
        },
        "section1_evaluation_correctness": sec1,
        "section2_pw_len_and_fold_stability": sec2,
        "section3_client_families_and_lofo": sec3,
        "section4_operational_budgets": sec4,
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_sprint18_audit()
    print("INTEGRITY OK:", rep["artifact_integrity"]["all_unchanged"])
    print("SEC1 CONST BRIER:", json.dumps(rep["section1_evaluation_correctness"]["constant_train_prev_brier"]))
    print("SEC2 PW PRESENCE:", json.dumps(rep["section2_pw_len_and_fold_stability"]["password_field_presence"]))
    print("SEC3 LOFO:", json.dumps(rep["section3_client_families_and_lofo"]["leave_one_client_family_out"], indent=2))
    print("SEC4 BUDGETS:", json.dumps(rep["section4_operational_budgets"], indent=2))
