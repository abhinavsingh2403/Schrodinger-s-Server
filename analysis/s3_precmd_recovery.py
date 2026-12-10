"""Sprint 17 — Pre-Command ML Recovery & Generalization Pipeline (`s3_precmd_v3`).

Addresses Sprint 13/14 weaknesses (`s3_precmd_v2` banner-string dependence,
Paramiko false-positive collapse, limited tie resolution, and poor raw
calibration) using the leakage-free `s3_precmd_v3` schema without ever peeking
at or tuning on held-out test records (`test_s3_precmd_v3.parquet`).

All feature engineering, hyperparameter choices, visitor-grouped cross-validation,
and Platt probability calibration are fitted strictly on `train` and `validation`
before a single one-shot evaluation on `test`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import duckdb
import numpy as np

from analysis.exp0_evaluation_metrics import (
    compute_calibration_metrics,
    evaluate_scorer_over_budgets,
)
from analysis.exp0_rules import metrics_at_budget, pr_auc_score, score_r0_random
from analysis.s3_precmd_candidates import (
    DEFAULT_BUDGETS,
    DEFAULT_ORIGINAL_MODEL_PATH,
    DEFAULT_SEED,
    _compute_sample_weights,
    _fit_classification_tree_vectorized,
    _fit_newton_gbdt_tree,
    _predict_tree_batch,
    load_candidate_model,
)
from analysis.s3_precmd_validation import (
    apply_logistic_recalibration,
    audit_ranking_and_ties,
    cluster_bootstrap_metrics,
    evaluate_client_family_subgroups,
    fit_logistic_recalibration,
    paired_cluster_bootstrap_delta,
    verify_frozen_artifacts,
)
from gatekeeper.features import (
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    S3_PRECMD_V3_FEATURES,
    S3_PRECMD_V3_SCHEMA_VERSION,
    get_s3_precmd_features,
    s3_precmd_vector,
    validate_s3_precmd_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_V2_DATASET_DIR = PROJECT_ROOT / "results" / "exp1_precmd_dataset_20261209"
DEFAULT_V3_DATASET_DIR = PROJECT_ROOT / "results" / "exp4_precmd_recovery_20261210"
DEFAULT_V2_CANDIDATE_PATH = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2" / "selected_candidate.json"
DEFAULT_V3_MODELS_DIR = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v3"
DEFAULT_RESULTS_DIR = PROJECT_ROOT / "results" / "exp4_precmd_recovery_20261210"

V3_PROTOCOL_FEATURES: Tuple[str, ...] = (
    "s1_kex_count",
    "s1_cipher_count",
    "s1_mac_count",
    "s1_comp_count",
    "s1_algo_sum",
    "s1_key_alg_count",
    "s1_has_aead",
    "s1_has_legacy_cipher",
    "s1_has_curve25519",
    "s1_has_etm_mac",
    "s1_has_zlib",
)
V3_BEHAVIORAL_FEATURES: Tuple[str, ...] = (
    "s2_failed_logins",
    "s2_empty_password",
    "s2_pw_len",
    "pre_pty",
    "s3_has_client_var",
)
V3_SAFE_DISCRETE_FEATURES: Tuple[str, ...] = (
    *V3_PROTOCOL_FEATURES,
    "s2_failed_logins",
    "s2_empty_password",
    "pre_pty",
    "s3_has_client_var",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_schema_parquet_split(
    parquet_path: Path,
    *,
    schema_version: str = S3_PRECMD_V3_SCHEMA_VERSION,
) -> Tuple[np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    """Load an approved pre-command Parquet split with explicit schema checks."""
    validate_s3_precmd_schema(schema_version)
    feature_names = get_s3_precmd_features(schema_version)
    p = Path(parquet_path)
    if not p.is_file():
        raise FileNotFoundError(f"Pre-command Parquet split missing: {p}")
    conn = duckdb.connect()
    try:
        rows_raw = conn.execute(f"SELECT * FROM read_parquet('{p.as_posix()}')").fetchall()
        cols = [d[0] for d in conn.description]
    finally:
        conn.close()

    rows = [dict(zip(cols, r)) for r in rows_raw]
    if not rows:
        raise ValueError(f"Empty Parquet split: {p}")

    for feat in feature_names:
        if feat not in cols:
            raise ValueError(f"Missing {schema_version} column {feat!r} in {p}")

    X = np.empty((len(rows), len(feature_names)), dtype=np.float64)
    y = np.empty(len(rows), dtype=np.int64)
    for idx, row in enumerate(rows):
        if row.get("schema_version") != schema_version:
            raise ValueError(f"{p.name}[{idx}] schema_version={row.get('schema_version')!r} != {schema_version!r}")
        lbl = row.get("v_full")
        if isinstance(lbl, bool) or lbl not in (0, 1):
            raise ValueError(f"{p.name}[{idx}] invalid binary label {lbl!r}")
        y[idx] = int(lbl)
        X[idx, :] = np.asarray(s3_precmd_vector(row, schema_version=schema_version), dtype=np.float64)
    return X, y, rows


def _slice_features(
    X: np.ndarray,
    full_features: Sequence[str],
    active_features: Sequence[str],
) -> np.ndarray:
    idx = [list(full_features).index(f) for f in active_features]
    return X[:, idx]


def _prepare_logistic_features(
    X: np.ndarray,
    active_features: Sequence[str],
    log1p_features: Sequence[str],
) -> np.ndarray:
    arr = np.asarray(X, dtype=np.float64).copy()
    log_set = set(log1p_features)
    for j, name in enumerate(active_features):
        if name in log_set:
            arr[:, j] = np.log1p(np.maximum(arr[:, j], 0.0))
    return arr


class SchemaLogisticModel:
    """Standardized L2 Logistic Regression over an explicit pre-command feature subset."""

    def __init__(
        self,
        *,
        active_features: Sequence[str] = S3_PRECMD_V3_FEATURES,
        schema_version: str = S3_PRECMD_V3_SCHEMA_VERSION,
        c_reg: float = 0.1,
        class_weight: Optional[str] = None,
        log1p_features: Sequence[str] = ("s2_failed_logins", "s2_pw_len"),
        max_iter: int = 25,
    ) -> None:
        validate_s3_precmd_schema(schema_version)
        self.schema_version = schema_version
        self.schema_features = list(get_s3_precmd_features(schema_version))
        self.active_features = list(active_features)
        self.c_reg = float(c_reg)
        self.class_weight = class_weight
        self.log1p_features = list(log1p_features)
        self.max_iter = int(max_iter)
        self.means: List[float] = []
        self.stds: List[float] = []
        self.weights: List[float] = []
        self.bias: float = 0.0
        self.platt_calibrator: Optional[Dict[str, float]] = None

    def fit(self, X_full: np.ndarray, y_train: np.ndarray) -> SchemaLogisticModel:
        X_sub = _slice_features(X_full, self.schema_features, self.active_features)
        Xp = _prepare_logistic_features(X_sub, self.active_features, self.log1p_features)
        mu = Xp.mean(axis=0)
        sd = np.where(Xp.std(axis=0) < 1e-8, 1.0, Xp.std(axis=0))
        Xs = (Xp - mu) / sd
        w_samp = _compute_sample_weights(y_train, self.class_weight)

        n, d = Xs.shape
        Xb = np.column_stack([np.ones(n, dtype=np.float64), Xs])
        reg_diag = np.diag([0.0] + [1.0 / max(self.c_reg, 1e-6)] * d)
        theta = np.zeros(d + 1, dtype=np.float64)
        for _ in range(self.max_iter):
            z = np.clip(Xb @ theta, -25.0, 25.0)
            p = 1.0 / (1.0 + np.exp(-z))
            grad = Xb.T @ (w_samp * (p - y_train)) + reg_diag @ theta
            wt = w_samp * np.maximum(p * (1.0 - p), 1e-6)
            hess = (Xb * wt[:, None]).T @ Xb + reg_diag + 1e-6 * np.eye(d + 1)
            step = np.linalg.solve(hess, grad)
            theta -= step
            if float(np.max(np.abs(step))) < 1e-6:
                break

        self.means = [round(float(v), 8) for v in mu]
        self.stds = [round(float(v), 8) for v in sd]
        self.bias = round(float(theta[0]), 8)
        self.weights = [round(float(v), 8) for v in theta[1:]]
        return self

    def predict_raw_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X_full, dtype=np.float64)
        X_sub = _slice_features(arr, self.schema_features, self.active_features)
        Xp = _prepare_logistic_features(X_sub, self.active_features, self.log1p_features)
        mu = np.asarray(self.means, dtype=np.float64)
        sd = np.asarray(self.stds, dtype=np.float64)
        Xs = (Xp - mu) / sd
        z = np.clip(self.bias + Xs @ np.asarray(self.weights, dtype=np.float64), -25.0, 25.0)
        return (1.0 / (1.0 + np.exp(-z))).tolist()

    def predict_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        raw = self.predict_raw_proba(X_full)
        if self.platt_calibrator is not None:
            return apply_logistic_recalibration(raw, **self.platt_calibrator)
        return raw

    def feature_summary(self) -> Dict[str, float]:
        abs_w = [abs(w) for w in self.weights]
        tot = sum(abs_w)
        if tot <= 0.0:
            return {f: 0.0 for f in self.active_features}
        return {f: round(w / tot, 6) for f, w in zip(self.active_features, abs_w)}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "LogisticRegression",
            "schema_version": self.schema_version,
            "features": list(self.schema_features),
            "active_features": list(self.active_features),
            "hyperparameters": {
                "C": self.c_reg,
                "class_weight": self.class_weight,
                "log1p_features": list(self.log1p_features),
                "max_iter": self.max_iter,
            },
            "preprocessing": {
                "scaler": "standard_zscore",
                "means": list(self.means),
                "stds": list(self.stds),
            },
            "bias": self.bias,
            "weights": list(self.weights),
            "platt_calibrator": dict(self.platt_calibrator) if self.platt_calibrator is not None else None,
            "feature_importances": [self.feature_summary()[f] for f in self.active_features],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SchemaLogisticModel:
        sv = str(payload.get("schema_version", ""))
        validate_s3_precmd_schema(sv)
        hp = payload.get("hyperparameters", {})
        obj = cls(
            active_features=list(payload.get("active_features") or payload.get("features") or get_s3_precmd_features(sv)),
            schema_version=sv,
            c_reg=float(hp.get("C", 0.1)),
            class_weight=hp.get("class_weight"),
            log1p_features=list(hp.get("log1p_features") or ()),
            max_iter=int(hp.get("max_iter", 25)),
        )
        prep = payload.get("preprocessing", {})
        obj.means = [float(v) for v in prep.get("means", [])]
        obj.stds = [float(v) for v in prep.get("stds", [])]
        obj.bias = float(payload["bias"])
        obj.weights = [float(v) for v in payload["weights"]]
        if payload.get("platt_calibrator"):
            obj.platt_calibrator = {k: float(v) for k, v in payload["platt_calibrator"].items()}
        return obj


class SchemaRandomForestModel:
    """Pure-NumPy Random Forest over an explicit pre-command feature subset."""

    def __init__(
        self,
        *,
        active_features: Sequence[str] = S3_PRECMD_V3_FEATURES,
        schema_version: str = S3_PRECMD_V3_SCHEMA_VERSION,
        n_estimators: int = 50,
        max_depth: int = 6,
        min_samples_leaf: int = 60,
        max_features: int = 4,
        class_weight: Optional[str] = "balanced",
        seed: int = DEFAULT_SEED,
    ) -> None:
        validate_s3_precmd_schema(schema_version)
        self.schema_version = schema_version
        self.schema_features = list(get_s3_precmd_features(schema_version))
        self.active_features = list(active_features)
        self.n_estimators = int(n_estimators)
        self.max_depth = int(max_depth)
        self.min_samples_leaf = int(min_samples_leaf)
        self.max_features = int(max_features)
        self.class_weight = class_weight
        self.seed = int(seed)
        self.trees: List[Dict[str, Any]] = []
        self.feature_importances_: List[float] = []
        self.platt_calibrator: Optional[Dict[str, float]] = None

    def fit(self, X_full: np.ndarray, y_train: np.ndarray) -> SchemaRandomForestModel:
        X_sub = _slice_features(X_full, self.schema_features, self.active_features)
        n = X_sub.shape[0]
        rng = np.random.Generator(np.random.PCG64(self.seed))
        base_w = _compute_sample_weights(y_train, self.class_weight)
        gains = np.zeros(X_sub.shape[1], dtype=np.float64)
        self.trees = []
        for _ in range(self.n_estimators):
            idx = rng.integers(0, n, size=n)
            tree = _fit_classification_tree_vectorized(
                X_sub[idx],
                y_train[idx],
                base_w[idx],
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                max_features=min(self.max_features, X_sub.shape[1]),
                rng=rng,
                impurity_gains=gains,
            )
            self.trees.append(tree)
        tot = float(np.sum(gains))
        self.feature_importances_ = (
            [round(float(g / tot), 6) for g in gains] if tot > 0.0 else [0.0] * len(self.active_features)
        )
        return self

    def predict_raw_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X_full, dtype=np.float64)
        X_sub = _slice_features(arr, self.schema_features, self.active_features)
        acc = np.zeros(X_sub.shape[0], dtype=np.float64)
        for tree in self.trees:
            acc += _predict_tree_batch(tree, X_sub, key="prob")
        return (acc / len(self.trees)).tolist()

    def predict_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        raw = self.predict_raw_proba(X_full)
        if self.platt_calibrator is not None:
            return apply_logistic_recalibration(raw, **self.platt_calibrator)
        return raw

    def feature_summary(self) -> Dict[str, float]:
        return dict(zip(self.active_features, self.feature_importances_))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "RandomForestClassifier",
            "schema_version": self.schema_version,
            "features": list(self.schema_features),
            "active_features": list(self.active_features),
            "hyperparameters": {
                "n_estimators": self.n_estimators,
                "max_depth": self.max_depth,
                "min_samples_leaf": self.min_samples_leaf,
                "max_features": self.max_features,
                "class_weight": self.class_weight,
                "seed": self.seed,
            },
            "preprocessing": {"scaler": "none"},
            "platt_calibrator": dict(self.platt_calibrator) if self.platt_calibrator is not None else None,
            "feature_importances": list(self.feature_importances_),
            "trees": self.trees,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SchemaRandomForestModel:
        sv = str(payload.get("schema_version", ""))
        validate_s3_precmd_schema(sv)
        hp = payload.get("hyperparameters", {})
        obj = cls(
            active_features=list(payload.get("active_features") or payload.get("features") or get_s3_precmd_features(sv)),
            schema_version=sv,
            n_estimators=int(hp.get("n_estimators", 50)),
            max_depth=int(hp.get("max_depth", 6)),
            min_samples_leaf=int(hp.get("min_samples_leaf", 60)),
            max_features=int(hp.get("max_features", 4)),
            class_weight=hp.get("class_weight"),
            seed=int(hp.get("seed", DEFAULT_SEED)),
        )
        obj.feature_importances_ = [float(v) for v in payload.get("feature_importances", [])]
        obj.trees = list(payload["trees"])
        if payload.get("platt_calibrator"):
            obj.platt_calibrator = {k: float(v) for k, v in payload["platt_calibrator"].items()}
        return obj


class SchemaGradientBoostingModel:
    """Regularized Newton GBDT over an explicit pre-command feature subset."""

    def __init__(
        self,
        *,
        active_features: Sequence[str] = S3_PRECMD_V3_FEATURES,
        schema_version: str = S3_PRECMD_V3_SCHEMA_VERSION,
        n_estimators: int = 60,
        learning_rate: float = 0.07,
        max_depth: int = 3,
        min_samples_leaf: int = 100,
        l2_regularization: float = 50.0,
        class_weight: Optional[str] = "balanced",
        seed: int = DEFAULT_SEED,
    ) -> None:
        validate_s3_precmd_schema(schema_version)
        self.schema_version = schema_version
        self.schema_features = list(get_s3_precmd_features(schema_version))
        self.active_features = list(active_features)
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
        self.platt_calibrator: Optional[Dict[str, float]] = None

    def fit(self, X_full: np.ndarray, y_train: np.ndarray) -> SchemaGradientBoostingModel:
        X_sub = _slice_features(X_full, self.schema_features, self.active_features)
        w = _compute_sample_weights(y_train, self.class_weight)
        p0 = float(np.clip(np.average(y_train, weights=w), 1e-6, 1.0 - 1e-6))
        self.init_logit = math.log(p0 / (1.0 - p0))
        F = np.full(X_sub.shape[0], self.init_logit, dtype=np.float64)
        gains = np.zeros(X_sub.shape[1], dtype=np.float64)
        self.trees = []
        for _ in range(self.n_estimators):
            z = np.clip(F, -20.0, 20.0)
            p = 1.0 / (1.0 + np.exp(-z))
            grad = w * (p - y_train)
            hess = w * np.maximum(p * (1.0 - p), 1e-6)
            tree = _fit_newton_gbdt_tree(
                X_sub,
                grad,
                hess,
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                l2_reg=self.l2_regularization,
                split_gains=gains,
            )
            self.trees.append(tree)
            F += self.learning_rate * _predict_tree_batch(tree, X_sub, key="val")
        tot = float(np.sum(gains))
        self.feature_importances_ = (
            [round(float(g / tot), 6) for g in gains] if tot > 0.0 else [0.0] * len(self.active_features)
        )
        return self

    def predict_raw_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X_full, dtype=np.float64)
        X_sub = _slice_features(arr, self.schema_features, self.active_features)
        F = np.full(X_sub.shape[0], self.init_logit, dtype=np.float64)
        for tree in self.trees:
            F += self.learning_rate * _predict_tree_batch(tree, X_sub, key="val")
        z = np.clip(F, -20.0, 20.0)
        return (1.0 / (1.0 + np.exp(-z))).tolist()

    def predict_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        raw = self.predict_raw_proba(X_full)
        if self.platt_calibrator is not None:
            return apply_logistic_recalibration(raw, **self.platt_calibrator)
        return raw

    def feature_summary(self) -> Dict[str, float]:
        return dict(zip(self.active_features, self.feature_importances_))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_family": "GradientBoostingClassifier",
            "schema_version": self.schema_version,
            "features": list(self.schema_features),
            "active_features": list(self.active_features),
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
            "init_logit": round(self.init_logit, 8),
            "platt_calibrator": dict(self.platt_calibrator) if self.platt_calibrator is not None else None,
            "feature_importances": list(self.feature_importances_),
            "trees": self.trees,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SchemaGradientBoostingModel:
        sv = str(payload.get("schema_version", ""))
        validate_s3_precmd_schema(sv)
        hp = payload.get("hyperparameters", {})
        obj = cls(
            active_features=list(payload.get("active_features") or payload.get("features") or get_s3_precmd_features(sv)),
            schema_version=sv,
            n_estimators=int(hp.get("n_estimators", 60)),
            learning_rate=float(hp.get("learning_rate", 0.07)),
            max_depth=int(hp.get("max_depth", 3)),
            min_samples_leaf=int(hp.get("min_samples_leaf", 100)),
            l2_regularization=float(hp.get("l2_regularization", 50.0)),
            class_weight=hp.get("class_weight"),
            seed=int(hp.get("seed", DEFAULT_SEED)),
        )
        obj.init_logit = float(payload["init_logit"])
        obj.feature_importances_ = [float(v) for v in payload.get("feature_importances", [])]
        obj.trees = list(payload["trees"])
        if payload.get("platt_calibrator"):
            obj.platt_calibrator = {k: float(v) for k, v in payload["platt_calibrator"].items()}
        return obj


class HybridBlendModel:
    """Convex probability ensemble of GBDT + Random Forest with optional Platt calibrator."""

    def __init__(
        self,
        *,
        gbdt: SchemaGradientBoostingModel,
        rf: SchemaRandomForestModel,
        alpha_gbdt: float = 0.60,
    ) -> None:
        if gbdt.schema_version != rf.schema_version:
            raise ValueError("Ensemble components must share schema_version.")
        self.schema_version = gbdt.schema_version
        self.schema_features = list(gbdt.schema_features)
        self.active_features = list(gbdt.active_features)
        self.gbdt = gbdt
        self.rf = rf
        self.alpha_gbdt = float(alpha_gbdt)
        self.platt_calibrator: Optional[Dict[str, float]] = None

    def fit(self, X_full: np.ndarray, y_train: np.ndarray) -> HybridBlendModel:
        self.gbdt.fit(X_full, y_train)
        self.rf.fit(X_full, y_train)
        return self

    def predict_raw_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        pg = np.asarray(self.gbdt.predict_raw_proba(X_full), dtype=np.float64)
        pr = np.asarray(self.rf.predict_raw_proba(X_full), dtype=np.float64)
        return (self.alpha_gbdt * pg + (1.0 - self.alpha_gbdt) * pr).tolist()

    def predict_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        raw = self.predict_raw_proba(X_full)
        if self.platt_calibrator is not None:
            return apply_logistic_recalibration(raw, **self.platt_calibrator)
        return raw

    def feature_summary(self) -> Dict[str, float]:
        gi = self.gbdt.feature_summary()
        ri = self.rf.feature_summary()
        return {
            f: round(self.alpha_gbdt * gi.get(f, 0.0) + (1.0 - self.alpha_gbdt) * ri.get(f, 0.0), 6)
            for f in self.active_features
        }

    def to_dict(self) -> Dict[str, Any]:
        imp = self.feature_summary()
        return {
            "model_family": "HybridEnsembleClassifier",
            "schema_version": self.schema_version,
            "features": list(self.schema_features),
            "active_features": list(self.active_features),
            "hyperparameters": {
                "alpha_gbdt": self.alpha_gbdt,
                "gbdt": self.gbdt.to_dict()["hyperparameters"],
                "rf": self.rf.to_dict()["hyperparameters"],
            },
            "preprocessing": {"scaler": "none"},
            "platt_calibrator": dict(self.platt_calibrator) if self.platt_calibrator is not None else None,
            "feature_importances": [imp[f] for f in self.active_features],
            "components": {
                "gbdt": self.gbdt.to_dict(),
                "rf": self.rf.to_dict(),
            },
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> HybridBlendModel:
        comps = payload["components"]
        obj = cls(
            gbdt=SchemaGradientBoostingModel.from_dict(comps["gbdt"]),
            rf=SchemaRandomForestModel.from_dict(comps["rf"]),
            alpha_gbdt=float(payload.get("hyperparameters", {}).get("alpha_gbdt", 0.60)),
        )
        if payload.get("platt_calibrator"):
            obj.platt_calibrator = {k: float(v) for k, v in payload["platt_calibrator"].items()}
        return obj


def save_recovery_model(
    model: Any,
    output_path: Path,
    *,
    metadata: Optional[Mapping[str, Any]] = None,
) -> str:
    """Serialize a recovery model artifact cleanly and return its SHA-256 hex digest."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = model.to_dict()
    if metadata is not None:
        payload["metadata"] = dict(metadata)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return _sha256_file(out)


