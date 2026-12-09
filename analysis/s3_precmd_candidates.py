"""Sprint 13 candidate model development, distribution shift check, and evaluation on `s3_precmd_v2`.

Trains and compares three candidate ML families (Regularized Logistic Regression,
Random Forest, and Newton Log-Loss Gradient Boosted Trees) strictly using the
12 `s3_precmd_v2` features fitted on training records only, selects the winner
exclusively on validation metrics, evaluates once on held-out test records, and
never modifies `models/model_s3.json` or historical evaluation artifacts.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import duckdb
import numpy as np

from analysis.exp0_evaluation_metrics import (
    compute_calibration_metrics,
    evaluate_scorer_over_budgets,
    fit_diagnostic_logreg_l2,
)
from analysis.exp0_rules import metrics_at_budget, pr_auc_score, score_r0_random
from gatekeeper.features import (
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    s3_precmd_vector,
    validate_s3_precmd_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET_DIR = PROJECT_ROOT / "results" / "exp1_precmd_dataset_20261209"
DEFAULT_MODELS_DIR = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2"
DEFAULT_RESULTS_DIR = PROJECT_ROOT / "results" / "exp2_precmd_candidates_20261209"
DEFAULT_ORIGINAL_MODEL_PATH = PROJECT_ROOT / "models" / "model_s3.json"
DEFAULT_BUDGETS: Tuple[float, ...] = (0.01, 0.05, 0.10, 0.20)
DEFAULT_SEED = 20261111
_LEGACY_S3_FEATURES = frozenset(STAGE_ALLOWED_FEATURES["S3"])


def _compute_sample_weights(y: np.ndarray, class_weight: Optional[str]) -> np.ndarray:
    n = len(y)
    if class_weight is None:
        return np.ones(n, dtype=np.float64)
    if class_weight == "balanced":
        pos = float(np.sum(y == 1))
        neg = float(n - pos)
        if pos == 0.0 or neg == 0.0:
            return np.ones(n, dtype=np.float64)
        return np.where(y == 1, n / (2.0 * pos), n / (2.0 * neg))
    raise ValueError(f"Unsupported class_weight {class_weight!r}; expected None or 'balanced'")


def load_precmd_parquet_split(
    parquet_path: Path,
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> Tuple[np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    """Load validated `(X, y, meta_rows)` from an `s3_precmd_v2` Parquet split."""
    validate_s3_precmd_schema(schema_version)
    path = Path(parquet_path)
    if not path.is_file():
        raise FileNotFoundError(f"Missing s3_precmd_v2 Parquet split: {path}")

    conn = duckdb.connect()
    try:
        cols_info = conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{path.as_posix()}')").fetchall()
        col_names = [r[0] for r in cols_info]
        missing = [f for f in (*S3_PRECMD_FEATURES, "v_full", "schema_version") if f not in col_names]
        if missing:
            raise ValueError(f"Parquet {path} missing required columns: {missing}")
        legacy_overlap = sorted(set(col_names) & _LEGACY_S3_FEATURES)
        if legacy_overlap:
            raise ValueError(f"Parquet {path} contains legacy aggregate columns: {legacy_overlap}")

        cur = conn.execute(f"SELECT * FROM read_parquet('{path.as_posix()}')")
        cols = [d[0] for d in cur.description]
        raw_rows = cur.fetchall()
    finally:
        conn.close()

    records = [dict(zip(cols, row)) for row in raw_rows]
    X, y = records_to_matrix(records, schema_version=schema_version)
    return X, y, records


def records_to_matrix(
    records: Sequence[Mapping[str, Any]],
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> Tuple[np.ndarray, np.ndarray]:
    """Extract strict `s3_precmd_v2` integer feature matrix X and binary label vector y."""
    validate_s3_precmd_schema(schema_version)
    if not records:
        raise ValueError("Dataset split must not be empty.")

    X_rows: List[List[int]] = []
    y_rows: List[int] = []
    for idx, row in enumerate(records):
        if "schema_version" in row and row["schema_version"] != schema_version:
            raise ValueError(f"Row {idx}: schema_version mismatch {row['schema_version']!r} != {schema_version!r}")
        for feat in S3_PRECMD_FEATURES:
            if feat not in row:
                raise ValueError(f"Row {idx}: missing required pre-command feature {feat!r}")
            val = row[feat]
            if isinstance(val, bool) or val is None or not isinstance(val, (int, float, np.integer, np.floating)):
                raise ValueError(f"Row {idx}: invalid feature {feat!r}={val!r}")
            fval = float(val)
            if not math.isfinite(fval) or fval < 0:
                raise ValueError(f"Row {idx}: non-finite or negative feature {feat!r}={val!r}")

        lbl = row.get("v_full")
        if isinstance(lbl, bool) or lbl not in (0, 1):
            raise ValueError(f"Row {idx}: invalid binary label v_full={lbl!r}")
        X_rows.append(s3_precmd_vector(row, schema_version=schema_version))
        y_rows.append(int(lbl))

    return np.asarray(X_rows, dtype=np.float64), np.asarray(y_rows, dtype=np.int64)


class CandidateLogisticModel:
    """Serializable L2-regularized Logistic Regression on `s3_precmd_v2` features."""

    def __init__(
        self,
        *,
        C: float = 1.0,
        class_weight: Optional[str] = None,
        scaler: str = "standard",
        max_iter: int = 50,
    ) -> None:
        self.C = float(C)
        self.class_weight = class_weight
        self.scaler = scaler
        self.max_iter = int(max_iter)
        self.bias: float = 0.0
        self.weights: List[float] = []
        self.center: List[float] = []
        self.scale: List[float] = []
        self.feature_names: List[str] = list(S3_PRECMD_FEATURES)
        self.schema_version: str = S3_PRECMD_SCHEMA_VERSION

    def fit(self, X_train: np.ndarray, y_train: np.ndarray) -> CandidateLogisticModel:
        if X_train.ndim != 2 or X_train.shape[1] != len(S3_PRECMD_FEATURES):
            raise ValueError(f"Expected X_train shape (n, {len(S3_PRECMD_FEATURES)}), got {X_train.shape}")
        res = fit_diagnostic_logreg_l2(
            X_train.tolist(),
            y_train.tolist(),
            C=self.C,
            class_weight=self.class_weight,
            scaler=self.scaler,
            max_iter=self.max_iter,
        )
        self.bias = float(res["bias"])
        self.weights = [float(w) for w in res["weights"]]
        self.center = [float(c) for c in res["center"]]
        self.scale = [float(s) for s in res["scale"]]
        return self

    def predict_proba(self, X: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] != len(self.weights):
            raise ValueError("Feature dimension mismatch in CandidateLogisticModel.predict_proba.")
        center = np.asarray(self.center, dtype=np.float64)
        scale = np.asarray(self.scale, dtype=np.float64)
        weights = np.asarray(self.weights, dtype=np.float64)
        xs = (arr - center) / scale
        logits = np.clip(self.bias + xs @ weights, -20.0, 20.0)
        return (1.0 / (1.0 + np.exp(-logits))).tolist()

    def feature_summary(self) -> Dict[str, float]:
        return {
            fname: round(float(w), 6)
            for fname, w in zip(self.feature_names, self.weights)
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "LogisticRegression",
            "schema_version": self.schema_version,
            "features": list(self.feature_names),
            "hyperparameters": {
                "C": self.C,
                "class_weight": self.class_weight,
                "scaler": self.scaler,
                "max_iter": self.max_iter,
            },
            "preprocessing": {
                "scaler": self.scaler,
                "center": list(self.center),
                "scale": list(self.scale),
            },
            "bias": self.bias,
            "weights": list(self.weights),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> CandidateLogisticModel:
        validate_s3_precmd_schema(str(payload.get("schema_version", "")))
        if list(payload.get("features") or []) != list(S3_PRECMD_FEATURES):
            raise ValueError("CandidateLogisticModel feature schema mismatch.")
        hp = payload.get("hyperparameters", {})
        pp = payload.get("preprocessing", {})
        obj = cls(
            C=float(hp.get("C", 1.0)),
            class_weight=hp.get("class_weight"),
            scaler=str(hp.get("scaler", "standard")),
            max_iter=int(hp.get("max_iter", 50)),
        )
        obj.bias = float(payload["bias"])
        obj.weights = [float(x) for x in payload["weights"]]
        obj.center = [float(x) for x in pp["center"]]
        obj.scale = [float(x) for x in pp["scale"]]
        return obj


def _fit_classification_tree_vectorized(
    X: np.ndarray,
    y: np.ndarray,
    sample_weights: np.ndarray,
    *,
    max_depth: int,
    min_samples_leaf: int,
    max_features: int,
    rng: np.random.Generator,
    impurity_gains: np.ndarray,
) -> Dict[str, Any]:
    """Fit a fast deterministic weighted CART classification tree using sorted threshold scans."""
    n_features = X.shape[1]
    total_w = float(np.sum(sample_weights))

    def _build(indices: np.ndarray, depth: int) -> Dict[str, Any]:
        w_sub = sample_weights[indices]
        y_sub = y[indices]
        w_tot = float(np.sum(w_sub))
        w_pos = float(np.sum(w_sub * y_sub))
        prob = (w_pos / w_tot) if w_tot > 0.0 else 0.0
        if (
            depth >= max_depth
            or len(indices) < 2 * min_samples_leaf
            or w_pos <= 0.0
            or w_pos >= w_tot
        ):
            return {"leaf": True, "prob": round(prob, 8)}

        p_node = w_pos / w_tot
        parent_gini = 2.0 * p_node * (1.0 - p_node)
        best_gain = 0.0
        best_feat = -1
        best_thresh = 0.0

        feat_pool = (
            rng.choice(n_features, size=min(max_features, n_features), replace=False)
            if max_features < n_features
            else np.arange(n_features)
        )
        for f_idx in feat_pool:
            col = X[indices, f_idx]
            order = np.argsort(col, kind="mergesort")
            col_s = col[order]
            if col_s[0] == col_s[-1]:
                continue
            w_s = w_sub[order]
            wy_s = w_s * y_sub[order]
            cum_w = np.cumsum(w_s)
            cum_wy = np.cumsum(wy_s)

            # Candidate split positions strictly where adjacent sorted feature values differ
            diff_pos = np.where(col_s[:-1] != col_s[1:])[0]
            valid_mask = (diff_pos + 1 >= min_samples_leaf) & (len(indices) - (diff_pos + 1) >= min_samples_leaf)
            cand = diff_pos[valid_mask]
            if len(cand) == 0:
                continue

            w_l = cum_w[cand]
            w_r = w_tot - w_l
            wy_l = cum_wy[cand]
            wy_r = w_pos - wy_l

            p_l = wy_l / np.maximum(w_l, 1e-12)
            p_r = wy_r / np.maximum(w_r, 1e-12)
            gini_split = (w_l / w_tot) * (2.0 * p_l * (1.0 - p_l)) + (w_r / w_tot) * (2.0 * p_r * (1.0 - p_r))
            gains = parent_gini - gini_split
            top_i = int(np.argmax(gains))
            if gains[top_i] > best_gain + 1e-9:
                best_gain = float(gains[top_i])
                best_feat = int(f_idx)
                pos = int(cand[top_i])
                best_thresh = 0.5 * float(col_s[pos] + col_s[pos + 1])

        if best_feat < 0:
            return {"leaf": True, "prob": round(prob, 8)}

        impurity_gains[best_feat] += (w_tot / max(total_w, 1e-12)) * best_gain
        left_mask = X[indices, best_feat] <= best_thresh
        return {
            "leaf": False,
            "feature": best_feat,
            "threshold": round(best_thresh, 6),
            "left": _build(indices[left_mask], depth + 1),
            "right": _build(indices[~left_mask], depth + 1),
        }

    return _build(np.arange(X.shape[0]), 0)


def _predict_tree_batch(node: Mapping[str, Any], X: np.ndarray, key: str = "prob") -> np.ndarray:
    if node.get("leaf", False):
        return np.full(X.shape[0], float(node[key]), dtype=np.float64)
    feat = int(node["feature"])
    thresh = float(node["threshold"])
    mask = X[:, feat] <= thresh
    out = np.empty(X.shape[0], dtype=np.float64)
    if np.any(mask):
        out[mask] = _predict_tree_batch(node["left"], X[mask], key=key)
    if np.any(~mask):
        out[~mask] = _predict_tree_batch(node["right"], X[~mask], key=key)
    return out


class NumpyRandomForestClassifier:
    """Deterministic vectorized Random Forest on `s3_precmd_v2` features."""

    def __init__(
        self,
        *,
        n_estimators: int = 40,
        max_depth: int = 6,
        min_samples_leaf: int = 20,
        max_features: int = 4,
        class_weight: Optional[str] = None,
        seed: int = DEFAULT_SEED,
    ) -> None:
        self.n_estimators = int(n_estimators)
        self.max_depth = int(max_depth)
        self.min_samples_leaf = int(min_samples_leaf)
        self.max_features = int(max_features)
        self.class_weight = class_weight
        self.seed = int(seed)
        self.trees: List[Dict[str, Any]] = []
        self.feature_importances_: List[float] = []
        self.feature_names: List[str] = list(S3_PRECMD_FEATURES)
        self.schema_version: str = S3_PRECMD_SCHEMA_VERSION

    def fit(self, X_train: np.ndarray, y_train: np.ndarray) -> NumpyRandomForestClassifier:
        if X_train.ndim != 2 or X_train.shape[1] != len(S3_PRECMD_FEATURES):
            raise ValueError(f"Expected X_train shape (n, {len(S3_PRECMD_FEATURES)}), got {X_train.shape}")
        n = X_train.shape[0]
        rng = np.random.Generator(np.random.PCG64(self.seed))
        base_w = _compute_sample_weights(y_train, self.class_weight)
        gains = np.zeros(X_train.shape[1], dtype=np.float64)
        self.trees = []

        for _ in range(self.n_estimators):
            boot_idx = rng.integers(0, n, size=n)
            tree = _fit_classification_tree_vectorized(
                X_train[boot_idx],
                y_train[boot_idx],
                base_w[boot_idx],
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                max_features=self.max_features,
                rng=rng,
                impurity_gains=gains,
            )
            self.trees.append(tree)

        tot_g = float(np.sum(gains))
        self.feature_importances_ = (
            [round(float(g / tot_g), 6) for g in gains] if tot_g > 0.0 else [0.0] * len(S3_PRECMD_FEATURES)
        )
        return self

    def predict_proba(self, X: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X, dtype=np.float64)
        if not self.trees:
            raise ValueError("NumpyRandomForestClassifier has not been fitted.")
        acc = np.zeros(arr.shape[0], dtype=np.float64)
        for tree in self.trees:
            acc += _predict_tree_batch(tree, arr, key="prob")
        return (acc / len(self.trees)).tolist()

    def feature_summary(self) -> Dict[str, float]:
        return dict(zip(self.feature_names, self.feature_importances_))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "RandomForestClassifier",
            "schema_version": self.schema_version,
            "features": list(self.feature_names),
            "hyperparameters": {
                "n_estimators": self.n_estimators,
                "max_depth": self.max_depth,
                "min_samples_leaf": self.min_samples_leaf,
                "max_features": self.max_features,
                "class_weight": self.class_weight,
                "seed": self.seed,
            },
            "preprocessing": {"scaler": "none"},
            "feature_importances": list(self.feature_importances_),
            "trees": self.trees,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> NumpyRandomForestClassifier:
        validate_s3_precmd_schema(str(payload.get("schema_version", "")))
        if list(payload.get("features") or []) != list(S3_PRECMD_FEATURES):
            raise ValueError("NumpyRandomForestClassifier feature schema mismatch.")
        hp = payload.get("hyperparameters", {})
        obj = cls(
            n_estimators=int(hp.get("n_estimators", 40)),
            max_depth=int(hp.get("max_depth", 6)),
            min_samples_leaf=int(hp.get("min_samples_leaf", 20)),
            max_features=int(hp.get("max_features", 4)),
            class_weight=hp.get("class_weight"),
            seed=int(hp.get("seed", DEFAULT_SEED)),
        )
        obj.feature_importances_ = [float(v) for v in payload.get("feature_importances", [])]
        obj.trees = list(payload["trees"])
        return obj


def _fit_newton_gbdt_tree(
    X: np.ndarray,
    grad: np.ndarray,
    hess: np.ndarray,
    *,
    max_depth: int,
    min_samples_leaf: int,
    l2_reg: float,
    split_gains: np.ndarray,
) -> Dict[str, Any]:
    """Fit one second-order binary log-loss gradient boosting tree."""
    n_features = X.shape[1]

    def _build(indices: np.ndarray, depth: int) -> Dict[str, Any]:
        G = float(np.sum(grad[indices]))
        H = float(np.sum(hess[indices]))
        leaf_val = float(np.clip(-G / (H + l2_reg), -5.0, 5.0)) if (H + l2_reg) > 0.0 else 0.0
        if depth >= max_depth or len(indices) < 2 * min_samples_leaf or H <= 1e-9:
            return {"leaf": True, "val": round(leaf_val, 8)}

        parent_score = (G * G) / (H + l2_reg)
        best_gain = 0.0
        best_feat = -1
        best_thresh = 0.0

        for f_idx in range(n_features):
            col = X[indices, f_idx]
            order = np.argsort(col, kind="mergesort")
            col_s = col[order]
            if col_s[0] == col_s[-1]:
                continue
            g_s = grad[indices][order]
            h_s = hess[indices][order]
            cum_g = np.cumsum(g_s)
            cum_h = np.cumsum(h_s)

            diff_pos = np.where(col_s[:-1] != col_s[1:])[0]
            valid_mask = (diff_pos + 1 >= min_samples_leaf) & (len(indices) - (diff_pos + 1) >= min_samples_leaf)
            cand = diff_pos[valid_mask]
            if len(cand) == 0:
                continue

            G_l = cum_g[cand]
            H_l = cum_h[cand]
            G_r = G - G_l
            H_r = H - H_l
            gains = 0.5 * ((G_l * G_l) / (H_l + l2_reg) + (G_r * G_r) / (H_r + l2_reg) - parent_score)
            top_i = int(np.argmax(gains))
            if gains[top_i] > best_gain + 1e-9:
                best_gain = float(gains[top_i])
                best_feat = int(f_idx)
                pos = int(cand[top_i])
                best_thresh = 0.5 * float(col_s[pos] + col_s[pos + 1])

        if best_feat < 0:
            return {"leaf": True, "val": round(leaf_val, 8)}

        split_gains[best_feat] += best_gain
        left_mask = X[indices, best_feat] <= best_thresh
        return {
            "leaf": False,
            "feature": best_feat,
            "threshold": round(best_thresh, 6),
            "left": _build(indices[left_mask], depth + 1),
            "right": _build(indices[~left_mask], depth + 1),
        }

    return _build(np.arange(X.shape[0]), 0)


class NumpyGradientBoostingClassifier:
    """Deterministic second-order log-loss Gradient Boosted Trees on `s3_precmd_v2`."""

    def __init__(
        self,
        *,
        n_estimators: int = 50,
        learning_rate: float = 0.08,
        max_depth: int = 4,
        min_samples_leaf: int = 20,
        l2_regularization: float = 10.0,
        class_weight: Optional[str] = None,
        seed: int = DEFAULT_SEED,
    ) -> None:
        self.n_estimators = int(n_estimators)
        self.learning_rate = float(learning_rate)
        self.max_depth = int(max_depth)
        self.min_samples_leaf = int(min_samples_leaf)
        self.l2_regularization = float(l2_regularization)
        self.class_weight = class_weight
        self.seed = int(seed)
        self.init_logit: float = 0.0
        self.trees: List[Dict[str, Any]] = []
        self.feature_importances_: List[float] = []
        self.feature_names: List[str] = list(S3_PRECMD_FEATURES)
        self.schema_version: str = S3_PRECMD_SCHEMA_VERSION

    def fit(self, X_train: np.ndarray, y_train: np.ndarray) -> NumpyGradientBoostingClassifier:
        if X_train.ndim != 2 or X_train.shape[1] != len(S3_PRECMD_FEATURES):
            raise ValueError(f"Expected X_train shape (n, {len(S3_PRECMD_FEATURES)}), got {X_train.shape}")
        w = _compute_sample_weights(y_train, self.class_weight)
        p0 = float(np.clip(np.average(y_train, weights=w), 1e-6, 1.0 - 1e-6))
        self.init_logit = math.log(p0 / (1.0 - p0))
        F = np.full(X_train.shape[0], self.init_logit, dtype=np.float64)
        gains = np.zeros(X_train.shape[1], dtype=np.float64)
        self.trees = []

        for _ in range(self.n_estimators):
            z = np.clip(F, -20.0, 20.0)
            p = 1.0 / (1.0 + np.exp(-z))
            grad = w * (p - y_train)
            hess = w * np.maximum(p * (1.0 - p), 1e-6)
            tree = _fit_newton_gbdt_tree(
                X_train,
                grad,
                hess,
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                l2_reg=self.l2_regularization,
                split_gains=gains,
            )
            F += self.learning_rate * _predict_tree_batch(tree, X_train, key="val")
            self.trees.append(tree)

        tot_g = float(np.sum(gains))
        self.feature_importances_ = (
            [round(float(g / tot_g), 6) for g in gains] if tot_g > 0.0 else [0.0] * len(S3_PRECMD_FEATURES)
        )
        return self

    def predict_proba(self, X: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X, dtype=np.float64)
        if not self.trees:
            raise ValueError("NumpyGradientBoostingClassifier has not been fitted.")
        F = np.full(arr.shape[0], self.init_logit, dtype=np.float64)
        for tree in self.trees:
            F += self.learning_rate * _predict_tree_batch(tree, arr, key="val")
        logits = np.clip(F, -20.0, 20.0)
        return (1.0 / (1.0 + np.exp(-logits))).tolist()

    def feature_summary(self) -> Dict[str, float]:
        return dict(zip(self.feature_names, self.feature_importances_))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "GradientBoostingClassifier",
            "schema_version": self.schema_version,
            "features": list(self.feature_names),
            "hyperparameters": {
                "n_estimators": self.n_estimators,
                "learning_rate": self.learning_rate,
                "max_depth": self.max_depth,
                "min_samples_leaf": self.min_samples_leaf,
                "l2_regularization": self.l2_regularization,
                "class_weight": self.class_weight,
                "seed": self.seed,
            },
            "preprocessing": {"scaler": "none"},
            "init_logit": self.init_logit,
            "feature_importances": list(self.feature_importances_),
            "trees": self.trees,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> NumpyGradientBoostingClassifier:
        validate_s3_precmd_schema(str(payload.get("schema_version", "")))
        if list(payload.get("features") or []) != list(S3_PRECMD_FEATURES):
            raise ValueError("NumpyGradientBoostingClassifier feature schema mismatch.")
        hp = payload.get("hyperparameters", {})
        obj = cls(
            n_estimators=int(hp.get("n_estimators", 50)),
            learning_rate=float(hp.get("learning_rate", 0.08)),
            max_depth=int(hp.get("max_depth", 4)),
            min_samples_leaf=int(hp.get("min_samples_leaf", 20)),
            l2_regularization=float(hp.get("l2_regularization", 10.0)),
            class_weight=hp.get("class_weight"),
            seed=int(hp.get("seed", DEFAULT_SEED)),
        )
        obj.init_logit = float(payload["init_logit"])
        obj.feature_importances_ = [float(v) for v in payload.get("feature_importances", [])]
        obj.trees = list(payload["trees"])
        return obj


def load_candidate_model(path: Path) -> Any:
    """Load any serialized Sprint 13 candidate JSON artifact deterministically."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    fam = data.get("model_family")
    if fam == "LogisticRegression":
        return CandidateLogisticModel.from_dict(data), data
    if fam == "RandomForestClassifier":
        return NumpyRandomForestClassifier.from_dict(data), data
    if fam == "GradientBoostingClassifier":
        return NumpyGradientBoostingClassifier.from_dict(data), data
    raise ValueError(f"Unsupported candidate model_family: {fam!r}")


