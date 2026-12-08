"""Empirical Stage S3 ML evaluation pipeline and PR-curve generator.

Replaces synthetic/hardcoded metrics with genuine held-out evaluation over
saved model artifacts (`models/model_s3.json`) without retraining, enforces
input/label/split integrity, evaluates stage-valid baselines and leakage controls
on identical held-out sessions, and fails explicitly when required datasets are
absent rather than fabricating results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import duckdb

os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from analysis.exp0_permutation_null import permute
from analysis.exp0_rules import (
    PurePythonLogisticRegression,
    metrics_at_budget,
    pr_auc_score,
    score_r0_random,
    score_r1_login_success,
    score_r2_pty_requested,
    score_r5_rarity,
    score_r6_failed_logins,
    train_r7_decision_tree,
)
from analysis.exp0_splits import DEFAULT_SEED, verify_ip_grouping
from analysis.exp0_train import filter_prefix_determined_exclusions
from gatekeeper.features import STAGE_ALLOWED_FEATURES, stage_vector

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_PATH = PROJECT_ROOT / "models" / "model_s3.json"
DEFAULT_SPLITS_PATH = PROJECT_ROOT / "results" / "exp0" / "splits.json"
DEFAULT_TEST_DATA_PATH = PROJECT_ROOT / "results" / "exp0" / "test.parquet"
DEFAULT_TRAIN_DATA_PATH = PROJECT_ROOT / "results" / "exp0" / "train.parquet"
DEFAULT_VAL_DATA_PATH = PROJECT_ROOT / "results" / "exp0" / "val.parquet"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "results" / "exp0"
DEFAULT_BUDGETS: Tuple[float, ...] = (0.01, 0.05, 0.10, 0.20)
S3_FEATURES: Tuple[str, ...] = tuple(STAGE_ALLOWED_FEATURES["S3"])
VOLUME_COUNTER_FEATURES: Tuple[str, ...] = (
    "cnt_client_size",
    "cnt_client_var",
    "cnt_session_params",
)
EVENT_PREFIX_DEFAULT_PATHS: Tuple[Path, ...] = (
    PROJECT_ROOT / "data" / "event_prefix_study",
    PROJECT_ROOT / "results" / "exp1",
)

# Annotated pre-command availability for the 9 aggregate Stage S3 counters.
S3_FEATURE_AVAILABILITY: Dict[str, Dict[str, str]] = {
    "cnt_session_connect": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "none (constant 1 in complete sessions)"},
    "cnt_client_version": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "none (count proxy, not string)"},
    "cnt_client_kex": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "low (rare rekey events)"},
    "cnt_client_fingerprint": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "low (count proxy, not HASSH)"},
    "cnt_login_failed": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "low (auth phase count)"},
    "cnt_login_success": {"availability": "PRE_COMMAND_SAFE", "leakage_risk": "none (auth prerequisite)"},
    "cnt_client_size": {"availability": "POST_COMMAND_LEAKAGE_RISK", "leakage_risk": "medium (window-change events can repeat after cmd 1)"},
    "cnt_client_var": {"availability": "AGGREGATE_CHANNEL_COUNTER", "leakage_risk": "low (env setup counter; zero weight in model_s3)"},
    "cnt_session_params": {"availability": "SEVERE_POST_COMMAND_LEAKAGE", "leakage_risk": "high (up to 62.6% occur at/after command 1 in event_prefix_study)"},
}


def _is_valid_finite_number(value: Any) -> bool:
    """Reject booleans, None, non-numeric objects, NaN, and Inf."""
    if isinstance(value, bool) or value is None:
        return False
    if not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return False
    return math.isfinite(float(value))


def _coerce_binary_label(value: Any, index: int) -> int:
    """Validate and return strict binary label {0, 1}."""
    if value is None:
        raise ValueError(f"Row {index}: missing label value (None)")
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        if value in (0, 1):
            return value
        raise ValueError(f"Row {index}: invalid label {value!r}; expected 0 or 1")
    if isinstance(value, float):
        if math.isfinite(value) and value in (0.0, 1.0):
            return int(value)
        raise ValueError(f"Row {index}: non-binary float label {value!r}; expected 0 or 1")
    raise ValueError(f"Row {index}: invalid label type {type(value).__name__} ({value!r})")


def validate_scores_and_labels(scores: Sequence[Any], labels: Sequence[Any]) -> Tuple[List[float], List[int]]:
    """Validate prediction score / binary label alignment and numeric validity."""
    if not scores or not labels:
        raise ValueError("Scores and labels must be non-empty.")
    if len(scores) != len(labels):
        raise ValueError(
            f"Prediction/label length mismatch: len(scores)={len(scores)} != len(labels)={len(labels)}."
        )
    clean_scores: List[float] = []
    clean_labels: List[int] = []
    for idx, (s, y) in enumerate(zip(scores, labels)):
        if not _is_valid_finite_number(s):
            raise ValueError(f"Score at index {idx} is invalid or non-finite: {s!r}")
        clean_scores.append(float(s))
        clean_labels.append(_coerce_binary_label(y, idx))
    return clean_scores, clean_labels


def load_s3_model_artifact(
    model_path: Path = DEFAULT_MODEL_PATH,
) -> Tuple[PurePythonLogisticRegression, Dict[str, Any], str]:
    """Load and structurally validate saved Stage S3 logistic regression artifact."""
    path = Path(model_path)
    if not path.is_file():
        raise FileNotFoundError(f"Missing trained S3 model artifact: {path}")

    raw_bytes = path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    model, metadata = PurePythonLogisticRegression.load_json(path)

    if metadata.get("stage") != "S3":
        raise ValueError(f"Model stage mismatch in {path}: expected 'S3', got {metadata.get('stage')!r}")

    feat_names = metadata.get("features")
    if list(feat_names or []) != list(S3_FEATURES):
        raise ValueError(
            f"Model feature schema mismatch in {path}: expected {list(S3_FEATURES)}, got {feat_names!r}"
        )

    expected_dim = len(S3_FEATURES)
    if (
        len(model.weights) != expected_dim
        or len(model.mins) != expected_dim
        or len(model.ranges) != expected_dim
    ):
        raise ValueError(
            f"Model parameter dimension mismatch in {path}: weights={len(model.weights)}, "
            f"mins={len(model.mins)}, ranges={len(model.ranges)}, expected={expected_dim}"
        )

    if not math.isfinite(model.bias):
        raise ValueError(f"Model bias is non-finite in {path}: {model.bias!r}")
    for idx, (w, lo, rng) in enumerate(zip(model.weights, model.mins, model.ranges)):
        if not (math.isfinite(w) and math.isfinite(lo) and math.isfinite(rng)) or rng <= 0.0:
            raise ValueError(
                f"Invalid parameter in {path} at feature index {idx} ({S3_FEATURES[idx]}): "
                f"weight={w!r}, min={lo!r}, range={rng!r}"
            )

    return model, metadata, sha256


def validate_and_prepare_s3_records(
    records: Sequence[Mapping[str, Any]],
    required_features: Sequence[str] = S3_FEATURES,
    label_key: Optional[str] = None,
) -> Tuple[List[List[float]], List[int], str]:
    """Validate feature availability, row alignment, binary labels, and extract exact S3 vectors.

    Unlike live serving fallback (`stage_vector` filling missing inputs with 0.0),
    evaluation rejects missing, None, or non-finite feature values so incomplete
    test datasets never pass silently.
    """
    if not records:
        raise ValueError("Evaluation dataset is empty; at least one session record is required.")

    first = records[0]
    if label_key is not None:
        resolved_label_key = label_key
    elif "v_full" in first:
        resolved_label_key = "v_full"
    elif "label" in first:
        resolved_label_key = "label"
    else:
        raise ValueError("Evaluation records must include a target label column ('v_full' or 'label').")

    missing_cols = [feat for feat in required_features if feat not in first]
    if missing_cols:
        raise ValueError(f"Missing required S3 feature column(s) in record schema: {missing_cols}")

    seen_sessions: set[Tuple[Any, Any]] = set()
    X: List[List[float]] = []
    y: List[int] = []

    for idx, row in enumerate(records):
        for feat in required_features:
            if feat not in row:
                raise ValueError(f"Row {idx}: missing required S3 feature {feat!r}")
            val = row[feat]
            if not _is_valid_finite_number(val):
                raise ValueError(
                    f"Row {idx}: invalid or missing value for S3 feature {feat!r}: {val!r}"
                )

        if resolved_label_key not in row:
            raise ValueError(f"Row {idx}: missing required label field {resolved_label_key!r}")
        y.append(_coerce_binary_label(row[resolved_label_key], idx))

        if row.get("session") is not None:
            sess_key = (row.get("sensor"), row.get("session"))
            if sess_key in seen_sessions:
                raise ValueError(f"Row {idx}: duplicate session key in split: {sess_key!r}")
            seen_sessions.add(sess_key)

        vec = stage_vector("S3", row)
        if len(vec) != len(required_features):
            raise ValueError(f"Row {idx}: extracted vector length {len(vec)} != {len(required_features)}")
        X.append(vec)

    if len(X) != len(y) or len(X) != len(records):
        raise ValueError("Internal alignment error between features, labels, and records.")

    return X, y, resolved_label_key


def _ensure_not_train_or_val_path(test_path: Path) -> None:
    """Prevent accidentally passing train or validation splits as held-out test data."""
    lowered = test_path.name.lower()
    if any(tok in lowered for tok in ("train.parquet", "val.parquet", "validation.parquet", "train.jsonl", "val.jsonl")):
        raise ValueError(
            f"Refusing to evaluate held-out test metrics on non-test split file: {test_path}"
        )


def load_records_from_path(
    data_path: Path,
    *,
    expected_split: str = "test",
    sample_limit: Optional[int] = None,
    apply_s3_filter: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load split records strictly from Parquet or JSONL without falling back to synthetic/other splits."""
    path = Path(data_path)
    if expected_split == "test":
        _ensure_not_train_or_val_path(path)

    if not path.is_file():
        hint = ""
        if path.resolve() == DEFAULT_TEST_DATA_PATH.resolve():
            raw_agg = PROJECT_ROOT / "data" / "session_aggregation.jsonl.gz"
            if not raw_agg.is_file():
                hint = (
                    f" Both held-out split '{path}' and source archive '{raw_agg}' are absent locally "
                    "(excluded by .gitignore). Materialize splits from the Zenodo archive before running empirical evaluation."
                )
        raise FileNotFoundError(f"Missing required {expected_split} dataset: {path}.{hint}")

    suffix = path.suffix.lower()
    records: List[Dict[str, Any]] = []
    if suffix == ".parquet":
        conn = duckdb.connect()
        try:
            schema_rows = conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{path.as_posix()}')").fetchall()
            available_cols = {r[0] for r in schema_rows}
            missing = [f for f in S3_FEATURES if f not in available_cols]
            if missing:
                raise ValueError(f"Dataset {path} is missing required S3 columns: {missing}")
            if "v_full" not in available_cols and "label" not in available_cols:
                raise ValueError(f"Dataset {path} is missing binary target column ('v_full' or 'label').")

            sample_clause = f"USING SAMPLE {int(sample_limit)} (reservoir, 42)" if sample_limit else ""
            cur = conn.execute(f"SELECT * FROM read_parquet('{path.as_posix()}') {sample_clause}")
            cols = [c[0] for c in cur.description]
            records = [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()
    elif suffix in (".jsonl", ".ndjson", ".json"):
        text = path.read_text(encoding="utf-8")
        if suffix == ".json":
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError(f"Expected JSON list of session records in {path}, got {type(parsed).__name__}")
            records = parsed
        else:
            records = [json.loads(line) for line in text.splitlines() if line.strip()]
        if sample_limit is not None:
            records = records[:sample_limit]
    else:
        raise ValueError(f"Unsupported dataset format {suffix!r} for {path}; expected .parquet, .jsonl, or .json")

    raw_count = len(records)
    reach_stats: Dict[str, Any] = {
        "raw_rows": raw_count,
        "s3_filter_applied": apply_s3_filter,
        "reached_rows": raw_count,
        "dropped_prefix_count": 0,
    }
    if apply_s3_filter:
        records, stats = filter_prefix_determined_exclusions(records, "S3")
        reach_stats.update(
            reached_rows=len(records),
            dropped_prefix_count=stats["dropped_prefix_count"],
            reach_rate=stats["reach_rate"],
        )

    return records, reach_stats


def verify_split_isolation(
    test_records: Sequence[Mapping[str, Any]],
    train_records: Optional[Sequence[Mapping[str, Any]]] = None,
    val_records: Optional[Sequence[Mapping[str, Any]]] = None,
    splits_path: Optional[Path] = DEFAULT_SPLITS_PATH,
) -> Dict[str, Any]:
    """Verify source-IP, session-ID, and temporal-day separation across available splits."""
    test_ips = {str(r["src_ip"]) for r in test_records if r.get("src_ip") is not None}
    train_ips = {str(r["src_ip"]) for r in (train_records or []) if r.get("src_ip") is not None}
    val_ips = {str(r["src_ip"]) for r in (val_records or []) if r.get("src_ip") is not None}
    verify_ip_grouping(train_ips, val_ips, test_ips)

    def _session_keys(rows: Sequence[Mapping[str, Any]]) -> set[Tuple[Any, Any]]:
        return {(r.get("sensor"), r.get("session")) for r in rows if r.get("session") is not None}

    test_sess = _session_keys(test_records)
    train_sess = _session_keys(train_records or [])
    val_sess = _session_keys(val_records or [])
    if test_sess & train_sess or test_sess & val_sess or train_sess & val_sess:
        raise ValueError("Session ID leakage detected across train/validation/test splits.")

    temporal_status: Dict[str, Any] = {"splits_config_checked": False}
    if splits_path is not None and Path(splits_path).is_file():
        splits_cfg = json.loads(Path(splits_path).read_text(encoding="utf-8")).get("splits", {})
        train_days = sorted(splits_cfg.get("train", []))
        val_days = sorted(splits_cfg.get("validation", []))
        test_days = sorted(splits_cfg.get("test", []))
        if train_days and val_days and test_days:
            if max(train_days) >= min(val_days) or max(val_days) >= min(test_days):
                raise ValueError(
                    f"Temporal split order violation in {splits_path}: "
                    f"train={train_days}, val={val_days}, test={test_days}"
                )
            if (set(train_days) & set(val_days)) or (set(train_days) & set(test_days)) or (set(val_days) & set(test_days)):
                raise ValueError(f"Overlapping split calendar days in {splits_path}")
        observed_test_days = {str(r["day"]) for r in test_records if r.get("day") is not None}
        if observed_test_days and (observed_test_days & (set(train_days) | set(val_days))):
            raise ValueError(
                f"Held-out test records contain train/validation calendar days: {sorted(observed_test_days)}"
            )
        if observed_test_days and test_days and not observed_test_days.issubset(set(test_days)):
            raise ValueError(
                f"Held-out test days {sorted(observed_test_days)} do not match splits.json test days {test_days}"
            )
        temporal_status = {
            "splits_config_checked": True,
            "splits_path": str(splits_path),
            "chronological_strict": True,
            "observed_test_days": sorted(observed_test_days) if observed_test_days else "not_present_in_records",
        }

    return {
        "ip_disjoint_verified": True,
        "session_disjoint_verified": True,
        "unique_test_ips": len(test_ips),
        "unique_train_ips": len(train_ips) if train_records is not None else None,
        "unique_val_ips": len(val_ips) if val_records is not None else None,
        "temporal_verification": temporal_status,
    }


def compute_precision_recall_curve(
    scores: Sequence[float],
    labels: Sequence[int],
) -> Dict[str, Any]:
    """Compute exact descending-threshold Precision-Recall step curve and integrated PR-AUC."""
    clean_scores, clean_labels = validate_scores_and_labels(scores, labels)
    total_pos = sum(clean_labels)
    n_samples = len(clean_labels)
    base_rate = total_pos / n_samples

    if total_pos == 0:
        return {
            "num_points": 2,
            "recalls": [0.0, 0.0],
            "precisions": [0.0, 0.0],
            "thresholds": [None, min(clean_scores)],
            "pr_auc_step": 0.0,
        }

    bins: Dict[float, List[int]] = defaultdict(lambda: [0, 0])
    for s, y in zip(clean_scores, clean_labels):
        bins[s][0] += 1
        bins[s][1] += y

    ordered_scores = sorted(bins.keys(), reverse=True)
    recalls: List[float] = []
    precisions: List[float] = []
    thresholds: List[Optional[float]] = []

    cum_total = 0
    cum_tp = 0
    prev_recall = 0.0
    step_auc = 0.0

    for score in ordered_scores:
        cnt, pos = bins[score]
        cum_total += cnt
        cum_tp += pos
        rec = cum_tp / total_pos
        prec = cum_tp / cum_total
        step_auc += (rec - prev_recall) * prec
        prev_recall = rec
        recalls.append(round(rec, 6))
        precisions.append(round(prec, 6))
        thresholds.append(round(score, 8))

    # Anchor start at recall=0.0 with initial operating precision for exact step plotting.
    recalls.insert(0, 0.0)
    precisions.insert(0, precisions[0])
    thresholds.insert(0, None)

    return {
        "num_points": len(recalls),
        "recalls": recalls,
        "precisions": precisions,
        "thresholds": thresholds,
        "pr_auc_step": min(1.0, max(0.0, round(step_auc, 6))),
        "base_rate": round(base_rate, 6),
    }


def evaluate_scorer_over_budgets(
    scores: Sequence[float],
    labels: Sequence[int],
    budgets: Sequence[float] = DEFAULT_BUDGETS,
) -> Dict[str, Any]:
    """Compute exact PR curve, PR-AUC, and budget-constrained operating metrics."""
    clean_scores, clean_labels = validate_scores_and_labels(scores, labels)
    n_samples = len(clean_scores)
    total_positives = sum(clean_labels)
    base_rate = total_positives / n_samples

    bins: Dict[float, List[int]] = defaultdict(lambda: [0, 0])
    for s, y in zip(clean_scores, clean_labels):
        bins[s][0] += 1
        bins[s][1] += y
    ordered_scores = sorted(bins.keys(), reverse=True)

    budget_results: Dict[str, Any] = {}
    for b in budgets:
        if not 0.0 < b <= 1.0:
            raise ValueError(f"Budget must be in (0, 1], got {b!r}")
        m = metrics_at_budget(clean_scores, clean_labels, b)
        max_allowed = min(n_samples, math.ceil(b * n_samples))

        # Documented ranking/threshold trace at the exact ceiling budget `max_allowed`.
        remaining = max_allowed
        cutoff_score = ordered_scores[-1]
        boundary_total = 0
        boundary_take = 0
        for s in ordered_scores:
            cnt = bins[s][0]
            take = min(remaining, cnt)
            cutoff_score = s
            boundary_total = cnt
            boundary_take = take
            remaining -= take
            if remaining <= 0:
                break

        budget_respected = (
            m["selected_sessions"] <= max_allowed
            and abs((m["tp"] + m["fp"]) - m["selected_sessions"]) < 1e-4
        )
        if not budget_respected:
            raise RuntimeError(
                f"Budget constraint violated at {b}: selected={m['selected_sessions']} max={max_allowed}"
            )

        b_key = f"{b * 100:g}%"
        m["cutoff_score"] = round(cutoff_score, 8)
        m["boundary_bin_total"] = boundary_total
        m["boundary_bin_take"] = boundary_take
        m["lift_over_base_rate"] = round(m["precision"] / base_rate, 4) if base_rate > 0 else 0.0
        m["budget_respected"] = True
        budget_results[b_key] = m

    pr_auc = pr_auc_score(clean_scores, clean_labels)
    pr_curve = compute_precision_recall_curve(clean_scores, clean_labels)

    return {
        "pr_auc": pr_auc,
        "budgets": budget_results,
        "pr_curve": pr_curve,
    }


def _ablate_s3_vectors(
    X: Sequence[Sequence[float]],
    mins: Sequence[float],
    drop_features: Sequence[str],
) -> List[List[float]]:
    """Neutralize ablated features by setting them to training `mins[j]` (zero normalized delta)."""
    drop_idx = {S3_FEATURES.index(name) for name in drop_features}
    out: List[List[float]] = []
    for row in X:
        out.append([float(mins[j]) if j in drop_idx else float(val) for j, val in enumerate(row)])
    return out


def _negative_activity_scores(
    X: Sequence[Sequence[float]],
    mins: Sequence[float],
    ranges: Sequence[float],
    *,
    exclude_volume: bool = False,
) -> List[float]:
    """Label-free activity-ranking baseline from `posthoc_ml_eval.py`: `-sum((x - min) / range)`."""
    drop_idx = {S3_FEATURES.index(name) for name in VOLUME_COUNTER_FEATURES} if exclude_volume else set()
    active_idx = [j for j in range(len(S3_FEATURES)) if j not in drop_idx]
    scores: List[float] = []
    for row in X:
        scores.append(-sum((row[j] - mins[j]) / ranges[j] for j in active_idx))
    return scores


def _check_event_prefix_availability(
    event_prefix_path: Optional[Path] = None,
    *,
    require_event_prefix: bool = False,
) -> Dict[str, Any]:
    """Check strictly pre-command event-prefix dataset availability without silent aggregate fallback."""
    checked: List[str] = []
    if event_prefix_path is not None:
        candidate = Path(event_prefix_path)
        checked.append(str(candidate))
        has_files = candidate.is_file() or (
            candidate.is_dir() and any(candidate.glob("*_S3.parquet"))
        )
    else:
        has_files = False
        for path in EVENT_PREFIX_DEFAULT_PATHS:
            checked.append(str(path))
            if path.is_dir() and (any(path.glob("*.json.gz")) or any(path.glob("*_S3.parquet"))):
                has_files = True
                break

    if not has_files:
        msg = (
            "Strict event-prefix S3 dataset is unavailable; skipping event-prefix evaluation "
            f"(refusing silent whole-session aggregate fallback). Checked: {checked}"
        )
        if require_event_prefix:
            raise FileNotFoundError(msg)
        return {
            "status": "SKIPPED_MISSING_DATASET",
            "checked_paths": checked,
            "reason": msg,
        }

    return {
        "status": "AVAILABLE",
        "checked_paths": checked,
        "reason": "Event-prefix artifacts present on disk.",
    }


def evaluate_s3_from_records(
    test_records: Sequence[Mapping[str, Any]],
    *,
    model_path: Path = DEFAULT_MODEL_PATH,
    train_records: Optional[Sequence[Mapping[str, Any]]] = None,
    val_records: Optional[Sequence[Mapping[str, Any]]] = None,
    splits_path: Optional[Path] = DEFAULT_SPLITS_PATH,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    seed: int = DEFAULT_SEED,
    label_key: Optional[str] = None,
    apply_s3_filter: bool = True,
    dataset_label: str = "held_out_test",
    event_prefix_path: Optional[Path] = None,
    require_event_prefix: bool = False,
) -> Dict[str, Any]:
    """Run complete empirical evaluation over held-out records using saved `model_s3.json`."""
    model, metadata, model_sha256 = load_s3_model_artifact(model_path)

    raw_test_count = len(test_records)
    if raw_test_count == 0:
        raise ValueError("Held-out test dataset is empty.")

    # Validate raw records before reach filtering so missing columns/corrupt inputs never get filtered out.
    X_raw, y_raw, resolved_label_key = validate_and_prepare_s3_records(
        test_records, required_features=S3_FEATURES, label_key=label_key
    )
    _ = (X_raw, y_raw)

    filtered_test: List[Dict[str, Any]]
    dropped_prefix = 0
    if apply_s3_filter:
        normalized_filter_rows = []
        for row in test_records:
            item = dict(row)
            item.setdefault("has_pty", float(item["cnt_client_size"]) > 0.0)
            normalized_filter_rows.append(item)
        filtered_test, f_stats = filter_prefix_determined_exclusions(
            normalized_filter_rows, "S3"
        )
        dropped_prefix = int(f_stats["dropped_prefix_count"])
        if not filtered_test:
            raise ValueError("Zero sessions reached Stage S3 after filtering.")
    else:
        filtered_test = [dict(r) for r in test_records]

    X_test, y_test, resolved_label_key = validate_and_prepare_s3_records(
        filtered_test, required_features=S3_FEATURES, label_key=resolved_label_key
    )

    clean_train: Optional[List[Dict[str, Any]]] = None
    X_train: Optional[List[List[float]]] = None
    y_train: Optional[List[int]] = None
    if train_records is not None:
        clean_train = [dict(r) for r in train_records]
        X_train, y_train, _ = validate_and_prepare_s3_records(
            clean_train, required_features=S3_FEATURES, label_key=resolved_label_key
        )

    split_verification = verify_split_isolation(
        filtered_test,
        train_records=clean_train,
        val_records=val_records,
        splits_path=splits_path,
    )
    event_prefix_status = _check_event_prefix_availability(
        event_prefix_path, require_event_prefix=require_event_prefix
    )

    n_sessions = len(filtered_test)
    total_positives = sum(y_test)
    total_negatives = n_sessions - total_positives
    base_rate = total_positives / n_sessions

    # Exact inference from saved model artifact (no retraining).
    ml_scores = model.predict_proba(X_test)
    ml_ablate_params_scores = model.predict_proba(
        _ablate_s3_vectors(X_test, model.mins, ("cnt_session_params",))
    )
    ml_ablate_all_vol_scores = model.predict_proba(
        _ablate_s3_vectors(X_test, model.mins, VOLUME_COUNTER_FEATURES)
    )

    neg_activity_all = _negative_activity_scores(X_test, model.mins, model.ranges, exclude_volume=False)
    neg_activity_no_vol = _negative_activity_scores(X_test, model.mins, model.ranges, exclude_volume=True)

    r6_scores = score_r6_failed_logins([int(float(r["cnt_login_failed"])) for r in filtered_test], sign=1)
    r2_scores = score_r2_pty_requested([(float(r["cnt_client_size"]) > 0.0) for r in filtered_test])
    r1_scores = score_r1_login_success([int(float(r["cnt_login_success"]) > 0.0) for r in filtered_test])
    r0_scores = score_r0_random(n_sessions, seed=seed)

    scorers: List[Tuple[str, Dict[str, Any], List[float]]] = [
        (
            "LogisticRegression(C=0.01)",
            {
                "type": "ML_model",
                "role": "saved_s3_artifact",
                "saved_threshold_10pct_budget": metadata.get("threshold_10pct_budget"),
            },
            ml_scores,
        ),
        (
            "LogisticRegression_ablate_session_params",
            {"type": "leakage_ablation", "role": "ablate_cnt_session_params"},
            ml_ablate_params_scores,
        ),
        (
            "LogisticRegression_ablate_volume_counters",
            {"type": "leakage_ablation", "role": "ablate_size_var_session_params"},
            ml_ablate_all_vol_scores,
        ),
        (
            "NegativeActivity_label_free",
            {"type": "label_free_control", "role": "negative_sum_scaled_s3"},
            neg_activity_all,
        ),
        (
            "NegativeActivity_no_volume",
            {"type": "label_free_control", "role": "negative_sum_pre_channel_s3"},
            neg_activity_no_vol,
        ),
        ("R6_failed_logins", {"type": "rule_baseline", "role": "stage_s3_rule"}, r6_scores),
        ("R2_pty_requested", {"type": "rule_baseline", "role": "stage_s3_rule"}, r2_scores),
        ("R1_login_success", {"type": "rule_baseline", "role": "stage_s3_rule"}, r1_scores),
        ("R0_random", {"type": "rule_baseline", "role": "random_null"}, r0_scores),
    ]

    skipped_evaluations: Dict[str, str] = {}
    shuffle_controls: Dict[str, Any] = {}

    if clean_train is not None and X_train is not None and y_train is not None:
        # Train-only fitting for R5_rarity and R7_decision_tree using strictly S3-available features.
        train_ver_counts: Dict[str, int] = {}
        for tr in clean_train:
            key = str(int(float(tr["cnt_client_version"])))
            train_ver_counts[key] = train_ver_counts.get(key, 0) + 1
        r5_scores = score_r5_rarity(
            [str(int(float(r["cnt_client_version"]))) for r in filtered_test],
            train_ver_counts,
            len(clean_train),
        )
        scorers.append(("R5_rarity", {"type": "rule_baseline", "role": "stage_s3_rule_train_only"}, r5_scores))

        X_tr_r7 = [
            [
                float(float(tr["cnt_login_success"]) > 0.0),
                float(float(tr["cnt_client_size"]) > 0.0),
                float(tr["cnt_login_failed"]),
            ]
            for tr in clean_train
        ]
        X_te_r7 = [
            [
                float(float(r["cnt_login_success"]) > 0.0),
                float(float(r["cnt_client_size"]) > 0.0),
                float(r["cnt_login_failed"]),
            ]
            for r in filtered_test
        ]
        r7_tree = train_r7_decision_tree(X_tr_r7, y_train, max_depth=3)
        scorers.append(
            (
                "R7_decision_tree",
                {"type": "rule_baseline", "role": "stage_s3_tree_train_only"},
                r7_tree.predict_proba(X_te_r7),
            )
        )

        # Training-label permutation null control (fresh disposable model in memory; test labels untouched).
        shuffled_y_train = permute(y_train, seed)
        null_model = PurePythonLogisticRegression(
            C=model.C, max_iter=model.max_iter, lr=model.lr
        ).fit(X_train, shuffled_y_train)
        null_scores = null_model.predict_proba(X_test)
        scorers.append(
            (
                "TrainShuffleControl_LR",
                {"type": "validation_control", "role": "train_label_permutation_null"},
                null_scores,
            )
        )
    else:
        reason = "Skipped because train_records split was not provided (never fits R5/R7 or shuffle control on test data)."
        skipped_evaluations["R5_rarity"] = reason
        skipped_evaluations["R7_decision_tree"] = reason
        skipped_evaluations["TrainShuffleControl_LR"] = reason

    methods_out: Dict[str, Any] = {}
    for name, info, score_vec in scorers:
        eval_res = evaluate_scorer_over_budgets(score_vec, y_test, budgets=budgets)
        methods_out[name] = {**info, **eval_res}

    # Test-label permutation sanity check with frozen model_s3 scores (always runnable on held-out test).
    shuffled_y_test = permute(y_test, seed)
    test_perm_res = evaluate_scorer_over_budgets(ml_scores, shuffled_y_test, budgets=budgets)
    shuffle_controls["test_label_permutation_frozen_model"] = {
        "seed": seed,
        "pr_auc": test_perm_res["pr_auc"],
        "recall_at_10pct": test_perm_res["budgets"].get("10%", {}).get("recall"),
        "expected_random_recall_at_10pct": methods_out["R0_random"]["budgets"].get("10%", {}).get("recall"),
    }

    if "TrainShuffleControl_LR" in methods_out:
        shuf_10 = methods_out["TrainShuffleControl_LR"]["budgets"].get("10%", {}).get("recall", 0.0)
        rand_10 = 0.10
        shuffle_controls["train_label_permutation_refit"] = {
            "seed": seed,
            "train_rows": len(clean_train or []),
            "shuffle_recall_at_10pct": shuf_10,
            "shuffle_pr_auc": methods_out["TrainShuffleControl_LR"]["pr_auc"],
            "outside_random_plus_minus_0_02": abs(shuf_10 - rand_10) > 0.02,
        }

    if event_prefix_status["status"] != "AVAILABLE":
        skipped_evaluations["event_prefix_s3_evaluation"] = event_prefix_status["reason"]

    ml_10 = methods_out["LogisticRegression(C=0.01)"]["budgets"].get("10%", {})
    ablate_params_10 = methods_out["LogisticRegression_ablate_session_params"]["budgets"].get("10%", {})
    ablate_vol_10 = methods_out["LogisticRegression_ablate_volume_counters"]["budgets"].get("10%", {})

    return {
        "metadata": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "stage": "S3",
            "dataset": dataset_label,
            "label_key": resolved_label_key,
            "raw_rows_loaded": raw_test_count,
            "dropped_prefix_count": dropped_prefix,
            "evaluated_sessions": n_sessions,
            "total_positives": total_positives,
            "total_negatives": total_negatives,
            "base_rate": round(base_rate, 6),
            "budgets_evaluated": [f"{b * 100:g}%" for b in budgets],
            "model_artifact": str(model_path),
            "model_sha256": model_sha256,
            "model_features": list(S3_FEATURES),
            "seed": seed,
            "synthetic_data_used": False,
        },
        "methods": methods_out,
        "controls": {
            "split_verification": split_verification,
            "feature_availability": S3_FEATURE_AVAILABILITY,
            "volume_ablation": {
                "full_model_recall_10pct": ml_10.get("recall"),
                "ablate_session_params_recall_10pct": ablate_params_10.get("recall"),
                "ablate_all_volume_counters_recall_10pct": ablate_vol_10.get("recall"),
                "full_model_pr_auc": methods_out["LogisticRegression(C=0.01)"]["pr_auc"],
                "ablate_session_params_pr_auc": methods_out["LogisticRegression_ablate_session_params"]["pr_auc"],
                "ablate_all_volume_counters_pr_auc": methods_out["LogisticRegression_ablate_volume_counters"]["pr_auc"],
            },
            "shuffled_label_controls": shuffle_controls,
            "event_prefix_check": event_prefix_status,
            "skipped_evaluations": skipped_evaluations,
        },
    }


