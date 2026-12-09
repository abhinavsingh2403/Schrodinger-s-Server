"""Sprint 14: Independent Validation, Robustness & Generalization Testing for s3_precmd_v2.

Evaluates the frozen Sprint 13 selected candidate (``GBDT_50t_d3_lr0.08_unbal``)
without modifying it or ``models/model_s3.json``:
1. Frozen artifact integrity & SHA-256 verification.
2. Ranking, fixed-budget enforcement, boundary tie-group & PR-AUC audit.
3. Client-family subgroup robustness & handshake feature ablations.
4. Temporal & collection/sensor robustness across available daily archives.
5. Probability calibration audit & strictly leak-free offline recalibration.
6. Visitor-cluster (source-IP-grouped) bootstrap uncertainty & paired deltas.
7. Fair baseline & ablation comparison under identical tie/budget rules.
8. Prospective S3 collection validation readiness assessment.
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
import sqlite3
import sys
from typing import Any, Mapping, Sequence

import numpy as np

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from analysis.exp0_evaluation_metrics import compute_calibration_metrics
from analysis.exp0_rules import metrics_at_budget, pr_auc_score, recall_from_score_bins, score_r0_random
from analysis.s3_precmd_candidates import (
    DEFAULT_BUDGETS,
    DEFAULT_SEED,
    NumpyGradientBoostingClassifier,
    load_candidate_model,
    load_precmd_parquet_split,
)
from analysis.s3_precmd_dataset import DEFAULT_DATASET_SALT
from gatekeeper.features import S3_PRECMD_FEATURES, S3_PRECMD_SCHEMA_VERSION, STAGE_ALLOWED_FEATURES
from gatekeeper.visitor_memory import derive_visitor_id

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_ORIGINAL_MODEL_SHA256 = "7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd"
HISTORICAL_EXP0_POSITIVE_RATE = 8619.0 / 100793.0  # 0.085512 exact S3 test prevalence from Sprint 5


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file incrementally."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Compute binomial Wilson 95% confidence interval (lower, upper)."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 6), round(min(1.0, center + half), 6))


def verify_frozen_artifacts(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Verify SHA-256 hashes and exact s3_precmd_v2 schema compatibility."""
    root = Path(repo_root)
    artifact_rel_paths = [
        "models/model_s3.json",
        "models/candidates/s3_precmd_v2/selected_candidate.json",
        "models/candidates/s3_precmd_v2/gradient_boosting_candidate.json",
        "models/candidates/s3_precmd_v2/logistic_regression_candidate.json",
        "models/candidates/s3_precmd_v2/random_forest_candidate.json",
        "results/exp1_precmd_dataset_20261209/manifest_s3_precmd_v2.json",
        "results/exp1_precmd_dataset_20261209/train_s3_precmd_v2.parquet",
        "results/exp1_precmd_dataset_20261209/validation_s3_precmd_v2.parquet",
        "results/exp1_precmd_dataset_20261209/test_s3_precmd_v2.parquet",
        "results/exp2_precmd_candidates_20261209/candidate_evaluation.json",
        "results/exp2_precmd_candidates_20261209/distribution_shift_report.json",
        "results/exp1_ml_diagnostics_20261209/s3_diagnostics.json",
        "results/exp0_empirical_20261208/evaluation_metrics.json",
    ]
    hashes: dict[str, str] = {}
    for rel in artifact_rel_paths:
        p = root / rel
        if not p.exists():
            raise FileNotFoundError(f"Required frozen artifact missing: {p}")
        hashes[rel] = sha256_file(p)

    if hashes["models/model_s3.json"] != EXPECTED_ORIGINAL_MODEL_SHA256:
        raise ValueError(
            f"Original model_s3.json SHA-256 mismatch: {hashes['models/model_s3.json']}"
        )

    sel_path = root / "models/candidates/s3_precmd_v2/selected_candidate.json"
    gbdt_path = root / "models/candidates/s3_precmd_v2/gradient_boosting_candidate.json"
    model, raw_meta = load_candidate_model(sel_path)
    _, gbdt_meta = load_candidate_model(gbdt_path)
    expected_features = list(S3_PRECMD_FEATURES)
    if raw_meta.get("schema_version") != S3_PRECMD_SCHEMA_VERSION:
        raise ValueError(f"Unexpected selected candidate schema: {raw_meta.get('schema_version')!r}")
    if list(raw_meta.get("features") or []) != expected_features:
        raise ValueError("Selected candidate features do not match S3_PRECMD_FEATURES exactly")
    if list(getattr(model, "feature_names", [])) != expected_features:
        raise ValueError("Loaded model object feature_names do not match S3_PRECMD_FEATURES")

    tmeta = dict(raw_meta.get("training_metadata") or {})
    return {
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "original_model_unchanged": True,
        "original_model_sha256": hashes["models/model_s3.json"],
        "selected_candidate_name": tmeta.get("candidate_name"),
        "selected_candidate_family": raw_meta.get("model_family"),
        "selected_candidate_sha256": hashes["models/candidates/s3_precmd_v2/selected_candidate.json"],
        "matches_gbdt_weights": (
            raw_meta.get("trees") == gbdt_meta.get("trees")
            and raw_meta.get("init_logit") == gbdt_meta.get("init_logit")
            and raw_meta.get("hyperparameters") == gbdt_meta.get("hyperparameters")
        ),
        "schema_version": raw_meta.get("schema_version"),
        "features": expected_features,
        "feature_count": len(expected_features),
        "hyperparameters": raw_meta.get("hyperparameters"),
        "training_metadata": tmeta,
        "feature_importances": dict(zip(expected_features, raw_meta.get("feature_importances", []))),
        "hashes": hashes,
    }