def load_recovery_model(model_path: Path) -> Any:
    """Deserialize any Sprint 17 recovery candidate artifact cleanly."""
    payload = json.loads(Path(model_path).read_text(encoding="utf-8"))
    fam = payload.get("model_family")
    if fam == "LogisticRegression":
        return SchemaLogisticModel.from_dict(payload)
    if fam == "RandomForestClassifier":
        return SchemaRandomForestModel.from_dict(payload)
    if fam == "GradientBoostingClassifier":
        return SchemaGradientBoostingModel.from_dict(payload)
    if fam == "HybridEnsembleClassifier":
        return HybridBlendModel.from_dict(payload)
    raise ValueError(f"Unsupported recovery model_family: {fam!r}")


def score_recovery_model_rows(model: Any, rows_or_dicts: Sequence[Mapping[str, Any]]) -> List[float]:
    """Score schema-validated dicts/rows in exact `schema_features` column order."""
    sv = model.schema_version
    X = np.asarray([s3_precmd_vector(r, schema_version=sv) for r in rows_or_dicts], dtype=np.float64)
    return model.predict_proba(X)


def _visitor_folds(visitor_ids: Sequence[str], n_folds: int = 5) -> np.ndarray:
    return np.asarray(
        [int(hashlib.sha256(str(vid).encode("utf-8")).hexdigest()[:8], 16) % n_folds for vid in visitor_ids],
        dtype=np.int64,
    )