def evaluate_s3_pipeline(
    *,
    model_path: Path = DEFAULT_MODEL_PATH,
    test_path: Path = DEFAULT_TEST_DATA_PATH,
    train_path: Optional[Path] = None,
    val_path: Optional[Path] = None,
    splits_path: Optional[Path] = DEFAULT_SPLITS_PATH,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    seed: int = DEFAULT_SEED,
    sample_limit: Optional[int] = None,
    event_prefix_path: Optional[Path] = None,
    require_event_prefix: bool = False,
) -> Dict[str, Any]:
    """Load real splits from disk and execute end-to-end held-out S3 empirical evaluation."""
    test_records, _ = load_records_from_path(
        test_path, expected_split="test", sample_limit=sample_limit, apply_s3_filter=True
    )

    train_records: Optional[List[Dict[str, Any]]] = None
    if train_path is not None:
        train_records, _ = load_records_from_path(
            train_path, expected_split="train", sample_limit=sample_limit, apply_s3_filter=False
        )

    val_records: Optional[List[Dict[str, Any]]] = None
    if val_path is not None:
        val_records, _ = load_records_from_path(
            val_path, expected_split="val", sample_limit=sample_limit, apply_s3_filter=True
        )

    return evaluate_s3_from_records(
        test_records,
        model_path=model_path,
        train_records=train_records,
        val_records=val_records,
        splits_path=splits_path,
        budgets=budgets,
        seed=seed,
        apply_s3_filter=False,  # already applied during load_records_from_path
        dataset_label=str(test_path),
        event_prefix_path=event_prefix_path,
        require_event_prefix=require_event_prefix,
    )