def save_candidate_model(model: Any, path: Path, metadata: Optional[Mapping[str, Any]] = None) -> str:
    """Serialize candidate model + metadata JSON and return its SHA-256 hex digest."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = model.to_dict()
    if metadata:
        payload["training_metadata"] = dict(metadata)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return hashlib.sha256(out_path.read_bytes()).hexdigest()


def analyze_split_shift(
    splits_data: Mapping[str, Tuple[np.ndarray, np.ndarray, List[Dict[str, Any]]]],
) -> Dict[str, Any]:
    """Compute distribution shift diagnostics across train, validation, and test splits."""
    report: Dict[str, Any] = {"splits": {}, "cross_split_overlap": {}}
    session_sets: Dict[str, set[str]] = {}
    visitor_sets: Dict[str, set[str]] = {}

    for split_name, (X, y, rows) in splits_data.items():
        n = len(y)
        pos = int(np.sum(y))
        dcmd = np.asarray([int(r.get("distinct_cmd_count", 0)) for r in rows])
        htr = np.asarray([int(r.get("has_transfer", 0)) for r in rows])
        htcp = np.asarray([int(r.get("has_tcpip", 0)) for r in rows])
        label_ok = bool(np.all(y == ((dcmd >= 5) | (htr > 0) | (htcp > 0)).astype(np.int64)))

        session_sets[split_name] = {str(r["session_key"]) for r in rows}
        visitor_sets[split_name] = {
            str(r["visitor_id"]) for r in rows if r.get("identity_status") == "ATTRIBUTED"
        }

        feat_stats: Dict[str, Any] = {}
        for j, fname in enumerate(S3_PRECMD_FEATURES):
            col = X[:, j]
            gt0 = col > 0
            eq0 = col == 0
            feat_stats[fname] = {
                "min": round(float(np.min(col)), 6),
                "p50": round(float(np.median(col)), 6),
                "p95": round(float(np.quantile(col, 0.95)), 6),
                "max": round(float(np.max(col)), 6),
                "mean": round(float(np.mean(col)), 6),
                "std": round(float(np.std(col)), 6),
                "nonzero_fraction": round(float(np.mean(gt0)), 6),
                "pos_rate_gt_0": round(float(np.mean(y[gt0])), 6) if np.any(gt0) else None,
                "pos_rate_eq_0": round(float(np.mean(y[eq0])), 6) if np.any(eq0) else None,
            }

        cut_tot: Counter[str] = Counter()
        cut_pos: Counter[str] = Counter()
        for idx, r in enumerate(rows):
            ce = str(r.get("cutoff_event", "UNKNOWN"))
            cut_tot[ce] += 1
            cut_pos[ce] += int(y[idx])

        fam_stats: Dict[str, Any] = {}
        for fam in ("s1_is_go", "s1_is_libssh", "s1_is_openssh", "s1_is_paramiko"):
            j = S3_PRECMD_FEATURES.index(fam)
            m = X[:, j] == 1
            cnt = int(np.sum(m))
            p_cnt = int(np.sum(y[m])) if cnt else 0
            fam_stats[fam] = {
                "count": cnt,
                "fraction": round(cnt / max(1, n), 6),
                "positives": p_cnt,
                "pos_rate": round(p_cnt / cnt, 6) if cnt else None,
            }

        report["splits"][split_name] = {
            "rows": n,
            "unique_sessions": len(session_sets[split_name]),
            "unique_visitors": len(visitor_sets[split_name]),
            "positives": pos,
            "negatives": n - pos,
            "base_rate": round(pos / max(1, n), 6),
            "label_definition_consistent": label_ok,
            "positive_components": {
                "distinct_cmd_ge_5": int(np.sum(dcmd >= 5)),
                "has_transfer": int(np.sum(htr > 0)),
                "has_tcpip": int(np.sum(htcp > 0)),
            },
            "features": feat_stats,
            "cutoff_breakdown": {
                ce: {
                    "count": cnt,
                    "positives": cut_pos[ce],
                    "pos_rate": round(cut_pos[ce] / cnt, 6) if cnt else 0.0,
                }
                for ce, cnt in sorted(cut_tot.items())
            },
            "client_family_breakdown": fam_stats,
        }

    names = list(splits_data.keys())
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            report["cross_split_overlap"][f"{a}__{b}"] = {
                "sessions": len(session_sets[a] & session_sets[b]),
                "visitors": len(visitor_sets[a] & visitor_sets[b]),
            }
    return report


def evaluate_baselines_s3_precmd(
    X_eval: np.ndarray,
    y_eval: np.ndarray,
    *,
    train_prevalence: float,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    seed: int = DEFAULT_SEED,
) -> Dict[str, Any]:
    """Evaluate random, prevalence, majority, single-feature, and simple pre-command rules."""
    n = len(y_eval)
    y_list = y_eval.tolist()
    kex_i = S3_PRECMD_FEATURES.index("s1_kex_count")
    cip_i = S3_PRECMD_FEATURES.index("s1_cipher_count")
    mac_i = S3_PRECMD_FEATURES.index("s1_mac_count")
    ver_i = S3_PRECMD_FEATURES.index("s1_ver_len")
    lib_i = S3_PRECMD_FEATURES.index("s1_is_libssh")
    go_i = S3_PRECMD_FEATURES.index("s1_is_go")
    fail_i = S3_PRECMD_FEATURES.index("s2_failed_logins")
    pty_i = S3_PRECMD_FEATURES.index("pre_pty")

    baseline_scores: Dict[str, Tuple[str, List[float]]] = {
        "Baseline_R0_random": ("random_ranking", score_r0_random(n, seed=seed)),
        "Baseline_constant_prevalence": ("constant_prevalence", [float(train_prevalence)] * n),
        "Baseline_majority_class_zero": ("majority_class", [0.0] * n),
        "Rule_S1_kex_count": ("single_feature", X_eval[:, kex_i].tolist()),
        "Rule_S1_neg_kex_count": ("single_feature", (-X_eval[:, kex_i]).tolist()),
        "Rule_S1_cipher_count": ("single_feature", X_eval[:, cip_i].tolist()),
        "Rule_S1_mac_count": ("single_feature", X_eval[:, mac_i].tolist()),
        "Rule_S1_ver_len": ("single_feature", X_eval[:, ver_i].tolist()),
        "Rule_S1_is_libssh": ("simple_rule", X_eval[:, lib_i].tolist()),
        "Rule_S1_non_go": ("simple_rule", (1.0 - X_eval[:, go_i]).tolist()),
        "Rule_S2_failed_logins": ("simple_rule", X_eval[:, fail_i].tolist()),
        "Rule_S3_pre_pty": ("simple_rule", X_eval[:, pty_i].tolist()),
        "Rule_composite_libssh_or_failed": (
            "simple_rule",
            ((X_eval[:, lib_i] > 0) | (X_eval[:, fail_i] > 0)).astype(np.float64).tolist(),
        ),
    }

    results: Dict[str, Any] = {}
    for name, (btype, sc) in baseline_scores.items():
        ev = evaluate_scorer_over_budgets(sc, y_list, budgets=budgets)
        cal = compute_calibration_metrics([min(1.0, max(0.0, float(v))) for v in sc], y_list) if btype in ("random_ranking", "constant_prevalence", "majority_class", "simple_rule") else None
        results[name] = {
            "type": btype,
            "pr_auc": ev["pr_auc"],
            "budgets": ev["budgets"],
            "pr_curve": ev["pr_curve"],
            "calibration": cal,
        }
    return results


def _score_candidate_metrics(
    name: str,
    model_family: str,
    scores: Sequence[float],
    y: np.ndarray,
    *,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    feature_importance: Optional[Dict[str, float]] = None,
    hyperparameters: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    y_list = y.tolist()
    ev = evaluate_scorer_over_budgets(scores, y_list, budgets=budgets)
    cal = compute_calibration_metrics(scores, y_list)
    return {
        "name": name,
        "model_family": model_family,
        "hyperparameters": dict(hyperparameters or {}),
        "pr_auc": ev["pr_auc"],
        "budgets": ev["budgets"],
        "pr_curve": ev["pr_curve"],
        "calibration": cal,
        "feature_importance": feature_importance or {},
    }


def run_candidate_experiment(
    *,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    models_dir: Path = DEFAULT_MODELS_DIR,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    original_model_path: Path = DEFAULT_ORIGINAL_MODEL_PATH,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    seed: int = DEFAULT_SEED,
) -> Dict[str, Any]:
    """Train candidates on train, select strictly on validation, and evaluate once on test."""
    original_sha_before = hashlib.sha256(Path(original_model_path).read_bytes()).hexdigest()

    X_tr, y_tr, rows_tr = load_precmd_parquet_split(Path(dataset_dir) / f"train_{S3_PRECMD_SCHEMA_VERSION}.parquet")
    X_val, y_val, rows_val = load_precmd_parquet_split(Path(dataset_dir) / f"validation_{S3_PRECMD_SCHEMA_VERSION}.parquet")
    X_te, y_te, rows_te = load_precmd_parquet_split(Path(dataset_dir) / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet")

    shift_report = analyze_split_shift({
        "train": (X_tr, y_tr, rows_tr),
        "validation": (X_val, y_val, rows_val),
        "test": (X_te, y_te, rows_te),
    })
    for pair_key, ov in shift_report["cross_split_overlap"].items():
        if ov["sessions"] != 0 or ov["visitors"] != 0:
            raise ValueError(f"Split leakage detected across {pair_key}: {ov}")

    train_prev = float(np.mean(y_tr))
    val_baselines = evaluate_baselines_s3_precmd(X_val, y_val, train_prevalence=train_prev, budgets=budgets, seed=seed)

    # Define disciplined, lightweight pre-declared candidate configurations (train-fitted only).
    candidate_specs: List[Tuple[str, Any]] = [
        ("LR_C0.1_unbalanced", CandidateLogisticModel(C=0.1, class_weight=None, scaler="standard")),
        ("LR_C1.0_unbalanced", CandidateLogisticModel(C=1.0, class_weight=None, scaler="standard")),
        ("LR_C1.0_balanced", CandidateLogisticModel(C=1.0, class_weight="balanced", scaler="standard")),
        ("RF_40t_d5_unbalanced", NumpyRandomForestClassifier(n_estimators=40, max_depth=5, min_samples_leaf=25, max_features=4, class_weight=None, seed=seed)),
        ("RF_40t_d6_balanced", NumpyRandomForestClassifier(n_estimators=40, max_depth=6, min_samples_leaf=25, max_features=4, class_weight="balanced", seed=seed)),
        ("GBDT_50t_d3_lr0.08_unbal", NumpyGradientBoostingClassifier(n_estimators=50, learning_rate=0.08, max_depth=3, min_samples_leaf=25, l2_regularization=10.0, class_weight=None, seed=seed)),
        ("GBDT_60t_d4_lr0.08_unbal", NumpyGradientBoostingClassifier(n_estimators=60, learning_rate=0.08, max_depth=4, min_samples_leaf=25, l2_regularization=10.0, class_weight=None, seed=seed)),
        ("GBDT_60t_d4_lr0.08_bal", NumpyGradientBoostingClassifier(n_estimators=60, learning_rate=0.08, max_depth=4, min_samples_leaf=25, l2_regularization=10.0, class_weight="balanced", seed=seed)),
    ]

    trained_models: Dict[str, Any] = {}
    val_candidates: Dict[str, Any] = {}
    train_metrics: Dict[str, Any] = {}

    for cand_name, model in candidate_specs:
        model.fit(X_tr, y_tr)
        trained_models[cand_name] = model
        hp = model.to_dict()["hyperparameters"]
        fam = model.to_dict()["model_family"]
        imp = model.feature_summary()

        sc_tr = model.predict_proba(X_tr)
        train_metrics[cand_name] = _score_candidate_metrics(
            cand_name, fam, sc_tr, y_tr, budgets=(0.10,), feature_importance=imp, hyperparameters=hp
        )

        sc_val = model.predict_proba(X_val)
        val_candidates[cand_name] = _score_candidate_metrics(
            cand_name, fam, sc_val, y_val, budgets=budgets, feature_importance=imp, hyperparameters=hp
        )

    # Validation-only selection: highest validation PR-AUC, tie-break by Recall@10%, then lowest Brier score.
    selected_name = max(
        val_candidates.keys(),
        key=lambda k: (
            val_candidates[k]["pr_auc"],
            val_candidates[k]["budgets"]["10%"]["recall"],
            -val_candidates[k]["calibration"]["brier_score"],
        ),
    )

    # Also pick the best validation model per family to save cleanly under models/candidates/s3_precmd_v2/
    best_per_family: Dict[str, str] = {}
    for fam in ("LogisticRegression", "RandomForestClassifier", "GradientBoostingClassifier"):
        fam_keys = [k for k, v in val_candidates.items() if v["model_family"] == fam]
        best_per_family[fam] = max(
            fam_keys,
            key=lambda k: (
                val_candidates[k]["pr_auc"],
                val_candidates[k]["budgets"]["10%"]["recall"],
                -val_candidates[k]["calibration"]["brier_score"],
            ),
        )

    # Lock model choices BEFORE touching test split, then evaluate untouched test ONCE.
    test_baselines = evaluate_baselines_s3_precmd(X_te, y_te, train_prevalence=train_prev, budgets=budgets, seed=seed)
    test_candidates: Dict[str, Any] = {}
    for cand_name in set([selected_name, *best_per_family.values()]):
        model = trained_models[cand_name]
        sc_te = model.predict_proba(X_te)
        hp = model.to_dict()["hyperparameters"]
        fam = model.to_dict()["model_family"]
        test_candidates[cand_name] = _score_candidate_metrics(
            cand_name,
            fam,
            sc_te,
            y_te,
            budgets=budgets,
            feature_importance=model.feature_summary(),
            hyperparameters=hp,
        )

    # Save candidate artifacts separately
    models_out = Path(models_dir)
    models_out.mkdir(parents=True, exist_ok=True)
    saved_artifacts: Dict[str, Dict[str, Any]] = {}
    family_filenames = {
        "LogisticRegression": "logistic_regression_candidate.json",
        "RandomForestClassifier": "random_forest_candidate.json",
        "GradientBoostingClassifier": "gradient_boosting_candidate.json",
    }
    for fam, cname in best_per_family.items():
        fname = family_filenames[fam]
        fpath = models_out / fname
        meta = {
            "candidate_name": cname,
            "selected_overall": cname == selected_name,
            "trained_at_utc": datetime.now(timezone.utc).isoformat(),
            "train_rows": int(len(y_tr)),
            "train_positives": int(np.sum(y_tr)),
            "validation_rows": int(len(y_val)),
            "validation_pr_auc": val_candidates[cname]["pr_auc"],
            "validation_recall_10pct": val_candidates[cname]["budgets"]["10%"]["recall"],
            "validation_precision_10pct": val_candidates[cname]["budgets"]["10%"]["precision"],
            "validation_brier": val_candidates[cname]["calibration"]["brier_score"],
            "library_versions": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
                "duckdb": duckdb.__version__,
            },
        }
        sha = save_candidate_model(trained_models[cname], fpath, metadata=meta)
        saved_artifacts[fam] = {"candidate_name": cname, "path": str(fpath), "sha256": sha}

    sel_path = models_out / "selected_candidate.json"
    sel_sha = save_candidate_model(
        trained_models[selected_name],
        sel_path,
        metadata={
            "candidate_name": selected_name,
            "selection_criterion": "validation_pr_auc -> validation_recall_10pct -> min_brier",
            "selected_at_utc": datetime.now(timezone.utc).isoformat(),
            "train_rows": int(len(y_tr)),
            "validation_pr_auc": val_candidates[selected_name]["pr_auc"],
            "validation_recall_10pct": val_candidates[selected_name]["budgets"]["10%"]["recall"],
            "validation_precision_10pct": val_candidates[selected_name]["budgets"]["10%"]["precision"],
            "validation_brier": val_candidates[selected_name]["calibration"]["brier_score"],
            "library_versions": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
                "duckdb": duckdb.__version__,
            },
        },
    )
    saved_artifacts["selected_candidate"] = {"candidate_name": selected_name, "path": str(sel_path), "sha256": sel_sha}

    original_sha_after = hashlib.sha256(Path(original_model_path).read_bytes()).hexdigest()
    if original_sha_after != original_sha_before:
        raise RuntimeError("Original model_s3.json SHA-256 changed unexpectedly!")

    # Strip large pr_curve coordinate arrays for concise shift/summary reports if needed?
    # Keep full candidate_evaluation.json machine-readable (including PR curve points).
    res_out = Path(results_dir)
    res_out.mkdir(parents=True, exist_ok=True)
    shift_path = res_out / "distribution_shift_report.json"
    shift_path.write_text(json.dumps(shift_report, indent=2) + "\n", encoding="utf-8")

    eval_payload = {
        "metadata": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "schema_version": S3_PRECMD_SCHEMA_VERSION,
            "features": list(S3_PRECMD_FEATURES),
            "dataset_dir": str(dataset_dir),
            "original_model_path": str(original_model_path),
            "original_model_sha256": original_sha_after,
            "original_model_unchanged": True,
            "selection_rule": "validation_only (PR-AUC -> Recall@10% -> Brier)",
            "selected_candidate": selected_name,
            "best_per_family": best_per_family,
            "saved_candidate_artifacts": saved_artifacts,
            "seed": seed,
            "library_versions": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
                "duckdb": duckdb.__version__,
            },
        },
        "train_reference_metrics": train_metrics,
        "validation": {
            "rows": int(len(y_val)),
            "positives": int(np.sum(y_val)),
            "base_rate": round(float(np.mean(y_val)), 6),
            "baselines": val_baselines,
            "candidates": val_candidates,
        },
        "test_held_out": {
            "rows": int(len(y_te)),
            "positives": int(np.sum(y_te)),
            "base_rate": round(float(np.mean(y_te)), 6),
            "baselines": test_baselines,
            "candidates": test_candidates,
        },
    }
    eval_path = res_out / "candidate_evaluation.json"
    eval_path.write_text(json.dumps(eval_payload, indent=2) + "\n", encoding="utf-8")
    return eval_payload


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sprint 13 s3_precmd_v2 candidate training and evaluation")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    payload = run_candidate_experiment(
        dataset_dir=args.dataset_dir,
        models_dir=args.models_dir,
        results_dir=args.results_dir,
        seed=args.seed,
    )
    sel = payload["metadata"]["selected_candidate"]
    v = payload["validation"]["candidates"][sel]
    t = payload["test_held_out"]["candidates"][sel]
    print(f"Selected on validation: {sel} | Val PR-AUC={v['pr_auc']} R@10%={v['budgets']['10%']['recall']} | Test PR-AUC={t['pr_auc']} R@10%={t['budgets']['10%']['recall']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