def _verify_v2_v3_alignment(
    rows_v2: Sequence[Mapping[str, Any]],
    rows_v3: Sequence[Mapping[str, Any]],
    split_name: str,
) -> None:
    if len(rows_v2) != len(rows_v3):
        raise ValueError(f"{split_name} length mismatch: v2={len(rows_v2)} vs v3={len(rows_v3)}")
    for idx, (r2, r3) in enumerate(zip(rows_v2, rows_v3)):
        if r2["session_key"] != r3["session_key"] or r2["v_full"] != r3["v_full"] or r2["visitor_id"] != r3["visitor_id"]:
            raise ValueError(f"{split_name} row {idx} alignment mismatch between v2 and v3 Parquets.")


def _evaluate_score_vector(
    scores: Sequence[float],
    y: np.ndarray,
    visitor_ids: Sequence[str],
    X_v2: np.ndarray,
    *,
    budgets: Sequence[float],
    n_boot: int,
    seed: int,
) -> Dict[str, Any]:
    y_list = y.tolist()
    ev = evaluate_scorer_over_budgets(scores, y_list, budgets=budgets)
    cal = compute_calibration_metrics(scores, y_list)
    ties = audit_ranking_and_ties(scores, y_list, budgets=(0.10,), top_n_bins=15)
    sub = evaluate_client_family_subgroups(X_v2, y, scores, visitor_ids, budget=0.10, n_boot=min(n_boot, 500), seed=seed)
    boot = cluster_bootstrap_metrics(scores, y_list, visitor_ids, budget=0.10, n_boot=n_boot, seed=seed)
    return {
        "pr_auc": ev["pr_auc"],
        "budgets": ev["budgets"],
        "calibration": cal,
        "unique_scores": int(ties["unique_scores"]),
        "max_tie_group": int(ties["largest_tie_groups"][0]["count"]) if ties["largest_tie_groups"] else 0,
        "tie_audit_10pct": ties["budgets"]["10%"],
        "bootstrap_10pct": boot,
        "subgroups_10pct": sub["subgroups"],
    }