def plot_precision_recall_curves(metrics_data: Dict[str, Any], output_path: Path) -> None:
    """Render Precision-Recall curves strictly from computed empirical curve points."""
    methods = metrics_data.get("methods", {})
    if not methods:
        raise ValueError("Cannot plot PR curves: metrics_data['methods'] is empty.")

    base_rate = float(metrics_data["metadata"]["base_rate"])
    plot_specs = [
        ("LogisticRegression(C=0.01)", "ML: LogisticRegression(C=0.01)", "#1f77b4", "-", 2.4),
        ("LogisticRegression_ablate_volume_counters", "ML Ablation: No Volume Counters", "#9467bd", ":", 1.8),
        ("NegativeActivity_label_free", "Control: Negative Activity (Label-Free)", "#d62728", "--", 2.0),
        ("R7_decision_tree", "Rule: R7 Decision Tree", "#2ca02c", "--", 1.9),
        ("R6_failed_logins", "Rule: R6 Failed Logins", "#ff7f0e", "-.", 1.9),
    ]

    fig, ax = plt.subplots(figsize=(10, 7), dpi=300)
    plotted_any = False

    for key, label_prefix, color, linestyle, linewidth in plot_specs:
        entry = methods.get(key)
        if not entry:
            continue
        curve = entry.get("pr_curve")
        if not curve or not curve.get("recalls") or not curve.get("precisions"):
            raise ValueError(f"Method {key!r} is missing real computed pr_curve arrays.")
        recalls = curve["recalls"]
        precisions = curve["precisions"]
        if len(recalls) != len(precisions) or len(recalls) < 2:
            raise ValueError(f"Method {key!r} has invalid pr_curve dimensions.")

        ax.step(
            recalls,
            precisions,
            where="pre",
            label=f"{label_prefix} (PR-AUC = {entry['pr_auc']:.4f})",
            color=color,
            linestyle=linestyle,
            linewidth=linewidth,
        )
        plotted_any = True

        budget_markers = [("1%", "o", 7), ("5%", "s", 7), ("10%", "^", 9), ("20%", "D", 7)]
        for b_str, marker, size in budget_markers:
            b_metrics = entry.get("budgets", {}).get(b_str)
            if not b_metrics:
                continue
            ax.plot(
                b_metrics["recall"],
                b_metrics["precision"],
                marker=marker,
                markersize=size,
                color=color,
                markeredgecolor="black",
                markeredgewidth=0.9,
            )

    if not plotted_any:
        raise ValueError("No valid computed method curves present in metrics_data.")

    ax.axhline(base_rate, color="gray", linestyle=":", linewidth=1.4, label=f"Random Base Rate ({base_rate:.4f})")
    ax.set_title("Stage S3 Empirical Precision-Recall Curves by Escalation Budget", fontsize=13, fontweight="bold", pad=12)
    ax.set_xlabel("Recall (True Positive Rate)", fontsize=11, labelpad=8)
    ax.set_ylabel("Precision (Positive Predictive Value)", fontsize=11, labelpad=8)
    ax.set_xlim([0.0, 1.02])
    ax.set_ylim([0.0, 1.02])
    ax.grid(True, linestyle="--", alpha=0.55)
    ax.legend(loc="upper right", frameon=True, framealpha=0.95, fontsize=9)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=300)
    plt.close(fig)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Empirical Stage S3 ML evaluation pipeline")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH, help="Path to saved model_s3.json")
    parser.add_argument("--test-data", type=Path, default=DEFAULT_TEST_DATA_PATH, help="Path to held-out test dataset (.parquet/.jsonl)")
    parser.add_argument("--train-data", type=Path, default=None, help="Optional path to train split for R5/R7 and train-shuffle control")
    parser.add_argument("--val-data", type=Path, default=None, help="Optional path to validation split for IP/session overlap verification")
    parser.add_argument("--splits", type=Path, default=DEFAULT_SPLITS_PATH, help="Path to splits.json for temporal day verification")
    parser.add_argument("--event-prefix-data", type=Path, default=None, help="Optional path to strict event-prefix dataset")
    parser.add_argument("--require-event-prefix", action="store_true", help="Fail if event-prefix dataset is unavailable")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory for evaluation_metrics.json and curves.png")
    parser.add_argument("--budgets", type=float, nargs="+", default=list(DEFAULT_BUDGETS), help="Escalation budgets in (0, 1]")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Deterministic seed")
    parser.add_argument("--limit", type=int, default=None, help="Optional sample limit")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    train_path = args.train_data
    if train_path is None and args.test_data.resolve() == DEFAULT_TEST_DATA_PATH.resolve() and DEFAULT_TRAIN_DATA_PATH.is_file():
        train_path = DEFAULT_TRAIN_DATA_PATH
    val_path = args.val_data
    if val_path is None and args.test_data.resolve() == DEFAULT_TEST_DATA_PATH.resolve() and DEFAULT_VAL_DATA_PATH.is_file():
        val_path = DEFAULT_VAL_DATA_PATH

    try:
        metrics_data = evaluate_s3_pipeline(
            model_path=args.model,
            test_path=args.test_data,
            train_path=train_path,
            val_path=val_path,
            splits_path=args.splits,
            budgets=args.budgets,
            seed=args.seed,
            sample_limit=args.limit,
            event_prefix_path=args.event_prefix_data,
            require_event_prefix=args.require_event_prefix,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: Empirical evaluation aborted: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "evaluation_metrics.json"
    curves_path = out_dir / "curves.png"

    json_path.write_text(json.dumps(metrics_data, indent=2) + "\n", encoding="utf-8")
    plot_precision_recall_curves(metrics_data, curves_path)
    print(f"Saved empirical evaluation metrics to: {json_path}")
    print(f"Saved empirical PR curves plot to: {curves_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