def compute_independent_pr_auc(
    scores: Sequence[float],
    labels: Sequence[int],
    session_keys: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Independently compute grouped step PR-AUC, trapezoidal PR-AUC, and tie-order sample AP."""
    if len(scores) != len(labels) or not len(scores):
        raise ValueError("scores and labels must be non-empty and have equal length.")
    y_arr = np.asarray(labels, dtype=np.int64)
    s_arr = np.asarray(scores, dtype=np.float64)
    total_pos = int(y_arr.sum())
    if total_pos <= 0:
        return {
            "repo_pr_auc_score": 0.0,
            "independent_grouped_step_ap": 0.0,
            "grouped_trapezoidal_pr_auc": 0.0,
            "deterministic_sample_ap": 0.0,
            "abs_diff_repo_vs_grouped_step": 0.0,
        }

    bins: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for sc, lbl in zip(s_arr.tolist(), y_arr.tolist()):
        bins[sc][0] += 1
        bins[sc][1] += lbl
    ordered = [bins[sc] for sc in sorted(bins, reverse=True)]

    # Step AP directly over descending score bins (matches sklearn average_precision over unique thresholds).
    cum_tot = 0
    cum_pos = 0
    prev_recall = 0.0
    grouped_step_ap = 0.0
    trap_auc = 0.0
    prev_prec: float | None = None
    for tot, pos in ordered:
        cum_tot += tot
        cum_pos += pos
        prec = cum_pos / cum_tot
        rec = cum_pos / total_pos
        d_rec = rec - prev_recall
        grouped_step_ap += d_rec * prec
        if prev_prec is None:
            trap_auc += rec * prec
        else:
            trap_auc += d_rec * 0.5 * (prec + prev_prec)
        prev_recall = rec
        prev_prec = prec

    # Deterministic tie-order sample-level AP sensitivity (ordered by -score, session_key/index).
    if session_keys is not None and len(session_keys) == len(s_arr):
        order = sorted(range(len(s_arr)), key=lambda i: (-s_arr[i], session_keys[i], i))
        y_ord = y_arr[order]
    else:
        order = np.argsort(-s_arr, kind="mergesort")
        y_ord = y_arr[order]
    tp_cum = np.cumsum(y_ord)
    ranks = np.arange(1, len(y_ord) + 1, dtype=np.float64)
    prec_at_i = tp_cum / ranks
    sample_ap = float(np.sum(prec_at_i[y_ord == 1]) / total_pos)

    repo_ap = pr_auc_score(s_arr.tolist(), y_arr.tolist())
    return {
        "repo_pr_auc_score": round(repo_ap, 6),
        "independent_grouped_step_ap": round(grouped_step_ap, 6),
        "grouped_trapezoidal_pr_auc": round(trap_auc, 6),
        "deterministic_sample_ap": round(sample_ap, 6),
        "abs_diff_repo_vs_grouped_step": float(abs(repo_ap - round(grouped_step_ap, 6))),
    }


def _metrics_from_tp(tp: float, k_limit: int, n_total: int, total_pos: int) -> dict[str, Any]:
    fp = k_limit - tp
    fn = total_pos - tp
    tn = (n_total - total_pos) - fp
    prec = tp / k_limit if k_limit > 0 else 0.0
    rec = tp / total_pos if total_pos > 0 else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0.0 else 0.0
    return {
        "selected_sessions": int(k_limit),
        "tp": round(float(tp), 4),
        "fp": round(float(fp), 4),
        "fn": round(float(fn), 4),
        "tn": round(float(tn), 4),
        "precision": round(float(prec), 6),
        "recall": round(float(rec), 6),
        "f1_score": round(float(f1), 6),
    }


def audit_ranking_and_ties(
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    session_keys: Sequence[str] | None = None,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    top_n_bins: int = 35,
) -> dict[str, Any]:
    """Audit unique score bins, budget ceiling enforcement, and boundary tie sensitivity."""
    if len(scores) != len(labels) or not len(scores):
        raise ValueError("scores and labels must be non-empty and have equal length.")
    s_arr = np.asarray(scores, dtype=np.float64)
    y_arr = np.asarray(labels, dtype=np.int64)
    n_total = int(len(y_arr))
    total_pos = int(y_arr.sum())

    bins: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for sc, lbl in zip(s_arr.tolist(), y_arr.tolist()):
        bins[sc][0] += 1
        bins[sc][1] += lbl

    ordered_scores = sorted(bins, reverse=True)
    score_table: list[dict[str, Any]] = []
    cum_n = 0
    cum_p = 0
    for idx, sc in enumerate(ordered_scores, 1):
        tot, pos = bins[sc]
        neg = tot - pos
        cum_n += tot
        cum_p += pos
        score_table.append({
            "rank": idx,
            "score": round(sc, 8),
            "count": int(tot),
            "positives": int(pos),
            "negatives": int(neg),
            "pos_rate": round(pos / tot, 6) if tot else 0.0,
            "cum_count": int(cum_n),
            "cum_positives": int(cum_p),
            "fraction_of_split": round(tot / n_total, 6),
        })

    largest_tie_groups = sorted(score_table, key=lambda r: (-r["count"], -r["score"]))[:10]

    input_order = np.argsort(-s_arr, kind="mergesort")
    y_input_order = y_arr[input_order]
    rev_order = np.argsort(-s_arr[::-1], kind="mergesort")
    y_rev_order = y_arr[::-1][rev_order]
    if session_keys is not None and len(session_keys) == n_total:
        key_order = sorted(range(n_total), key=lambda i: (-s_arr[i], session_keys[i], i))
        y_key_order = y_arr[key_order]
    else:
        y_key_order = None

    budget_audits: dict[str, Any] = {}
    for b in budgets:
        if not 0.0 < float(b) <= 1.0:
            raise ValueError(f"Invalid budget {b}")
        k_limit = min(n_total, math.ceil(float(b) * n_total))
        above_n = 0
        above_pos = 0
        boundary_bin: dict[str, Any] | None = None
        for row in score_table:
            if row["cum_count"] < k_limit:
                above_n = row["cum_count"]
                above_pos = row["cum_positives"]
                continue
            boundary_bin = row
            break
        assert boundary_bin is not None
        slots = k_limit - above_n
        b_tot = boundary_bin["count"]
        b_pos = boundary_bin["positives"]
        b_neg = boundary_bin["negatives"]

        tp_frac = above_pos + b_pos * (slots / b_tot)
        tp_opt = above_pos + min(slots, b_pos)
        tp_pess = above_pos + max(0, slots - b_neg)
        tp_det_input = int(y_input_order[:k_limit].sum())
        tp_det_rev = int(y_rev_order[:k_limit].sum())
        tp_det_key = int(y_key_order[:k_limit].sum()) if y_key_order is not None else tp_det_input

        repo_m = metrics_at_budget(s_arr.tolist(), y_arr.tolist(), float(b))
        if repo_m["selected_sessions"] > k_limit:
            raise AssertionError(f"Over-escalation detected at budget {b}: {repo_m['selected_sessions']} > {k_limit}")

        label_key = f"{int(round(float(b) * 100))}%"
        frac_m = _metrics_from_tp(tp_frac, k_limit, n_total, total_pos)
        budget_audits[label_key] = {
            "budget": float(b),
            "k_limit": int(k_limit),
            "budget_respected": True,
            "strictly_above_count": int(above_n),
            "strictly_above_positives": int(above_pos),
            "strictly_above_recall": round(above_pos / total_pos, 6) if total_pos else 0.0,
            "boundary_bin": {
                "rank": boundary_bin["rank"],
                "score": boundary_bin["score"],
                "count": int(b_tot),
                "positives": int(b_pos),
                "negatives": int(b_neg),
                "pos_rate": boundary_bin["pos_rate"],
                "slots_needed": int(slots),
                "exceeds_remaining_budget": bool(b_tot > slots),
                "fill_fraction": round(slots / b_tot, 6),
                "fraction_of_tp_from_boundary_bin": round((tp_frac - above_pos) / tp_frac, 6) if tp_frac > 0 else 0.0,
            },
            "regimes": {
                "fractional_expected": frac_m,
                "optimistic_bound": _metrics_from_tp(tp_opt, k_limit, n_total, total_pos),
                "pessimistic_bound": _metrics_from_tp(tp_pess, k_limit, n_total, total_pos),
                "deterministic_input_order": _metrics_from_tp(tp_det_input, k_limit, n_total, total_pos),
                "deterministic_reversed_order": _metrics_from_tp(tp_det_rev, k_limit, n_total, total_pos),
                "deterministic_session_key_order": _metrics_from_tp(tp_det_key, k_limit, n_total, total_pos),
            },
            "matches_repo_metrics_at_budget": (
                abs(frac_m["recall"] - repo_m["recall"]) < 1e-6
                and abs(frac_m["precision"] - repo_m["precision"]) < 1e-6
            ),
        }

    return {
        "total_sessions": n_total,
        "total_positives": total_pos,
        "prevalence": round(total_pos / n_total, 6),
        "unique_scores": len(ordered_scores),
        "pr_auc_audit": compute_independent_pr_auc(s_arr, y_arr, session_keys=session_keys),
        "largest_tie_groups": largest_tie_groups,
        "top_score_bins": score_table[:top_n_bins],
        "budgets": budget_audits,
    }


def cluster_bootstrap_metrics(
    scores: Sequence[float],
    labels: Sequence[int],
    visitor_ids: Sequence[str],
    *,
    budget: float = 0.10,
    n_boot: int = 2000,
    seed: int = DEFAULT_SEED,
    include_deterministic_order: bool = False,
) -> dict[str, Any]:
    """Cluster-bootstrap PR-AUC, Precision@budget, Recall@budget grouped by visitor_id."""
    if not (len(scores) == len(labels) == len(visitor_ids)) or not len(scores):
        raise ValueError("scores, labels, and visitor_ids must be non-empty and equal length.")
    s_arr = np.asarray(scores, dtype=np.float64)
    y_arr = np.asarray(labels, dtype=np.int64)

    # Map unique scores descending -> bin index 0..B-1
    uniq_scores = np.unique(s_arr)[::-1]
    n_bins = int(len(uniq_scores))
    # Search sorted ascending then invert index
    asc = uniq_scores[::-1]
    bin_idx = (n_bins - 1) - np.searchsorted(asc, s_arr)

    # Map visitor_ids -> cluster index 0..C-1
    cluster_map: dict[str, int] = {}
    c_idx = np.empty(len(visitor_ids), dtype=np.int64)
    for i, vid in enumerate(visitor_ids):
        cid = cluster_map.get(vid)
        if cid is None:
            cid = len(cluster_map)
            cluster_map[vid] = cid
        c_idx[i] = cid
    n_clusters = len(cluster_map)

    # Aggregate cluster x bin counts cleanly into sparse-ready flat indices
    pair_ids = c_idx * n_bins + bin_idx
    order = np.argsort(pair_ids)
    sorted_pairs = pair_ids[order]
    sorted_y = y_arr[order]
    uniq_pairs, first_idx = np.unique(sorted_pairs, return_index=True)
    tot_counts = np.diff(np.append(first_idx, len(sorted_pairs))).astype(np.float64)
    pos_counts = np.add.reduceat(sorted_y, first_idx).astype(np.float64)
    nz_c = uniq_pairs // n_bins
    nz_b = uniq_pairs % n_bins

    def _eval_from_bins(tot_b: np.ndarray, pos_b: np.ndarray) -> tuple[float, float, float]:
        tot_sum = float(tot_b.sum())
        pos_sum = float(pos_b.sum())
        if tot_sum <= 0.0 or pos_sum <= 0.0:
            return (0.0, 0.0, 0.0)
        cum_tot = np.cumsum(tot_b)
        cum_pos = np.cumsum(pos_b)
        mask = tot_b > 0
        c_tot = cum_tot[mask]
        c_pos = cum_pos[mask]
        recs = c_pos / pos_sum
        precs = c_pos / c_tot
        prev = np.concatenate(([0.0], recs[:-1]))
        ap = float(np.sum((recs - prev) * precs))

        k = min(int(round(tot_sum)), math.ceil(float(budget) * tot_sum))
        # Exact tie-aware expected TP at k
        pos_before = np.concatenate(([0.0], cum_pos[:-1]))
        cum_before = np.concatenate(([0.0], cum_tot[:-1]))
        boundary = np.searchsorted(cum_tot, k, side="left")
        if boundary >= len(tot_b):
            tp = pos_sum
        else:
            rem = k - cum_before[boundary]
            tp = float(pos_before[boundary] + pos_b[boundary] * (rem / tot_b[boundary])) if tot_b[boundary] > 0 else float(pos_before[boundary])
        return (ap, tp / k if k > 0 else 0.0, tp / pos_sum)

    # Full point estimate from exact bins
    w_ones = np.ones(n_clusters, dtype=np.float64)
    full_tot = np.bincount(nz_b, weights=w_ones[nz_c] * tot_counts, minlength=n_bins)
    full_pos = np.bincount(nz_b, weights=w_ones[nz_c] * pos_counts, minlength=n_bins)
    pt_ap, pt_prec, pt_rec = _eval_from_bins(full_tot, full_pos)

    rng = np.random.default_rng(int(seed))
    boot_ap = np.empty(n_boot, dtype=np.float64)
    boot_prec = np.empty(n_boot, dtype=np.float64)
    boot_rec = np.empty(n_boot, dtype=np.float64)
    valid = 0
    for b in range(n_boot):
        draws = rng.integers(0, n_clusters, size=n_clusters)
        cw = np.bincount(draws, minlength=n_clusters).astype(np.float64)
        wc = cw[nz_c]
        btot = np.bincount(nz_b, weights=wc * tot_counts, minlength=n_bins)
        bpos = np.bincount(nz_b, weights=wc * pos_counts, minlength=n_bins)
        if bpos.sum() <= 0:
            continue
        ap, prec, rec = _eval_from_bins(btot, bpos)
        boot_ap[valid] = ap
        boot_prec[valid] = prec
        boot_rec[valid] = rec
        valid += 1

    if valid == 0:
        return {
            "n_sessions": int(len(y_arr)),
            "n_clusters": int(n_clusters),
            "n_boot": 0,
            "point": {"pr_auc": round(pt_ap, 6), "precision": round(pt_prec, 6), "recall": round(pt_rec, 6)},
            "ci95": None,
        }

    ap_s = boot_ap[:valid]
    pr_s = boot_prec[:valid]
    rc_s = boot_rec[:valid]
    return {
        "n_sessions": int(len(y_arr)),
        "n_clusters": int(n_clusters),
        "n_boot": int(valid),
        "point": {"pr_auc": round(pt_ap, 6), "precision": round(pt_prec, 6), "recall": round(pt_rec, 6)},
        "ci95": {
            "pr_auc": [round(float(np.quantile(ap_s, 0.025)), 6), round(float(np.quantile(ap_s, 0.975)), 6)],
            "precision": [round(float(np.quantile(pr_s, 0.025)), 6), round(float(np.quantile(pr_s, 0.975)), 6)],
            "recall": [round(float(np.quantile(rc_s, 0.025)), 6), round(float(np.quantile(rc_s, 0.975)), 6)],
        },
        "std": {
            "pr_auc": round(float(np.std(ap_s, ddof=1)), 6) if valid > 1 else 0.0,
            "precision": round(float(np.std(pr_s, ddof=1)), 6) if valid > 1 else 0.0,
            "recall": round(float(np.std(rc_s, ddof=1)), 6) if valid > 1 else 0.0,
        },
    }


def _prepare_cluster_scorer_index(
    scores: Sequence[float],
    labels: np.ndarray,
    c_idx: np.ndarray,
    n_clusters: int,
) -> tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    s_arr = np.asarray(scores, dtype=np.float64)
    uniq = np.unique(s_arr)[::-1]
    n_bins = int(len(uniq))
    bin_idx = (n_bins - 1) - np.searchsorted(uniq[::-1], s_arr)
    pair_ids = c_idx * n_bins + bin_idx
    order = np.argsort(pair_ids)
    sorted_pairs = pair_ids[order]
    sorted_y = labels[order]
    uniq_pairs, first_idx = np.unique(sorted_pairs, return_index=True)
    tot_c = np.diff(np.append(first_idx, len(sorted_pairs))).astype(np.float64)
    pos_c = np.add.reduceat(sorted_y, first_idx).astype(np.float64)
    return n_bins, uniq_pairs // n_bins, uniq_pairs % n_bins, tot_c, pos_c


def _eval_bins_fast(tot_b: np.ndarray, pos_b: np.ndarray, budget: float) -> tuple[float, float, float]:
    tot_sum = float(tot_b.sum())
    pos_sum = float(pos_b.sum())
    if tot_sum <= 0.0 or pos_sum <= 0.0:
        return (0.0, 0.0, 0.0)
    cum_tot = np.cumsum(tot_b)
    cum_pos = np.cumsum(pos_b)
    mask = tot_b > 0
    c_tot = cum_tot[mask]
    c_pos = cum_pos[mask]
    recs = c_pos / pos_sum
    precs = c_pos / c_tot
    prev = np.concatenate(([0.0], recs[:-1]))
    ap = float(np.sum((recs - prev) * precs))
    k = min(int(round(tot_sum)), math.ceil(float(budget) * tot_sum))
    pos_before = cum_pos - pos_b
    cum_before = cum_tot - tot_b
    boundary = int(np.searchsorted(cum_tot, k, side="left"))
    rem = k - cum_before[boundary]
    tp = float(pos_before[boundary] + pos_b[boundary] * (rem / tot_b[boundary])) if tot_b[boundary] > 0 else float(pos_before[boundary])
    return (ap, tp / k if k > 0 else 0.0, tp / pos_sum)


def paired_cluster_bootstrap_delta(
    scores_a: Sequence[float],
    scores_b: Sequence[float],
    labels: Sequence[int],
    visitor_ids: Sequence[str],
    *,
    budget: float = 0.10,
    n_boot: int = 2000,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Paired cluster bootstrap (A - B) grouped by visitor_id with exact shared cluster draws."""
    if not (len(scores_a) == len(scores_b) == len(labels) == len(visitor_ids)) or not len(labels):
        raise ValueError("All inputs must be non-empty and equal length.")
    y_arr = np.asarray(labels, dtype=np.int64)
    cluster_map: dict[str, int] = {}
    c_idx = np.empty(len(visitor_ids), dtype=np.int64)
    for i, vid in enumerate(visitor_ids):
        cid = cluster_map.get(vid)
        if cid is None:
            cid = len(cluster_map)
            cluster_map[vid] = cid
        c_idx[i] = cid
    n_clusters = len(cluster_map)

    n_bins_a, nzc_a, nzb_a, tot_a, pos_a = _prepare_cluster_scorer_index(scores_a, y_arr, c_idx, n_clusters)
    n_bins_b, nzc_b, nzb_b, tot_b, pos_b = _prepare_cluster_scorer_index(scores_b, y_arr, c_idx, n_clusters)

    w_ones = np.ones(n_clusters, dtype=np.float64)
    pt_a = _eval_bins_fast(
        np.bincount(nzb_a, weights=w_ones[nzc_a] * tot_a, minlength=n_bins_a),
        np.bincount(nzb_a, weights=w_ones[nzc_a] * pos_a, minlength=n_bins_a),
        budget,
    )
    pt_b = _eval_bins_fast(
        np.bincount(nzb_b, weights=w_ones[nzc_b] * tot_b, minlength=n_bins_b),
        np.bincount(nzb_b, weights=w_ones[nzc_b] * pos_b, minlength=n_bins_b),
        budget,
    )

    rng = np.random.default_rng(int(seed))
    d_ap = np.empty(n_boot, dtype=np.float64)
    d_pr = np.empty(n_boot, dtype=np.float64)
    d_rc = np.empty(n_boot, dtype=np.float64)
    valid = 0
    for _ in range(n_boot):
        draws = rng.integers(0, n_clusters, size=n_clusters)
        cw = np.bincount(draws, minlength=n_clusters).astype(np.float64)
        wa = cw[nzc_a]
        wb = cw[nzc_b]
        bpos_a = np.bincount(nzb_a, weights=wa * pos_a, minlength=n_bins_a)
        if bpos_a.sum() <= 0:
            continue
        btot_a = np.bincount(nzb_a, weights=wa * tot_a, minlength=n_bins_a)
        btot_b = np.bincount(nzb_b, weights=wb * tot_b, minlength=n_bins_b)
        bpos_b = np.bincount(nzb_b, weights=wb * pos_b, minlength=n_bins_b)
        ma = _eval_bins_fast(btot_a, bpos_a, budget)
        mb = _eval_bins_fast(btot_b, bpos_b, budget)
        d_ap[valid] = ma[0] - mb[0]
        d_pr[valid] = ma[1] - mb[1]
        d_rc[valid] = ma[2] - mb[2]
        valid += 1

    if valid == 0:
        return {"n_boot": 0, "delta": None}

    def _summ(arr: np.ndarray, pt: float) -> dict[str, Any]:
        lo = float(np.quantile(arr, 0.025))
        hi = float(np.quantile(arr, 0.975))
        return {
            "delta": round(pt, 6),
            "ci95": [round(lo, 6), round(hi, 6)],
            "ci95_excludes_zero": bool((lo > 0.0 and hi > 0.0) or (lo < 0.0 and hi < 0.0)),
        }

    return {
        "n_clusters": int(n_clusters),
        "n_boot": int(valid),
        "pr_auc": _summ(d_ap[:valid], pt_a[0] - pt_b[0]),
        "precision_10pct": _summ(d_pr[:valid], pt_a[1] - pt_b[1]),
        "recall_10pct": _summ(d_rc[:valid], pt_a[2] - pt_b[2]),
    }


def classify_client_families(X: np.ndarray) -> tuple[list[str], int]:
    """Assign each row to a disjoint SSH client family label."""
    i_open = S3_PRECMD_FEATURES.index("s1_is_openssh")
    i_lib = S3_PRECMD_FEATURES.index("s1_is_libssh")
    i_para = S3_PRECMD_FEATURES.index("s1_is_paramiko")
    i_go = S3_PRECMD_FEATURES.index("s1_is_go")
    families: list[str] = []
    multi_count = 0
    for row in X:
        flags = [
            ("OpenSSH", int(row[i_open] > 0)),
            ("libssh", int(row[i_lib] > 0)),
            ("Paramiko", int(row[i_para] > 0)),
            ("Go", int(row[i_go] > 0)),
        ]
        active = [name for name, val in flags if val == 1]
        if len(active) > 1:
            multi_count += 1
            families.append("+".join(active))
        elif len(active) == 1:
            families.append(active[0])
        else:
            families.append("Unknown")
    return families, multi_count


def evaluate_client_family_subgroups(
    X: np.ndarray,
    y: np.ndarray,
    scores: Sequence[float],
    visitor_ids: Sequence[str],
    *,
    budget: float = 0.10,
    n_boot: int = 1000,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Evaluate ranking, prevalence, error counts, and global-budget share per SSH client family."""
    families, multi_count = classify_client_families(X)
    s_arr = np.asarray(scores, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.int64)
    n_total = len(y_arr)
    total_pos = int(y_arr.sum())

    # Global top-budget allocation per row (expected fractional selection weights in [0, 1])
    k_global = min(n_total, math.ceil(float(budget) * n_total))
    bins: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for sc, lbl in zip(s_arr.tolist(), y_arr.tolist()):
        bins[sc][0] += 1
        bins[sc][1] += lbl
    rem = k_global
    score_sel_prob: dict[float, float] = {}
    for sc in sorted(bins, reverse=True):
        cnt = bins[sc][0]
        if rem <= 0:
            score_sel_prob[sc] = 0.0
        elif rem >= cnt:
            score_sel_prob[sc] = 1.0
            rem -= cnt
        else:
            score_sel_prob[sc] = rem / cnt
            rem = 0
    row_sel_weight = np.array([score_sel_prob[float(sc)] for sc in s_arr], dtype=np.float64)

    family_order = ["Go", "libssh", "OpenSSH", "Paramiko", "Unknown"]
    extra = sorted({f for f in families if f not in family_order})
    results: dict[str, Any] = {}
    for fam in family_order + extra:
        idx = [i for i, f in enumerate(families) if f == fam]
        if not idx:
            results[fam] = {"n_sessions": 0, "present": False}
            continue
        idx_arr = np.asarray(idx, dtype=np.int64)
        sub_y = y_arr[idx_arr]
        sub_s = s_arr[idx_arr]
        sub_v = [visitor_ids[i] for i in idx]
        n_sub = int(len(sub_y))
        n_pos = int(sub_y.sum())
        n_neg = n_sub - n_pos
        n_vis = len(set(sub_v))
        low_sample = bool(n_vis < 30 or n_pos < 20 or n_neg < 20)

        global_sel = float(row_sel_weight[idx_arr].sum())
        global_tp = float((row_sel_weight[idx_arr] * sub_y).sum())
        global_fp = global_sel - global_tp
        global_fn = float(n_pos) - global_tp

        sub_entry: dict[str, Any] = {
            "present": True,
            "n_sessions": n_sub,
            "session_share": round(n_sub / n_total, 6),
            "n_visitors": n_vis,
            "n_positives": n_pos,
            "n_negatives": n_neg,
            "prevalence": round(n_pos / n_sub, 6),
            "prevalence_wilson_ci95": list(wilson_ci(n_pos, n_sub)),
            "statistically_meaningful_ranking": not low_sample and n_pos > 0 and n_neg > 0,
            "score_distribution": {
                "min": round(float(np.min(sub_s)), 6),
                "p10": round(float(np.quantile(sub_s, 0.10)), 6),
                "p50": round(float(np.quantile(sub_s, 0.50)), 6),
                "mean": round(float(np.mean(sub_s)), 6),
                "p90": round(float(np.quantile(sub_s, 0.90)), 6),
                "max": round(float(np.max(sub_s)), 6),
                "unique_scores": int(len(np.unique(sub_s))),
            },
            "global_top10_impact": {
                "expected_selected": round(global_sel, 2),
                "selection_share_of_budget": round(global_sel / k_global, 6) if k_global else 0.0,
                "tp": round(global_tp, 2),
                "fp": round(global_fp, 2),
                "fn": round(global_fn, 2),
                "within_family_recall_at_global_cutoff": round(global_tp / n_pos, 6) if n_pos else None,
                "within_family_precision_at_global_cutoff": round(global_tp / global_sel, 6) if global_sel > 0 else None,
                "share_of_total_positives": round(n_pos / total_pos, 6) if total_pos else 0.0,
            },
        }
        if n_pos > 0 and n_neg > 0:
            m10 = metrics_at_budget(sub_s.tolist(), sub_y.tolist(), float(budget))
            cb = cluster_bootstrap_metrics(
                sub_s, sub_y, sub_v, budget=float(budget), n_boot=n_boot, seed=seed
            )
            sub_entry["within_family_ranking"] = {
                "pr_auc": cb["point"]["pr_auc"],
                "pr_auc_cluster_ci95": cb["ci95"]["pr_auc"] if cb["ci95"] else None,
                "precision_10pct": m10["precision"],
                "precision_10pct_cluster_ci95": cb["ci95"]["precision"] if cb["ci95"] else None,
                "recall_10pct": m10["recall"],
                "recall_10pct_cluster_ci95": cb["ci95"]["recall"] if cb["ci95"] else None,
                "tp_10pct": m10["tp"],
                "fp_10pct": m10["fp"],
                "fn_10pct": m10["fn"],
                "selected_sessions_10pct": m10["selected_sessions"],
            }
        else:
            sub_entry["within_family_ranking"] = {
                "pr_auc": None,
                "reason": "single_class_subgroup",
            }
        results[fam] = sub_entry

    return {"multi_family_row_count": multi_count, "subgroups": results}


def run_feature_ablations(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    X_test: np.ndarray,
    y_test: np.ndarray,
    *,
    frozen_model: Any,
    hyperparameters: Mapping[str, Any],
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Train ablation variants on X_train only (masking dropped columns to 0.0) and evaluate."""
    feat_idx = {name: i for i, name in enumerate(S3_PRECMD_FEATURES)}
    ablation_defs: dict[str, list[str]] = {
        "Full_frozen_candidate": list(S3_PRECMD_FEATURES),
        "Ablation_no_client_family": [
            f for f in S3_PRECMD_FEATURES
            if f not in {"s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go"}
        ],
        "Ablation_no_ver_len": [f for f in S3_PRECMD_FEATURES if f != "s1_ver_len"],
        "Ablation_no_handshake_counts": [
            f for f in S3_PRECMD_FEATURES
            if f not in {"s1_kex_count", "s1_cipher_count", "s1_mac_count", "s1_comp_count"}
        ],
        "Ablation_behavioral_only": ["s2_failed_logins", "pre_pty"],
        "Ablation_behavioral_plus_hassh": ["s1_has_hassh", "s2_failed_logins", "pre_pty"],
        "Ablation_only_ver_len": ["s1_ver_len"],
        "Ablation_only_kex_count": ["s1_kex_count"],
    }

    def _mask(X: np.ndarray, kept: list[str]) -> np.ndarray:
        masked = np.zeros_like(X, dtype=np.float64)
        for name in kept:
            idx = feat_idx[name]
            masked[:, idx] = X[:, idx]
        return masked

    def _eval_split(scores: list[float], y: np.ndarray) -> dict[str, Any]:
        y_l = y.tolist()
        m10 = metrics_at_budget(scores, y_l, 0.10)
        cal = compute_calibration_metrics(scores, y_l)
        return {
            "pr_auc": round(pr_auc_score(scores, y_l), 6),
            "precision_10pct": m10["precision"],
            "recall_10pct": m10["recall"],
            "f1_10pct": m10["f1_score"],
            "tp_10pct": m10["tp"],
            "fp_10pct": m10["fp"],
            "fn_10pct": m10["fn"],
            "unique_scores": int(len(set(scores))),
            "brier_score": cal["brier_score"],
            "ece": cal["ece"],
        }

    out: dict[str, Any] = {}
    scores_by_ablation: dict[str, dict[str, list[float]]] = {}
    for name, kept in ablation_defs.items():
        if name == "Full_frozen_candidate":
            s_val = frozen_model.predict_proba(X_val)
            s_test = frozen_model.predict_proba(X_test)
            imp = dict(zip(S3_PRECMD_FEATURES, frozen_model.feature_importances_))
        else:
            Xtr_m = _mask(X_train, kept)
            Xva_m = _mask(X_val, kept)
            Xte_m = _mask(X_test, kept)
            mdl = NumpyGradientBoostingClassifier(
                n_estimators=int(hyperparameters.get("n_estimators", 50)),
                learning_rate=float(hyperparameters.get("learning_rate", 0.08)),
                max_depth=int(hyperparameters.get("max_depth", 3)),
                min_samples_leaf=int(hyperparameters.get("min_samples_leaf", 25)),
                l2_regularization=float(hyperparameters.get("l2_regularization", 10.0)),
                class_weight=hyperparameters.get("class_weight"),
                seed=int(seed),
            )
            mdl.fit(Xtr_m, y_train)
            # Guard: dropped columns must receive zero importance.
            for fname in S3_PRECMD_FEATURES:
                if fname not in kept and mdl.feature_importances_[feat_idx[fname]] != 0.0:
                    raise AssertionError(f"Masked feature {fname} leaked into {name}")
            s_val = mdl.predict_proba(Xva_m)
            s_test = mdl.predict_proba(Xte_m)
            imp = dict(zip(S3_PRECMD_FEATURES, mdl.feature_importances_))

        scores_by_ablation[name] = {"validation": s_val, "test": s_test}
        out[name] = {
            "kept_features": kept,
            "dropped_features": [f for f in S3_PRECMD_FEATURES if f not in kept],
            "feature_importances": imp,
            "validation": _eval_split(s_val, y_val),
            "test": _eval_split(s_test, y_test),
        }

    return {"ablations": out, "scores": scores_by_ablation}


def fit_logistic_recalibration(
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    fit_slope: bool = True,
    max_iter: int = 50,
    l2: float = 1e-2,
) -> dict[str, float]:
    """Fit logistic calibration model logit(y_hat) = intercept + slope * logit(p) via damped Newton-IRLS."""
    p = np.clip(np.asarray(scores, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    y = np.asarray(labels, dtype=np.float64)
    z = np.log(p / (1.0 - p))

    if not fit_slope:
        intercept = 0.0
        for _ in range(max_iter):
            eta = np.clip(intercept + z, -20.0, 20.0)
            q = 1.0 / (1.0 + np.exp(-eta))
            g = float(np.sum(q - y)) + l2 * intercept
            h = float(np.sum(np.maximum(q * (1.0 - q), 1e-9))) + l2
            step = max(-2.0, min(2.0, g / h))
            intercept -= step
            if abs(step) < 1e-7:
                break
        return {"intercept": round(float(intercept), 6), "slope": 1.0}

    beta = np.array([0.0, 1.0], dtype=np.float64)
    X_des = np.column_stack([np.ones_like(z), z])
    for _ in range(max_iter):
        eta = np.clip(X_des @ beta, -20.0, 20.0)
        q = 1.0 / (1.0 + np.exp(-eta))
        w = np.maximum(q * (1.0 - q), 1e-9)
        grad = X_des.T @ (q - y) + l2 * (beta - np.array([0.0, 1.0]))
        hess = (X_des.T * w) @ X_des + l2 * np.eye(2)
        step = np.linalg.solve(hess, grad)
        norm = float(np.max(np.abs(step)))
        if norm > 2.0:
            step = step * (2.0 / norm)
        beta -= step
        if norm < 1e-7:
            break
    return {"intercept": round(float(beta[0]), 6), "slope": round(float(beta[1]), 6)}


def apply_logistic_recalibration(
    scores: Sequence[float],
    *,
    intercept: float,
    slope: float,
    prior_odds_shift: float = 0.0,
) -> list[float]:
    """Apply previously fitted logistic calibration parameters + optional prior-odds log shift."""
    p = np.clip(np.asarray(scores, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    z = np.log(p / (1.0 - p))
    eta = np.clip(float(intercept) + float(slope) * z + float(prior_odds_shift), -20.0, 20.0)
    return (1.0 / (1.0 + np.exp(-eta))).tolist()


def _reliability_bins(scores: Sequence[float], labels: Sequence[int], n_bins: int = 10) -> dict[str, Any]:
    s = np.clip(np.asarray(scores, dtype=np.float64), 0.0, 1.0)
    y = np.asarray(labels, dtype=np.float64)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    rows: list[dict[str, Any]] = []
    ece = 0.0
    n = len(y)
    for b in range(n_bins):
        lo = float(edges[b])
        hi = float(edges[b + 1])
        mask = (s >= lo) & (s <= hi) if b == n_bins - 1 else (s >= lo) & (s < hi)
        cnt = int(mask.sum())
        if cnt == 0:
            continue
        mp = float(s[mask].mean())
        obs = float(y[mask].mean())
        gap = abs(mp - obs)
        ece += (cnt / n) * gap
        rows.append({
            "bin": f"[{lo:.1f}, {hi:.1f}{']' if b == n_bins - 1 else ')'}",
            "count": cnt,
            "mean_pred": round(mp, 6),
            "observed_rate": round(obs, 6),
            "abs_gap": round(gap, 6),
        })
    return {"ece_uniform": round(ece, 6), "bins": rows}


def _evaluate_calibration_snapshot(
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    n_bins: int = 10,
) -> dict[str, Any]:
    s = np.clip(np.asarray(scores, dtype=np.float64), 0.0, 1.0)
    y = np.asarray(labels, dtype=np.float64)
    p_obs = float(y.mean())
    brier = float(np.mean((s - y) ** 2))
    const_brier = p_obs * (1.0 - p_obs)
    bss = 1.0 - (brier / const_brier) if const_brier > 0 else 0.0
    cal_free = fit_logistic_recalibration(s, labels, fit_slope=True)
    cal_citl = fit_logistic_recalibration(s, labels, fit_slope=False)
    rel = _reliability_bins(s, labels, n_bins=n_bins)
    return {
        "n_sessions": int(len(y)),
        "observed_prevalence": round(p_obs, 6),
        "mean_predicted_prob": round(float(s.mean()), 6),
        "mean_pred_minus_obs": round(float(s.mean()) - p_obs, 6),
        "brier_score": round(brier, 6),
        "constant_prevalence_brier": round(const_brier, 6),
        "brier_skill_score_vs_const": round(bss, 6),
        "ece_10bin": rel["ece_uniform"],
        "calibration_intercept_free": cal_free["intercept"],
        "calibration_slope_free": cal_free["slope"],
        "calibration_in_the_large_logit_offset": cal_citl["intercept"],
        "reliability_bins": rel["bins"],
        "pr_auc": round(pr_auc_score(s.tolist(), np.asarray(labels, dtype=np.int64).tolist()), 6),
    }


def fit_leakfree_calibrators(
    scores_val: Sequence[float],
    y_val: Sequence[int],
    *,
    train_prevalence: float,
    historical_prior: float = HISTORICAL_EXP0_POSITIVE_RATE,
) -> dict[str, Any]:
    """Fit post-hoc calibrators using ONLY non-test labels (validation and historical priors)."""
    val_prev = float(np.mean(y_val))
    platt_val = fit_logistic_recalibration(scores_val, y_val, fit_slope=True)
    # Prior-odds adjustment relative to validation prevalence, using only external non-test priors.
    val_odds = val_prev / (1.0 - val_prev)
    shift_exp0 = math.log((historical_prior / (1.0 - historical_prior)) / val_odds)
    prior_grid = {
        "historical_exp0_8.55pct": float(historical_prior),
        "hypothetical_5pct": 0.05,
        "hypothetical_3pct": 0.03,
        "hypothetical_1pct": 0.01,
    }
    return {
        "fitted_on": "validation_only",
        "val_prevalence": round(val_prev, 6),
        "train_prevalence": round(float(train_prevalence), 6),
        "val_platt_params": platt_val,
        "historical_exp0_shift": round(shift_exp0, 6),
        "prior_grid": prior_grid,
    }


def apply_fitted_calibrators_to_test(
    calibrator_bundle: Mapping[str, Any],
    scores_test: Sequence[float],
) -> dict[str, list[float]]:
    """Apply pre-fitted validation calibrators and prior-odds shifts without reading y_test."""
    platt = calibrator_bundle["val_platt_params"]
    val_prev = float(calibrator_bundle["val_prevalence"])
    val_odds = val_prev / (1.0 - val_prev)
    outputs: dict[str, list[float]] = {
        "uncalibrated_frozen": [float(v) for v in scores_test],
        "validation_platt": apply_logistic_recalibration(
            scores_test, intercept=float(platt["intercept"]), slope=float(platt["slope"]), prior_odds_shift=0.0
        ),
    }
    for name, pi in calibrator_bundle["prior_grid"].items():
        shift = math.log((float(pi) / (1.0 - float(pi))) / val_odds)
        outputs[f"val_platt_plus_prior_{name}"] = apply_logistic_recalibration(
            scores_test, intercept=float(platt["intercept"]), slope=float(platt["slope"]), prior_odds_shift=shift
        )
    return outputs


def audit_probability_calibration(
    scores_val: Sequence[float],
    y_val: Sequence[int],
    scores_test: Sequence[float],
    y_test: Sequence[int],
    *,
    train_prevalence: float,
    historical_prior: float = HISTORICAL_EXP0_POSITIVE_RATE,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Audit raw calibration drift and evaluate leak-free validation-fitted recalibration."""
    raw_val = _evaluate_calibration_snapshot(scores_val, y_val, n_bins=n_bins)
    raw_test = _evaluate_calibration_snapshot(scores_test, y_test, n_bins=n_bins)
    # Also evaluate train-prevalence constant baseline on test Brier for completeness.
    y_t = np.asarray(y_test, dtype=np.float64)
    train_const_test_brier = float(np.mean((float(train_prevalence) - y_t) ** 2))

    bundle = fit_leakfree_calibrators(
        scores_val, y_val, train_prevalence=train_prevalence, historical_prior=historical_prior
    )
    recal_test_scores = apply_fitted_calibrators_to_test(bundle, scores_test)
    recal_eval = {
        name: _evaluate_calibration_snapshot(sc, y_test, n_bins=n_bins)
        for name, sc in recal_test_scores.items()
    }
    return {
        "raw_validation": raw_val,
        "raw_test": raw_test,
        "train_const_prevalence_test_brier": round(train_const_test_brier, 6),
        "calibration_drift": {
            "prevalence_shift_val_to_test": round(raw_test["observed_prevalence"] - raw_val["observed_prevalence"], 6),
            "mean_pred_shift_val_to_test": round(raw_test["mean_predicted_prob"] - raw_val["mean_predicted_prob"], 6),
            "ece_shift_val_to_test": round(raw_test["ece_10bin"] - raw_val["ece_10bin"], 6),
            "brier_shift_val_to_test": round(raw_test["brier_score"] - raw_val["brier_score"], 6),
        },
        "leakfree_calibrator_spec": bundle,
        "test_offline_calibration_experiments": recal_eval,
    }


def extract_session_sensor_map(
    archive_path: Path,
    target_sessions: set[str],
    *,
    salt: bytes = DEFAULT_DATASET_SALT,
) -> dict[str, str]:
    """Extract {session_key: sensor} from one Cowrie .json.gz archive for target pseudonymized session keys."""
    mapping: dict[str, str] = {}
    if not archive_path.exists() or not target_sessions:
        return mapping
    with gzip.open(archive_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if "session.connect" not in line:
                continue
            row = json.loads(line)
            if row.get("eventid") == "cowrie.session.connect":
                raw_sid = str(row.get("session") or "").strip()
                if not raw_sid:
                    continue
                sensor = str(row.get("sensor") or "").strip()
                pseudo_session = derive_visitor_id(f"precmd_session:{sensor}:{raw_sid}", salt)
                if pseudo_session in target_sessions:
                    mapping[pseudo_session] = sensor or "MISSING"
                elif raw_sid in target_sessions:
                    mapping[raw_sid] = sensor or "MISSING"
    return mapping


def _smd(mean_a: float, std_a: float, mean_b: float, std_b: float) -> float:
    pooled = math.sqrt(0.5 * (std_a * std_a + std_b * std_b))
    return round((mean_a - mean_b) / pooled, 4) if pooled > 1e-12 else 0.0


def evaluate_temporal_and_collection_robustness(
    split_payloads: Mapping[str, dict[str, Any]],
    *,
    frozen_model: Any,
    raw_archive_dir: Path | None = None,
) -> dict[str, Any]:
    """Analyze chronological day-to-day drift and multi-sensor heterogeneity."""
    train_X = split_payloads["train"]["X"]
    train_means = train_X.mean(axis=0)
    train_stds = train_X.std(axis=0)

    daily: dict[str, Any] = {}
    for split_name in ["train", "validation", "test"]:
        pl = split_payloads[split_name]
        X = pl["X"]
        y = pl["y"]
        rows = pl["rows"]
        scores = frozen_model.predict_proba(X)
        m10 = metrics_at_budget(scores, y.tolist(), 0.10)
        m05 = metrics_at_budget(scores, y.tolist(), 0.05)
        cal = compute_calibration_metrics(scores, y.tolist())
        families, _ = classify_client_families(X)
        fam_counts = Counter(families)
        cutoff_counts = Counter(str(r.get("cutoff_event") or "MISSING") for r in rows)
        day_vals = sorted({str(r.get("day")) for r in rows})
        feat_drift = {}
        for j, fname in enumerate(S3_PRECMD_FEATURES):
            col = X[:, j]
            mu = float(col.mean())
            sd = float(col.std())
            feat_drift[fname] = {
                "mean": round(mu, 4),
                "std": round(sd, 4),
                "smd_vs_train": _smd(mu, sd, float(train_means[j]), float(train_stds[j])),
            }
        daily[split_name] = {
            "days": day_vals,
            "is_in_sample_train_reference": (split_name == "train"),
            "n_sessions": int(len(y)),
            "n_visitors": len({str(r["visitor_id"]) for r in rows}),
            "n_positives": int(y.sum()),
            "prevalence": round(float(y.mean()), 6),
            "pr_auc": round(pr_auc_score(scores, y.tolist()), 6),
            "precision_5pct": m05["precision"],
            "recall_5pct": m05["recall"],
            "precision_10pct": m10["precision"],
            "recall_10pct": m10["recall"],
            "brier_score": cal["brier_score"],
            "ece": cal["ece"],
            "client_family_shares": {k: round(v / len(y), 6) for k, v in sorted(fam_counts.items())},
            "cutoff_breakdown": {
                k: {
                    "count": int(v),
                    "share": round(v / len(y), 6),
                }
                for k, v in sorted(cutoff_counts.items())
            },
            "feature_drift_vs_train": feat_drift,
        }

    # Sensor-level collection robustness using actual day raw logs if present locally.
    sensor_analysis: dict[str, Any] = {"available": False, "splits": {}}
    if raw_archive_dir is not None and Path(raw_archive_dir).exists():
        split_to_file = {
            "train": "2025-07-07.json.gz",
            "validation": "2025-08-03.json.gz",
            "test": "2025-08-09.json.gz",
        }
        any_mapped = False
        for split_name, fname in split_to_file.items():
            fpath = Path(raw_archive_dir) / fname
            if not fpath.exists():
                continue
            pl = split_payloads[split_name]
            rows = pl["rows"]
            y = pl["y"]
            scores = np.asarray(frozen_model.predict_proba(pl["X"]), dtype=np.float64)
            target_keys = {str(r["session_key"]) for r in rows}
            sess_to_sensor = extract_session_sensor_map(fpath, target_keys)
            by_sensor: dict[str, list[int]] = defaultdict(list)
            for i, r in enumerate(rows):
                s_id = sess_to_sensor.get(str(r["session_key"]), "UNMAPPED")
                by_sensor[s_id].append(i)
            any_mapped = any_mapped or (len(sess_to_sensor) > 0)
            active_100 = {s: idxs for s, idxs in by_sensor.items() if len(idxs) >= 100 and s != "UNMAPPED"}
            prevs = [float(y[idxs].mean()) for idxs in active_100.values()]
            pr_aucs = [
                pr_auc_score(scores[idxs].tolist(), y[idxs].tolist())
                for idxs in active_100.values()
                if 0 < int(y[idxs].sum()) < len(idxs)
            ]
            top5 = sorted(by_sensor.items(), key=lambda kv: -len(kv[1]))[:5]
            top5_stats = []
            for s_id, idxs in top5:
                sub_y = y[idxs]
                sub_s = scores[idxs]
                sub_m10 = metrics_at_budget(sub_s.tolist(), sub_y.tolist(), 0.10)
                no_cut = sum(1 for i in idxs if rows[i].get("cutoff_event") == "NO_POST_S3_CUTOFF")
                top5_stats.append({
                    "sensor": s_id,
                    "n_sessions": len(idxs),
                    "positives": int(sub_y.sum()),
                    "prevalence": round(float(sub_y.mean()), 6),
                    "no_post_s3_cutoff_rate": round(no_cut / len(idxs), 6),
                    "pr_auc": round(pr_auc_score(sub_s.tolist(), sub_y.tolist()), 6) if 0 < int(sub_y.sum()) < len(idxs) else None,
                    "precision_10pct": sub_m10["precision"],
                    "recall_10pct": sub_m10["recall"],
                })
            sensor_analysis["splits"][split_name] = {
                "mapped_sessions": len(sess_to_sensor),
                "total_sessions": len(rows),
                "unique_sensors": len([s for s in by_sensor if s != "UNMAPPED"]),
                "sensors_ge_100_sessions": len(active_100),
                "prevalence_quantiles_ge100": {
                    "min": round(float(min(prevs)), 6) if prevs else None,
                    "p25": round(float(np.quantile(prevs, 0.25)), 6) if prevs else None,
                    "median": round(float(np.median(prevs)), 6) if prevs else None,
                    "p75": round(float(np.quantile(prevs, 0.75)), 6) if prevs else None,
                    "max": round(float(max(prevs)), 6) if prevs else None,
                },
                "pr_auc_quantiles_ge100": {
                    "count_with_both_classes": len(pr_aucs),
                    "min": round(float(min(pr_aucs)), 6) if pr_aucs else None,
                    "p25": round(float(np.quantile(pr_aucs, 0.25)), 6) if pr_aucs else None,
                    "median": round(float(np.median(pr_aucs)), 6) if pr_aucs else None,
                    "p75": round(float(np.quantile(pr_aucs, 0.75)), 6) if pr_aucs else None,
                    "max": round(float(max(pr_aucs)), 6) if pr_aucs else None,
                },
                "top5_sensors": top5_stats,
            }
        sensor_analysis["available"] = any_mapped

    return {
        "temporal_data_limitation": (
            "Only 3 daily raw archives (2025-07-07 train, 2025-08-03 validation, 2025-08-09 test) "
            "are restored locally. Multi-week consecutive daily rolling evaluation is unavailable "
            "without downloading additional Zenodo daily archives."
        ),
        "daily_chronological": daily,
        "sensor_collection_robustness": sensor_analysis,
    }


def evaluate_baselines_and_paired_uncertainty(
    repo_root: Path,
    split_payloads: Mapping[str, dict[str, Any]],
    ablation_scores: Mapping[str, Mapping[str, list[float]]],
    *,
    train_prevalence: float,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    n_boot: int = 2000,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Compare frozen candidate against all Sprint 13 models, rules, baselines & ablations."""
    lr_model, _ = load_candidate_model(repo_root / "models/candidates/s3_precmd_v2/logistic_regression_candidate.json")
    rf_model, _ = load_candidate_model(repo_root / "models/candidates/s3_precmd_v2/random_forest_candidate.json")
    gbdt_model, _ = load_candidate_model(repo_root / "models/candidates/s3_precmd_v2/selected_candidate.json")

    kex_i = S3_PRECMD_FEATURES.index("s1_kex_count")
    lib_i = S3_PRECMD_FEATURES.index("s1_is_libssh")
    fail_i = S3_PRECMD_FEATURES.index("s2_failed_logins")

    comparison: dict[str, Any] = {}
    for split_name in ["validation", "test"]:
        pl = split_payloads[split_name]
        X = pl["X"]
        y = pl["y"]
        y_list = y.tolist()
        v_ids = [str(r["visitor_id"]) for r in pl["rows"]]
        n = len(y_list)

        scorers: dict[str, list[float]] = {
            "GBDT_50t_d3_lr0.08_unbal": gbdt_model.predict_proba(X),
            "LR_C0.1_unbalanced": lr_model.predict_proba(X),
            "RF_40t_d5_unbalanced": rf_model.predict_proba(X),
            "Rule_S1_kex_count": X[:, kex_i].astype(np.float64).tolist(),
            "Rule_composite_libssh_or_failed": (
                ((X[:, lib_i] > 0) | (X[:, fail_i] > 0)).astype(np.float64).tolist()
            ),
            "Baseline_constant_prevalence": [float(train_prevalence)] * n,
            "Baseline_R0_random": score_r0_random(n, seed=seed),
            "Ablation_no_client_family": list(ablation_scores["Ablation_no_client_family"][split_name]),
            "Ablation_no_ver_len": list(ablation_scores["Ablation_no_ver_len"][split_name]),
            "Ablation_no_handshake_counts": list(ablation_scores["Ablation_no_handshake_counts"][split_name]),
            "Ablation_behavioral_plus_hassh": list(ablation_scores["Ablation_behavioral_plus_hassh"][split_name]),
            "Ablation_behavioral_only": list(ablation_scores["Ablation_behavioral_only"][split_name]),
        }

        ref_scores = scorers["GBDT_50t_d3_lr0.08_unbal"]
        split_out: dict[str, Any] = {}
        for name, sc in scorers.items():
            budget_map = {}
            for b in budgets:
                m = metrics_at_budget(sc, y_list, float(b))
                budget_map[f"{int(round(float(b) * 100))}%"] = {
                    "selected_sessions": m["selected_sessions"],
                    "precision": m["precision"],
                    "recall": m["recall"],
                    "f1_score": m["f1_score"],
                    "tp": m["tp"],
                    "fp": m["fp"],
                    "fn": m["fn"],
                }
            cb = cluster_bootstrap_metrics(sc, y, v_ids, budget=0.10, n_boot=n_boot, seed=seed)
            paired = (
                None
                if name == "GBDT_50t_d3_lr0.08_unbal"
                else paired_cluster_bootstrap_delta(
                    ref_scores, sc, y, v_ids, budget=0.10, n_boot=n_boot, seed=seed
                )
            )
            split_out[name] = {
                "pr_auc": round(pr_auc_score(sc, y_list), 6),
                "unique_scores": int(len(set(sc))),
                "budgets": budget_map,
                "cluster_bootstrap_10pct": cb,
                "paired_delta_gbdt_minus_scorer": paired,
            }
        comparison[split_name] = split_out
    return comparison


def assess_prospective_readiness(
    repo_root: Path = REPO_ROOT,
    *,
    db_path: Path | None = None,
    min_required_sessions: int = 500,
    min_required_positives: int = 50,
) -> dict[str, Any]:
    """Assess whether prospective SQLite snapshots + export support s3_precmd_v2 evaluation."""
    from analysis.prospective_s3_pipeline import REQUIRED_S3_FEATURE_NAMES, _evaluate_record_eligibility
    from gatekeeper.decision_api import CANONICAL_S3_FEATURE_KEYS

    target_db = Path(db_path) if db_path is not None else (Path(repo_root) / "gatekeeper/gatekeeper.db")
    schema_checks = {
        "gatekeeper_captures_all_12_s3_precmd_v2": set(S3_PRECMD_FEATURES).issubset(CANONICAL_S3_FEATURE_KEYS),
        "prospective_export_required_features": list(REQUIRED_S3_FEATURE_NAMES),
        "prospective_export_missing_s3_precmd_v2_features": [
            f for f in S3_PRECMD_FEATURES if f not in set(REQUIRED_S3_FEATURE_NAMES)
        ],
    }

    if not target_db.exists():
        return {
            "ready_for_prospective_validation": False,
            "db_path": str(target_db),
            "db_exists": False,
            "blockers": ["database_file_missing"],
            "schema_alignment": schema_checks,
        }

    blockers: list[str] = []
    if schema_checks["prospective_export_missing_s3_precmd_v2_features"]:
        blockers.append(
            "prospective_s3_pipeline.py export currently restricts output to legacy 9 REQUIRED_S3_FEATURE_NAMES "
            f"(drops {schema_checks['prospective_export_missing_s3_precmd_v2_features']})"
        )

    conn = sqlite3.connect(f"file:{target_db.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        has_snap_tbl = "s3_decision_snapshots" in tables
        has_out_tbl = "s3_session_outcomes" in tables
        if not has_snap_tbl or not has_out_tbl:
            blockers.append("sqlite_missing_prospective_tables (only legacy schema present)")
            return {
                "ready_for_prospective_validation": False,
                "db_path": str(target_db),
                "db_exists": True,
                "tables": sorted(tables),
                "has_prospective_tables": False,
                "total_snapshots": 0,
                "eligible_complete_s3_precmd_v2": 0,
                "blockers": blockers,
                "schema_alignment": schema_checks,
            }

        snapshots = [dict(r) for r in conn.execute("SELECT * FROM s3_decision_snapshots").fetchall()]
        outcomes = {
            r["session_key"]: dict(r)
            for r in conn.execute("SELECT * FROM s3_session_outcomes").fetchall()
        }
    finally:
        conn.close()

    total_snaps = len(snapshots)
    eligible_legacy = 0
    eligible_v2 = 0
    v2_positives = 0
    excluded_counts: Counter[str] = Counter()
    incomplete_or_interrupted = 0
    missing_v2_features = 0

    for snap in snapshots:
        out = outcomes.get(snap["session_key"])
        ok_legacy, reasons, parsed = _evaluate_record_eligibility(snap, out, ("LAB", "LIVE"))
        if not ok_legacy:
            for r in reasons:
                excluded_counts[r] += 1
            if "interrupted_session" in reasons or "incomplete_observation" in reasons or "missing_outcome" in reasons:
                incomplete_or_interrupted += 1
            continue
        eligible_legacy += 1
        assert parsed is not None and out is not None
        if all(f in parsed for f in S3_PRECMD_FEATURES):
            eligible_v2 += 1
            if int(out["value_label"]) == 1:
                v2_positives += 1
        else:
            missing_v2_features += 1
            excluded_counts["missing_s3_precmd_v2_features"] += 1

    if total_snaps == 0:
        blockers.append("zero_prospective_snapshots_collected")
    if eligible_v2 < min_required_sessions:
        blockers.append(f"insufficient_eligible_v2_sessions ({eligible_v2} < {min_required_sessions})")
    if v2_positives < min_required_positives:
        blockers.append(f"insufficient_v2_positives ({v2_positives} < {min_required_positives})")
    if missing_v2_features > 0:
        blockers.append(f"pre_sprint12_snapshots_missing_v2_features ({missing_v2_features})")

    return {
        "ready_for_prospective_validation": len(blockers) == 0,
        "db_path": str(target_db),
        "db_exists": True,
        "has_prospective_tables": True,
        "total_snapshots": total_snaps,
        "eligible_legacy_pipeline": eligible_legacy,
        "eligible_complete_s3_precmd_v2": eligible_v2,
        "eligible_v2_positives": v2_positives,
        "incomplete_or_interrupted_excluded": incomplete_or_interrupted,
        "missing_v2_features": missing_v2_features,
        "excluded_reason_counts": dict(excluded_counts),
        "schema_alignment": schema_checks,
        "blockers": blockers,
    }


def render_validation_markdown_report(results: Mapping[str, Any]) -> str:
    """Render concise factual Sprint 14 markdown report from computed JSON."""
    p1 = results["phase1_frozen_artifacts"]
    val_tie = results["phase2_tie_audit"]["validation"]
    tst_tie = results["phase2_tie_audit"]["test"]
    lines = [
        "# Sprint 14 — Independent Validation, Robustness & Generalization Report",
        "",
        f"- Generated UTC: `{results['generated_at_utc']}`",
        f"- Selected Candidate: `{p1['selected_candidate_name']}` (`{p1['selected_candidate_family']}`)",
        f"- Selected Candidate SHA-256: `{p1['selected_candidate_sha256']}`",
        f"- Original `models/model_s3.json` SHA-256: `{p1['original_model_sha256']}` (unchanged={p1['original_model_unchanged']})",
        f"- Schema: `{p1['schema_version']}` ({p1['feature_count']} features)",
        "",
        "## Phase 2 — Ranking & Tie-Handling Audit (10% Budget)",
        "",
        f"- Validation (`N={val_tie['total_sessions']:,}`, `k={val_tie['budgets']['10%']['k_limit']:,}`): "
        f"`unique_scores={val_tie['unique_scores']}`, grouped step PR-AUC=`{val_tie['pr_auc_audit']['independent_grouped_step_ap']:.6f}` "
        f"(repo diff=`{val_tie['pr_auc_audit']['abs_diff_repo_vs_grouped_step']:.2e}`)",
        f"- Test (`N={tst_tie['total_sessions']:,}`, `k={tst_tie['budgets']['10%']['k_limit']:,}`): "
        f"`unique_scores={tst_tie['unique_scores']}`, grouped step PR-AUC=`{tst_tie['pr_auc_audit']['independent_grouped_step_ap']:.6f}`, "
        f"deterministic sample AP=`{tst_tie['pr_auc_audit']['deterministic_sample_ap']:.6f}`",
    ]
    tb = tst_tie["budgets"]["10%"]["boundary_bin"]
    tr = tst_tie["budgets"]["10%"]["regimes"]
    lines.extend([
        f"- Test 10% boundary tie bin: score=`{tb['score']}`, count=`{tb['count']:,}`, positives=`{tb['positives']:,}` "
        f"(rate=`{tb['pos_rate']:.4f}`), slots needed=`{tb['slots_needed']:,}`, TP from tie bin=`{tb['fraction_of_tp_from_boundary_bin']:.4f}`",
        f"- Test Recall@10% regimes: fractional=`{tr['fractional_expected']['recall']:.4f}`, "
        f"optimistic=`{tr['optimistic_bound']['recall']:.4f}`, pessimistic=`{tr['pessimistic_bound']['recall']:.4f}`, "
        f"input_order=`{tr['deterministic_input_order']['recall']:.4f}`, "
        f"session_key_order=`{tr['deterministic_session_key_order']['recall']:.4f}`",
        "",
        "## Phase 3 — Feature Ablations (Test & Validation)",
        "",
        "| Variant | Val PR-AUC | Val R@10% | Test PR-AUC | Test P@10% | Test R@10% |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for name, ab in results["phase3_feature_ablations"].items():
        v, t = ab["validation"], ab["test"]
        lines.append(
            f"| `{name}` | {v['pr_auc']:.4f} | {v['recall_10pct']:.4f} | "
            f"{t['pr_auc']:.4f} | {t['precision_10pct']:.4f} | {t['recall_10pct']:.4f} |"
        )

    cal = results["phase5_calibration_audit"]
    lines.extend([
        "",
        "## Phase 5 — Probability Calibration Audit",
        "",
        f"- Raw Validation: prev=`{cal['raw_validation']['observed_prevalence']:.4f}`, mean_pred=`{cal['raw_validation']['mean_predicted_prob']:.4f}`, "
        f"Brier=`{cal['raw_validation']['brier_score']:.6f}` (const=`{cal['raw_validation']['constant_prevalence_brier']:.6f}`), "
        f"ECE=`{cal['raw_validation']['ece_10bin']:.6f}`, slope=`{cal['raw_validation']['calibration_slope_free']:.4f}`, intercept=`{cal['raw_validation']['calibration_intercept_free']:.4f}`",
        f"- Raw Test: prev=`{cal['raw_test']['observed_prevalence']:.4f}`, mean_pred=`{cal['raw_test']['mean_predicted_prob']:.4f}`, "
        f"Brier=`{cal['raw_test']['brier_score']:.6f}` (const=`{cal['raw_test']['constant_prevalence_brier']:.6f}`), "
        f"ECE=`{cal['raw_test']['ece_10bin']:.6f}`, slope=`{cal['raw_test']['calibration_slope_free']:.4f}`, intercept=`{cal['raw_test']['calibration_intercept_free']:.4f}`",
        "",
        "## Phase 6 & 7 — Held-Out Test Baselines & Visitor-Cluster 95% CIs",
        "",
        "| Scorer | Test PR-AUC [95% CI] | Test P@10% [95% CI] | Test R@10% [95% CI] | Delta PR-AUC vs GBDT [95% CI] |",
        "| --- | --- | --- | --- | --- |",
    ])
    for name, entry in results["phase7_baseline_comparisons"]["test"].items():
        cb = entry["cluster_bootstrap_10pct"]
        c95 = cb["ci95"]
        pd = entry["paired_delta_gbdt_minus_scorer"]
        delta_str = (
            "—" if pd is None else f"{pd['pr_auc']['delta']:+.4f} [{pd['pr_auc']['ci95'][0]:+.4f}, {pd['pr_auc']['ci95'][1]:+.4f}]"
        )
        lines.append(
            f"| `{name}` | {cb['point']['pr_auc']:.4f} [{c95['pr_auc'][0]:.4f}, {c95['pr_auc'][1]:.4f}] | "
            f"{cb['point']['precision']:.4f} [{c95['precision'][0]:.4f}, {c95['precision'][1]:.4f}] | "
            f"{cb['point']['recall']:.4f} [{c95['recall'][0]:.4f}, {c95['recall'][1]:.4f}] | {delta_str} |"
        )

    prosp = results["phase8_prospective_readiness"]
    try:
        db_rel = str(Path(prosp["db_path"]).resolve().relative_to(REPO_ROOT.resolve())).replace("\\", "/")
    except Exception:
        db_rel = Path(str(prosp["db_path"])).name
    lines.extend([
        "",
        "## Phase 8 — Prospective Validation Readiness",
        "",
        f"- Ready: `{prosp['ready_for_prospective_validation']}`",
        f"- DB Checked: `{db_rel}` (exists=`{prosp['db_exists']}`, total_snapshots=`{prosp.get('total_snapshots', 0)}`, "
        f"eligible_v2=`{prosp.get('eligible_complete_s3_precmd_v2', 0)}`)",
        f"- Blockers: `{prosp.get('blockers', [])}`",
    ])
    return "\n".join(lines) + "\n"


def run_validation_suite(
    repo_root: Path = REPO_ROOT,
    *,
    output_dir: Path | None = None,
    n_boot: int = 2000,
    seed: int = DEFAULT_SEED,
    scan_raw_sensors: bool = True,
) -> dict[str, Any]:
    """Execute complete Sprint 14 independent validation and save results."""
    root = Path(repo_root)
    p1 = verify_frozen_artifacts(root)
    frozen_model, _ = load_candidate_model(root / "models/candidates/s3_precmd_v2/selected_candidate.json")

    ds_dir = root / "results/exp1_precmd_dataset_20261209"
    splits: dict[str, dict[str, Any]] = {}
    for split_name in ["train", "validation", "test"]:
        X, y, rows = load_precmd_parquet_split(ds_dir / f"{split_name}_s3_precmd_v2.parquet")
        splits[split_name] = {"X": X, "y": y, "rows": rows}

    scores_val = frozen_model.predict_proba(splits["validation"]["X"])
    scores_test = frozen_model.predict_proba(splits["test"]["X"])

    tie_val = audit_ranking_and_ties(
        scores_val,
        splits["validation"]["y"],
        session_keys=[str(r["session_key"]) for r in splits["validation"]["rows"]],
    )
    tie_test = audit_ranking_and_ties(
        scores_test,
        splits["test"]["y"],
        session_keys=[str(r["session_key"]) for r in splits["test"]["rows"]],
    )

    cf_val = evaluate_client_family_subgroups(
        splits["validation"]["X"],
        splits["validation"]["y"],
        scores_val,
        [str(r["visitor_id"]) for r in splits["validation"]["rows"]],
        n_boot=min(n_boot, 1000),
        seed=seed,
    )
    cf_test = evaluate_client_family_subgroups(
        splits["test"]["X"],
        splits["test"]["y"],
        scores_test,
        [str(r["visitor_id"]) for r in splits["test"]["rows"]],
        n_boot=min(n_boot, 1000),
        seed=seed,
    )

    ablation_res = run_feature_ablations(
        splits["train"]["X"],
        splits["train"]["y"],
        splits["validation"]["X"],
        splits["validation"]["y"],
        splits["test"]["X"],
        splits["test"]["y"],
        frozen_model=frozen_model,
        hyperparameters=p1["hyperparameters"],
        seed=seed,
    )

    temp_coll = evaluate_temporal_and_collection_robustness(
        splits,
        frozen_model=frozen_model,
        raw_archive_dir=(root / "data/event_prefix_study") if scan_raw_sensors else None,
    )

    train_prev = float(splits["train"]["y"].mean())
    cal_audit = audit_probability_calibration(
        scores_val,
        splits["validation"]["y"],
        scores_test,
        splits["test"]["y"],
        train_prevalence=train_prev,
        historical_prior=HISTORICAL_EXP0_POSITIVE_RATE,
        n_bins=10,
    )

    baselines_comp = evaluate_baselines_and_paired_uncertainty(
        root,
        splits,
        ablation_res["scores"],
        train_prevalence=train_prev,
        n_boot=n_boot,
        seed=seed,
    )

    prosp = assess_prospective_readiness(root)

    # Re-check frozen artifact integrity at end of run.
    p1_after = verify_frozen_artifacts(root)
    if p1_after["hashes"] != p1["hashes"]:
        raise AssertionError("Frozen artifact hash changed during validation!")

    results: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "sprint": "Sprint 14",
        "phase1_frozen_artifacts": p1,
        "phase2_tie_audit": {"validation": tie_val, "test": tie_test},
        "phase3_client_family_robustness": {"validation": cf_val, "test": cf_test},
        "phase3_feature_ablations": ablation_res["ablations"],
        "phase4_temporal_and_collection": temp_coll,
        "phase5_calibration_audit": cal_audit,
        "phase7_baseline_comparisons": baselines_comp,
        "phase8_prospective_readiness": prosp,
        "bootstrap_config": {"method": "visitor_id_cluster_bootstrap", "n_boot": int(n_boot), "seed": int(seed)},
    }

    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "validation_robustness.json").write_text(
            json.dumps(results, indent=2) + "\n", encoding="utf-8"
        )
        (out / "SPRINT14_VALIDATION_REPORT.md").write_text(
            render_validation_markdown_report(results), encoding="utf-8"
        )
    return results


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sprint 14 independent validation of s3_precmd_v2 candidate.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "results/exp3_precmd_validation_20261209",
        help="Directory to write validation JSON and summary report.",
    )
    parser.add_argument("--n-boot", type=int, default=2000, help="Cluster bootstrap replicates.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Random seed.")
    parser.add_argument("--skip-raw-sensors", action="store_true", help="Skip raw archive sensor mapping.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run_validation_suite(
        REPO_ROOT,
        output_dir=args.output_dir,
        n_boot=args.n_boot,
        seed=args.seed,
        scan_raw_sensors=not args.skip_raw_sensors,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