def _build_candidate_specs() -> List[Tuple[str, Any]]:
    return [
        (
            "V3_BehOnly_GBDT",
            lambda: SchemaGradientBoostingModel(
                active_features=V3_BEHAVIORAL_FEATURES,
                n_estimators=60,
                learning_rate=0.07,
                max_depth=3,
                min_samples_leaf=80,
                l2_regularization=40.0,
                class_weight="balanced",
            ),
        ),
        (
            "V3_ProtoOnly_GBDT",
            lambda: SchemaGradientBoostingModel(
                active_features=V3_PROTOCOL_FEATURES,
                n_estimators=60,
                learning_rate=0.07,
                max_depth=3,
                min_samples_leaf=100,
                l2_regularization=50.0,
                class_weight="balanced",
            ),
        ),
        (
            "V3_Safe_GBDT_bal",
            lambda: SchemaGradientBoostingModel(
                active_features=V3_SAFE_DISCRETE_FEATURES,
                n_estimators=60,
                learning_rate=0.07,
                max_depth=3,
                min_samples_leaf=100,
                l2_regularization=50.0,
                class_weight="balanced",
            ),
        ),
        (
            "V3_Full_LR_C0.1",
            lambda: SchemaLogisticModel(
                active_features=S3_PRECMD_V3_FEATURES,
                c_reg=0.1,
                class_weight="balanced",
                log1p_features=("s2_failed_logins", "s2_pw_len"),
            ),
        ),
        (
            "V3_Full_RF_bal",
            lambda: SchemaRandomForestModel(
                active_features=S3_PRECMD_V3_FEATURES,
                n_estimators=50,
                max_depth=6,
                min_samples_leaf=60,
                max_features=4,
                class_weight="balanced",
            ),
        ),
        (
            "V3_Full_GBDT_bal",
            lambda: SchemaGradientBoostingModel(
                active_features=S3_PRECMD_V3_FEATURES,
                n_estimators=60,
                learning_rate=0.07,
                max_depth=3,
                min_samples_leaf=100,
                l2_regularization=50.0,
                class_weight="balanced",
            ),
        ),
        (
            "V3_Full_Blend_0.6G_0.4R",
            lambda: HybridBlendModel(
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
            ),
        ),
    ]


def run_recovery_pipeline(
    *,
    v3_dataset_dir: Path = DEFAULT_V3_DATASET_DIR,
    v2_dataset_dir: Path = DEFAULT_V2_DATASET_DIR,
    v2_candidate_path: Path = DEFAULT_V2_CANDIDATE_PATH,
    v3_models_dir: Path = DEFAULT_V3_MODELS_DIR,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    original_model_path: Path = DEFAULT_ORIGINAL_MODEL_PATH,
    budgets: Sequence[float] = DEFAULT_BUDGETS,
    n_boot: int = 1000,
    seed: int = DEFAULT_SEED,
    verify_repo_frozen: bool = True,
) -> Dict[str, Any]:
    """Train, cross-validate, calibrate strictly on train/val, select, and run one held-out test eval."""
    frozen_check = verify_frozen_artifacts(PROJECT_ROOT) if verify_repo_frozen else None

    # Load aligned v3 + v2 splits
    X_tr3, y_tr, rows_tr3 = load_schema_parquet_split(Path(v3_dataset_dir) / f"train_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    X_va3, y_va, rows_va3 = load_schema_parquet_split(Path(v3_dataset_dir) / f"validation_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    X_te3, y_te, rows_te3 = load_schema_parquet_split(Path(v3_dataset_dir) / f"test_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)

    X_tr2, y_tr2, rows_tr2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"train_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_va2, y_va2, rows_va2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"validation_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_te2, y_te2, rows_te2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)

    _verify_v2_v3_alignment(rows_tr2, rows_tr3, "train")
    _verify_v2_v3_alignment(rows_va2, rows_va3, "validation")
    _verify_v2_v3_alignment(rows_te2, rows_te3, "test")

    vis_tr = [str(r["visitor_id"]) for r in rows_tr3]
    vis_va = [str(r["visitor_id"]) for r in rows_va3]
    vis_te = [str(r["visitor_id"]) for r in rows_te3]
    fold_tr = _visitor_folds(vis_tr, n_folds=5)
    val_half = _visitor_folds(vis_va, n_folds=2)

    v2_model, _ = load_candidate_model(v2_candidate_path)
    v2_val_scores = v2_model.predict_proba(X_va2)

    # Stage A: Train + 5-fold visitor CV + Validation + Validation-only Platt Calibration
    specs = _build_candidate_specs()
    trained_models: Dict[str, Any] = {}
    val_summary: Dict[str, Dict[str, Any]] = {}

    for cname, factory in specs:
        oof = np.zeros(len(rows_tr3), dtype=np.float64)
        for fk in range(5):
            m = factory()
            m.fit(X_tr3[fold_tr != fk], y_tr[fold_tr != fk])
            oof[fold_tr == fk] = np.asarray(m.predict_raw_proba(X_tr3[fold_tr == fk]), dtype=np.float64)
        cv5_ap = pr_auc_score(oof.tolist(), y_tr.tolist())

        full_m = factory().fit(X_tr3, y_tr)
        raw_va = full_m.predict_raw_proba(X_va3)

        # Honest split-half calibration check strictly within validation
        m0, m1 = val_half == 0, val_half == 1
        platt_h0 = fit_logistic_recalibration(np.asarray(raw_va)[m0].tolist(), y_va[m0].tolist())
        cal_h1 = compute_calibration_metrics(
            apply_logistic_recalibration(np.asarray(raw_va)[m1].tolist(), **platt_h0),
            y_va[m1].tolist(),
        )
        # Fit final validation-only Platt calibrator (never touches test)
        full_m.platt_calibrator = fit_logistic_recalibration(raw_va, y_va.tolist())
        trained_models[cname] = full_m

        sub_va = evaluate_client_family_subgroups(X_va2, y_va, raw_va, vis_va, budget=0.10, n_boot=200, seed=seed)
        para_sub = sub_va["subgroups"].get("Paramiko", {})
        if para_sub.get("present") and para_sub.get("n_sessions", 0) > 0:
            para_share = float(para_sub["global_top10_impact"]["expected_selected"]) / float(para_sub["n_sessions"])
        else:
            para_share = 0.0
        ev_va = evaluate_scorer_over_budgets(raw_va, y_va.tolist(), budgets=budgets)
        raw_cal = compute_calibration_metrics(raw_va, y_va.tolist())

        val_summary[cname] = {
            "model_family": full_m.to_dict()["model_family"],
            "active_features": list(full_m.active_features),
            "cv5_visitor_pr_auc": round(cv5_ap, 6),
            "validation_pr_auc": ev_va["pr_auc"],
            "validation_precision_10pct": ev_va["budgets"]["10%"]["precision"],
            "validation_recall_10pct": ev_va["budgets"]["10%"]["recall"],
            "raw_validation_brier": raw_cal["brier_score"],
            "raw_validation_ece": raw_cal["ece"],
            "val_half_platt_brier": cal_h1["brier_score"],
            "val_half_platt_ece": cal_h1["ece"],
            "platt_calibrator": dict(full_m.platt_calibrator),
            "unique_validation_scores": len({round(float(v), 6) for v in raw_va}),
            "paramiko_val_top10_rate": round(para_share, 6),
            "go_val_pr_auc": sub_va["subgroups"].get("Go", {}).get("within_family_ranking", {}).get("pr_auc"),
            "libssh_val_pr_auc": sub_va["subgroups"].get("libssh", {}).get("within_family_ranking", {}).get("pr_auc"),
            "feature_importance": full_m.feature_summary(),
        }

    # Pre-registered selection rule strictly using train-CV + validation metrics:
    # Enforce score resolution >= 100 and Paramiko top10 false-positive control <= 0.15 among full v3 candidates
    v3_full_names = [
        cname for cname in val_summary
        if cname.startswith("V3_Full_")
    ]
    generalizable = [
        cname for cname in v3_full_names
        if val_summary[cname]["unique_validation_scores"] >= 100
        and val_summary[cname]["paramiko_val_top10_rate"] <= 0.15
    ]
    pool = generalizable if generalizable else v3_full_names
    selected_name = max(
        pool,
        key=lambda c: (
            val_summary[c]["validation_pr_auc"],
            -val_summary[c]["val_half_platt_brier"],
            val_summary[c]["cv5_visitor_pr_auc"],
        ),
    )

    # Save versioned artifacts under models/candidates/s3_precmd_v3/
    models_out = Path(v3_models_dir)
    models_out.mkdir(parents=True, exist_ok=True)
    family_file_map = {
        "V3_Full_LR_C0.1": "logistic_regression_candidate.json",
        "V3_Full_RF_bal": "random_forest_candidate.json",
        "V3_Full_GBDT_bal": "gradient_boosting_candidate.json",
        "V3_Full_Blend_0.6G_0.4R": "hybrid_blend_candidate.json",
    }
    saved_artifacts: Dict[str, Dict[str, Any]] = {}
    for cname, fname in family_file_map.items():
        fpath = models_out / fname
        sha = save_recovery_model(
            trained_models[cname],
            fpath,
            metadata={
                "candidate_name": cname,
                "selected_overall": cname == selected_name,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                **val_summary[cname],
            },
        )
        saved_artifacts[cname] = {"path": str(fpath), "sha256": sha}

    sel_path = models_out / "selected_candidate.json"
    sel_sha = save_recovery_model(
        trained_models[selected_name],
        sel_path,
        metadata={
            "candidate_name": selected_name,
            "selection_rule": "validation_pr_auc + val_half_platt_brier among unique>=100 and paramiko_top10<=0.15",
            "selected_at_utc": datetime.now(timezone.utc).isoformat(),
            **val_summary[selected_name],
        },
    )

    # Stage B: ONE-SHOT Held-out Test Evaluation (2025-08-09)
    train_prev = float(np.mean(y_tr))
    algo_idx = S3_PRECMD_V3_FEATURES.index("s1_algo_sum")
    kex_idx = S3_PRECMD_V3_FEATURES.index("s1_kex_count")
    fail_idx = S3_PRECMD_V3_FEATURES.index("s2_failed_logins")
    pty_idx = S3_PRECMD_V3_FEATURES.index("pre_pty")

    baselines_test_raw: Dict[str, List[float]] = {
        "Baseline_R0_random": score_r0_random(len(y_te), seed=seed),
        "Baseline_constant_prevalence": [train_prev] * len(y_te),
        "Rule_S1_kex_count": X_te3[:, kex_idx].tolist(),
        "Rule_S1_algo_sum": X_te3[:, algo_idx].tolist(),
        "Rule_S2_failed_logins": X_te3[:, fail_idx].tolist(),
        "Rule_S3_pre_pty": X_te3[:, pty_idx].tolist(),
    }
    test_baselines: Dict[str, Any] = {}
    for bname, sc in baselines_test_raw.items():
        test_baselines[bname] = _evaluate_score_vector(
            sc, y_te, vis_te, X_te2, budgets=budgets, n_boot=n_boot, seed=seed
        )

    v2_test_scores = v2_model.predict_proba(X_te2)
    test_models: Dict[str, Any] = {
        "Frozen_Sprint13_V2_GBDT": _evaluate_score_vector(
            v2_test_scores, y_te, vis_te, X_te2, budgets=budgets, n_boot=n_boot, seed=seed
        )
    }

    for cname in val_summary:
        m = trained_models[cname]
        raw_te = m.predict_raw_proba(X_te3)
        cal_te = m.predict_proba(X_te3)
        entry_raw = _evaluate_score_vector(
            raw_te, y_te, vis_te, X_te2, budgets=budgets, n_boot=n_boot, seed=seed
        )
        entry_cal = compute_calibration_metrics(cal_te, y_te.tolist())
        delta_vs_v2 = paired_cluster_bootstrap_delta(
            raw_te, v2_test_scores, y_te.tolist(), vis_te, budget=0.10, n_boot=n_boot, seed=seed
        )
        test_models[cname] = {
            **entry_raw,
            "validation_platt_calibrated": entry_cal,
            "paired_delta_vs_frozen_v2": delta_vs_v2,
        }

    # Verify original model and Sprint 13 frozen artifacts remained untouched
    frozen_check_after = verify_frozen_artifacts(PROJECT_ROOT) if verify_repo_frozen else None

    exp2_eval_path = PROJECT_ROOT / "results" / "exp2_precmd_candidates_20261209" / "candidate_evaluation.json"
    orig_ref = (
        json.loads(exp2_eval_path.read_text(encoding="utf-8")).get("original_model_reference", {})
        if exp2_eval_path.is_file()
        else {}
    )

    results_out = Path(results_dir)
    results_out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "schema_version": S3_PRECMD_V3_SCHEMA_VERSION,
        "features": list(S3_PRECMD_V3_FEATURES),
        "frozen_integrity": {
            "before": frozen_check,
            "after": frozen_check_after,
            "original_model_s3_sha256": _sha256_file(original_model_path) if Path(original_model_path).is_file() else None,
            "frozen_v2_candidate_sha256": _sha256_file(v2_candidate_path) if Path(v2_candidate_path).is_file() else None,
        },
        "dataset_summary": {
            "train": {"rows": int(len(y_tr)), "positives": int(y_tr.sum()), "base_rate": round(float(y_tr.mean()), 6)},
            "validation": {"rows": int(len(y_va)), "positives": int(y_va.sum()), "base_rate": round(float(y_va.mean()), 6)},
            "test": {"rows": int(len(y_te)), "positives": int(y_te.sum()), "base_rate": round(float(y_te.mean()), 6)},
        },
        "selection": {
            "selected_candidate": selected_name,
            "selected_artifact": {"path": str(sel_path), "sha256": sel_sha},
            "family_artifacts": saved_artifacts,
        },
        "validation_candidates": val_summary,
        "historical_original_model_reference": orig_ref,
        "heldout_test_baselines": test_baselines,
        "heldout_test_models": test_models,
    }
    eval_path = results_out / "recovery_evaluation.json"
    eval_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sprint 17 s3_precmd_v3 ML recovery pipeline")
    parser.add_argument("--v3-dataset-dir", type=Path, default=DEFAULT_V3_DATASET_DIR)
    parser.add_argument("--v2-dataset-dir", type=Path, default=DEFAULT_V2_DATASET_DIR)
    parser.add_argument("--v2-candidate-path", type=Path, default=DEFAULT_V2_CANDIDATE_PATH)
    parser.add_argument("--v3-models-dir", type=Path, default=DEFAULT_V3_MODELS_DIR)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--n-boot", type=int, default=1000)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_recovery_pipeline(
        v3_dataset_dir=args.v3_dataset_dir,
        v2_dataset_dir=args.v2_dataset_dir,
        v2_candidate_path=args.v2_candidate_path,
        v3_models_dir=args.v3_models_dir,
        results_dir=args.results_dir,
        n_boot=args.n_boot,
    )
    sel = report["selection"]["selected_candidate"]
    tm = report["heldout_test_models"][sel]
    v2m = report["heldout_test_models"]["Frozen_Sprint13_V2_GBDT"]
    print(f"Selected: {sel} | ValAP={report['validation_candidates'][sel]['validation_pr_auc']:.6f}")
    print(f"Held-out Test {sel}: PR-AUC={tm['pr_auc']:.6f} R10={tm['budgets']['10%']['recall']:.6f} P10={tm['budgets']['10%']['precision']:.6f} rawBrier={tm['calibration']['brier_score']:.6f} valPlattBrier={tm['validation_platt_calibrated']['brier_score']:.6f}")
    print(f"Held-out Test Frozen V2: PR-AUC={v2m['pr_auc']:.6f} R10={v2m['budgets']['10%']['recall']:.6f} P10={v2m['budgets']['10%']['precision']:.6f} Brier={v2m['calibration']['brier_score']:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
