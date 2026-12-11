"""Sprint 19 — ML Generalization Pipeline (`s3_precmd_v4`).

Implements the 34-feature `s3_precmd_v4` pre-command schema covering five
experimental feature sets (Protocol, Behavior, ClientRobust, CampaignRobust,
and Hybrid), builds/validates strict pre-cutoff datasets, trains and selects
candidates exclusively on train 5-fold visitor CV + validation + train->val LOFO,
fits Platt calibration strictly on validation, and runs a clearly labeled
retrospective diagnostic comparison against Frozen V2, Frozen V3, and rules.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from analysis.exp0_evaluation_metrics import (
    compute_calibration_metrics,
    evaluate_scorer_over_budgets,
)
from analysis.exp0_rules import pr_auc_score, score_r0_random
from analysis.s3_precmd_candidates import (
    DEFAULT_BUDGETS,
    DEFAULT_ORIGINAL_MODEL_PATH,
    DEFAULT_SEED,
    load_candidate_model,
)
from analysis.s3_precmd_dataset import (
    DEFAULT_DATASET_SALT,
    DEFAULT_EVENT_PREFIX_DIR,
    _iter_json_lines,
    _project_event,
    _write_rows_parquet,
    validate_precmd_dataset_rows,
)
from analysis.s3_precmd_recovery import (
    SchemaGradientBoostingModel,
    SchemaLogisticModel,
    SchemaRandomForestModel,
    _sha256_file,
    _verify_v2_v3_alignment,
    _visitor_folds,
    load_recovery_model,
    load_schema_parquet_split,
)
from analysis.s3_precmd_validation import (
    apply_logistic_recalibration,
    audit_ranking_and_ties,
    classify_client_families,
    cluster_bootstrap_metrics,
    evaluate_client_family_subgroups,
    fit_logistic_recalibration,
    paired_cluster_bootstrap_delta,
    verify_frozen_artifacts,
)
from gatekeeper.feature_extractor import extract_precmd_s3_session
from gatekeeper.features import (
    S3_PRECMD_SCHEMA_SPECS,
    S3_PRECMD_SCHEMA_VERSION,
    S3_PRECMD_V3_SCHEMA_VERSION,
    S3_PRECMD_V4_FEATURES,
    S3_PRECMD_V4_SCHEMA_VERSION,
    s3_precmd_vector,
    validate_s3_precmd_schema,
)
from gatekeeper.visitor_memory import derive_visitor_id

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_V2_DIR = PROJECT_ROOT / "results" / "exp1_precmd_dataset_20261209"
DEFAULT_V3_DIR = PROJECT_ROOT / "results" / "exp4_precmd_recovery_20261210"
DEFAULT_V2_CANDIDATE = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2" / "selected_candidate.json"
DEFAULT_V3_CANDIDATE = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v3" / "selected_candidate.json"
DEFAULT_V4_MODELS_DIR = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v4"
DEFAULT_V4_RESULTS_DIR = PROJECT_ROOT / "results" / "exp5_precmd_generalization_20261210"

# Five Sprint 19 experimental feature groups inside S3_PRECMD_V4_FEATURES
V4_PROTOCOL_FEATURES: Tuple[str, ...] = S3_PRECMD_V4_FEATURES[:21]
V4_BEHAVIOR_FEATURES: Tuple[str, ...] = S3_PRECMD_V4_FEATURES[21:]
V4_CLIENT_ROBUST_FEATURES: Tuple[str, ...] = (
    # Normalized capabilities, preferences, and percentage ratios (zero raw KEX counts or banners)
    "s1_has_aead",
    "s1_has_legacy_cipher",
    "s1_has_curve25519",
    "s1_has_etm_mac",
    "s1_has_zlib",
    "s1_has_ext_info",
    "s1_has_kex_strict",
    "s1_has_rsa_sha2",
    "s1_prefers_curve25519",
    "s1_prefers_ctr",
    "s1_prefers_gcm",
    "s1_prefers_chacha",
    "s1_aead_ratio_pct",
    "s1_etm_ratio_pct",
    "s1_modern_key_ratio_pct",
    *V4_BEHAVIOR_FEATURES,
)
V4_CAMPAIGN_ROBUST_FEATURES: Tuple[str, ...] = tuple(
    f for f in S3_PRECMD_V4_FEATURES if f not in ("s2_pw_len_bin", "s2_pw_ge_12")
)
V4_HYBRID_FEATURES: Tuple[str, ...] = S3_PRECMD_V4_FEATURES


class MultiComponentV4Ensemble:
    """Weighted convex ensemble of arbitrary `s3_precmd_v4` component models with validation Platt."""

    def __init__(
        self,
        *,
        components: Sequence[Tuple[str, float, Any]],
        active_features: Sequence[str] = S3_PRECMD_V4_FEATURES,
        schema_version: str = S3_PRECMD_V4_SCHEMA_VERSION,
    ) -> None:
        validate_s3_precmd_schema(schema_version)
        total_w = sum(w for _, w, _ in components)
        if total_w <= 0.0:
            raise ValueError("Ensemble component weights must sum > 0")
        self.schema_version = schema_version
        self.schema_features = list(S3_PRECMD_V4_FEATURES)
        self.active_features = list(active_features)
        self.components: List[Tuple[str, float, Any]] = [
            (str(cname), float(w) / total_w, model) for cname, w, model in components
        ]
        self.platt_calibrator: Optional[Dict[str, float]] = None

    def fit(self, X_full: np.ndarray, y_train: np.ndarray) -> MultiComponentV4Ensemble:
        for _, _, m in self.components:
            m.fit(X_full, y_train)
        return self

    def predict_raw_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        arr = np.asarray(X_full, dtype=np.float64)
        acc = np.zeros(arr.shape[0], dtype=np.float64)
        for _, w, m in self.components:
            acc += w * np.asarray(m.predict_raw_proba(arr), dtype=np.float64)
        return acc.tolist()

    def predict_proba(self, X_full: np.ndarray | Sequence[Sequence[float]]) -> List[float]:
        raw = self.predict_raw_proba(X_full)
        if self.platt_calibrator is not None:
            return apply_logistic_recalibration(raw, **self.platt_calibrator)
        return raw

    def feature_summary(self) -> Dict[str, float]:
        agg: Dict[str, float] = {f: 0.0 for f in self.active_features}
        for _, w, m in self.components:
            sub = m.feature_summary()
            for f in self.active_features:
                agg[f] += w * float(sub.get(f, 0.0))
        return {f: round(v, 6) for f, v in agg.items()}

    def to_dict(self) -> Dict[str, Any]:
        imp = self.feature_summary()
        return {
            "model_family": "MultiComponentV4Ensemble",
            "schema_version": self.schema_version,
            "features": list(self.schema_features),
            "active_features": list(self.active_features),
            "hyperparameters": {
                "weights": {cname: round(w, 6) for cname, w, _ in self.components},
            },
            "preprocessing": {"scaler": "component_specific"},
            "platt_calibrator": dict(self.platt_calibrator) if self.platt_calibrator is not None else None,
            "feature_importances": [imp[f] for f in self.active_features],
            "components": [
                {"name": cname, "weight": round(w, 6), "model": m.to_dict()}
                for cname, w, m in self.components
            ],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> MultiComponentV4Ensemble:
        sv = str(payload.get("schema_version", ""))
        validate_s3_precmd_schema(sv)
        comps: List[Tuple[str, float, Any]] = []
        for entry in payload["components"]:
            m = deserialize_v4_model(entry["model"])
            comps.append((str(entry["name"]), float(entry["weight"]), m))
        obj = cls(
            components=comps,
            active_features=list(payload.get("active_features") or payload.get("features") or S3_PRECMD_V4_FEATURES),
            schema_version=sv,
        )
        if payload.get("platt_calibrator"):
            obj.platt_calibrator = {k: float(v) for k, v in payload["platt_calibrator"].items()}
        return obj


def deserialize_v4_model(payload: Mapping[str, Any]) -> Any:
    fam = payload.get("model_family")
    if fam == "LogisticRegression":
        return SchemaLogisticModel.from_dict(payload)
    if fam == "RandomForestClassifier":
        return SchemaRandomForestModel.from_dict(payload)
    if fam == "GradientBoostingClassifier":
        return SchemaGradientBoostingModel.from_dict(payload)
    if fam == "MultiComponentV4Ensemble":
        return MultiComponentV4Ensemble.from_dict(payload)
    raise ValueError(f"Unsupported v4 model_family: {fam!r}")


def save_v4_model(model: Any, output_path: Path, *, metadata: Optional[Mapping[str, Any]] = None) -> str:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = model.to_dict()
    if metadata is not None:
        payload["metadata"] = dict(metadata)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return _sha256_file(out)


def load_v4_model(model_path: Path) -> Any:
    payload = json.loads(Path(model_path).read_text(encoding="utf-8"))
    return deserialize_v4_model(payload)


def score_v4_model_rows(model: Any, rows_or_dicts: Sequence[Mapping[str, Any]]) -> List[float]:
    X = np.asarray([s3_precmd_vector(r, schema_version=model.schema_version) for r in rows_or_dicts], dtype=np.float64)
    return model.predict_proba(X)


def build_v4_datasets_from_v2_sessions(
    *,
    v2_dir: Path = DEFAULT_V2_DIR,
    event_dir: Path = DEFAULT_EVENT_PREFIX_DIR,
    output_dir: Path = DEFAULT_V4_RESULTS_DIR,
    salt: bytes = DEFAULT_DATASET_SALT,
) -> Dict[str, Any]:
    """Build exact IP-disjoint `s3_precmd_v4` Parquets aligned 1-to-1 with `s3_precmd_v2` splits."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    split_days = [("train", "2025-07-07"), ("validation", "2025-08-03"), ("test", "2025-08-09")]
    split_rows: Dict[str, List[Dict[str, Any]]] = {}
    parquet_artifacts: Dict[str, Dict[str, Any]] = {}

    for split_name, day in split_days:
        t_sp = time.perf_counter()
        pq_path = out_dir / f"{split_name}_{S3_PRECMD_V4_SCHEMA_VERSION}.parquet"
        _, _, v2_rows = load_schema_parquet_split(Path(v2_dir) / f"{split_name}_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
        target_keys = {str(r["session_key"]) for r in v2_rows}
        ev_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for ev in _iter_json_lines(Path(event_dir) / f"{day}.json.gz"):
            raw_sid = ev.get("session")
            if raw_sid is None or not str(raw_sid).strip():
                continue
            sensor = str(ev.get("sensor") or "").strip()
            skey = derive_visitor_id(f"precmd_session:{sensor}:{str(raw_sid).strip()}", salt)
            if skey in target_keys:
                ev_map[skey].append(_project_event(ev))

        rows_v4: List[Dict[str, Any]] = []
        for base in v2_rows:
            skey = str(base["session_key"])
            res = extract_precmd_s3_session(
                ev_map[skey],
                schema_version=S3_PRECMD_V4_SCHEMA_VERSION,
                require_complete=True,
                require_strict_order=True,
            )
            if not res["eligible"]:
                raise ValueError(f"{split_name} session {skey} unexpectedly ineligible: {res['exclusion_reason']}")
            feats = res["features"]
            outcome = res["outcome"]
            if int(outcome["value_label"]) != int(base["v_full"]):
                raise ValueError(f"{split_name} label mismatch on {skey}")
            rows_v4.append({
                "session_key": skey,
                "visitor_id": str(base["visitor_id"]),
                "identity_status": str(base["identity_status"]),
                "day": day,
                "schema_version": S3_PRECMD_V4_SCHEMA_VERSION,
                **{name: int(feats[name]) for name in S3_PRECMD_V4_FEATURES},
                "v_full": int(outcome["value_label"]),
                "distinct_cmd_count": int(outcome["distinct_cmd_count"]),
                "has_transfer": int(outcome["has_transfer"]),
                "has_tcpip": int(outcome["has_tcpip"]),
                "cutoff_event": str(res["boundary"].get("cutoff_event") or "NO_POST_S3_CUTOFF"),
            })
        pq_sha = _write_rows_parquet(rows_v4, pq_path, schema_version=S3_PRECMD_V4_SCHEMA_VERSION)
        split_rows[split_name] = rows_v4
        parquet_artifacts[split_name] = {
            "path": str(pq_path),
            "filename": pq_path.name,
            "rows": len(rows_v4),
            "sha256": pq_sha,
            "size_bytes": pq_path.stat().st_size,
        }
        print(f"Built {split_name}_s3_precmd_v4: {len(rows_v4)} rows in {time.perf_counter() - t_sp:.1f}s", flush=True)

    validation = validate_precmd_dataset_rows(split_rows, schema_version=S3_PRECMD_V4_SCHEMA_VERSION)
    if not validation["passed"]:
        raise ValueError(f"s3_precmd_v4 dataset validation failed: {validation}")
    manifest = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "schema_version": S3_PRECMD_V4_SCHEMA_VERSION,
        "features": list(S3_PRECMD_V4_FEATURES),
        "feature_specs": S3_PRECMD_SCHEMA_SPECS[S3_PRECMD_V4_SCHEMA_VERSION],
        "parquet_artifacts": parquet_artifacts,
        "validation": validation,
    }
    (out_dir / f"manifest_{S3_PRECMD_V4_SCHEMA_VERSION}.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _make_gbdt(active_features: Sequence[str], *, n_est: int = 60, lr: float = 0.07, msl: int = 100, l2: float = 50.0) -> SchemaGradientBoostingModel:
    return SchemaGradientBoostingModel(
        active_features=active_features,
        schema_version=S3_PRECMD_V4_SCHEMA_VERSION,
        n_estimators=n_est,
        learning_rate=lr,
        max_depth=3,
        min_samples_leaf=msl,
        l2_regularization=l2,
        class_weight="balanced",
    )


def _make_rf(active_features: Sequence[str], *, n_est: int = 40, md: int = 6, msl: int = 60, mf: int = 4) -> SchemaRandomForestModel:
    return SchemaRandomForestModel(
        active_features=active_features,
        schema_version=S3_PRECMD_V4_SCHEMA_VERSION,
        n_estimators=n_est,
        max_depth=md,
        min_samples_leaf=msl,
        max_features=mf,
        class_weight="balanced",
    )


def _make_lr(active_features: Sequence[str], *, c_reg: float = 0.1) -> SchemaLogisticModel:
    return SchemaLogisticModel(
        active_features=active_features,
        schema_version=S3_PRECMD_V4_SCHEMA_VERSION,
        c_reg=c_reg,
        class_weight="balanced",
        log1p_features=("s2_failed_logins",),
    )


def _build_v4_candidates() -> List[Tuple[str, str, Any]]:
    """Return (candidate_name, feature_set_group, factory_fn) covering all 5 Sprint 19 feature sets."""
    return [
        ("V4_Protocol_GBDT", "Protocol", lambda: _make_gbdt(V4_PROTOCOL_FEATURES)),
        ("V4_Behavior_GBDT", "Behavior", lambda: _make_gbdt(V4_BEHAVIOR_FEATURES, msl=80, l2=40.0)),
        (
            "V4_ClientRobust_Blend",
            "ClientRobust",
            lambda: MultiComponentV4Ensemble(
                components=[("gbdt", 0.60, _make_gbdt(V4_CLIENT_ROBUST_FEATURES)), ("rf", 0.40, _make_rf(V4_CLIENT_ROBUST_FEATURES))],
                active_features=V4_CLIENT_ROBUST_FEATURES,
            ),
        ),
        (
            "V4_CampaignRobust_GBDT_LR",
            "CampaignRobust",
            lambda: MultiComponentV4Ensemble(
                components=[("gbdt", 0.85, _make_gbdt(V4_CAMPAIGN_ROBUST_FEATURES)), ("lr", 0.15, _make_lr(V4_CAMPAIGN_ROBUST_FEATURES))],
                active_features=V4_CAMPAIGN_ROBUST_FEATURES,
            ),
        ),
        ("V4_Hybrid_LR", "Hybrid", lambda: _make_lr(V4_HYBRID_FEATURES)),
        ("V4_Hybrid_RF", "Hybrid", lambda: _make_rf(V4_HYBRID_FEATURES)),
        ("V4_Hybrid_GBDT", "Hybrid", lambda: _make_gbdt(V4_HYBRID_FEATURES)),
        (
            "V4_Hybrid_GBDT_LR",
            "Hybrid",
            lambda: MultiComponentV4Ensemble(
                components=[("gbdt", 0.85, _make_gbdt(V4_HYBRID_FEATURES)), ("lr", 0.15, _make_lr(V4_HYBRID_FEATURES))],
                active_features=V4_HYBRID_FEATURES,
            ),
        ),
        (
            "V4_Hybrid_TriBlend",
            "Hybrid",
            lambda: MultiComponentV4Ensemble(
                components=[
                    ("gbdt", 0.55, _make_gbdt(V4_HYBRID_FEATURES)),
                    ("rf", 0.30, _make_rf(V4_HYBRID_FEATURES)),
                    ("lr", 0.15, _make_lr(V4_HYBRID_FEATURES)),
                ],
                active_features=V4_HYBRID_FEATURES,
            ),
        ),
    ]


def _score_eval_block(
    scores: Sequence[float],
    y: np.ndarray,
    visitor_ids: Sequence[str],
    X_v2: np.ndarray,
    *,
    budgets: Sequence[float] = (0.01, 0.05, 0.10),
    n_boot: int = 500,
    seed: int = DEFAULT_SEED,
) -> Dict[str, Any]:
    y_list = y.tolist()
    ev = evaluate_scorer_over_budgets(scores, y_list, budgets=budgets)
    cal = compute_calibration_metrics(scores, y_list)
    ties = audit_ranking_and_ties(scores, y_list, budgets=budgets, top_n_bins=10)
    sub = evaluate_client_family_subgroups(X_v2, y, scores, visitor_ids, budget=0.10, n_boot=min(n_boot, 300), seed=seed)
    boot = cluster_bootstrap_metrics(scores, y_list, visitor_ids, budget=0.10, n_boot=n_boot, seed=seed)
    return {
        "pr_auc": ev["pr_auc"],
        "budgets": ev["budgets"],
        "calibration": cal,
        "unique_scores": int(ties["unique_scores"]),
        "max_tie_group": int(ties["largest_tie_groups"][0]["count"]) if ties["largest_tie_groups"] else 0,
        "bootstrap_10pct": boot,
        "subgroups_10pct": sub["subgroups"],
    }


def run_v4_experiment(
    *,
    v4_dataset_dir: Path = DEFAULT_V4_RESULTS_DIR,
    v2_dataset_dir: Path = DEFAULT_V2_DIR,
    v3_dataset_dir: Path = DEFAULT_V3_DIR,
    v2_candidate_path: Path = DEFAULT_V2_CANDIDATE,
    v3_candidate_path: Path = DEFAULT_V3_CANDIDATE,
    v4_models_dir: Path = DEFAULT_V4_MODELS_DIR,
    results_dir: Path = DEFAULT_V4_RESULTS_DIR,
    n_boot: int = 500,
    seed: int = DEFAULT_SEED,
    verify_repo_frozen: bool = True,
) -> Dict[str, Any]:
    """Train, CV, LOFO-validate, and calibrate strictly on train/val; then run retrospective diagnostic."""
    frozen_before = verify_frozen_artifacts(PROJECT_ROOT) if verify_repo_frozen else None
    v3_sha_before = _sha256_file(v3_candidate_path) if Path(v3_candidate_path).is_file() else None

    X_tr4, y_tr, rows_tr4 = load_schema_parquet_split(Path(v4_dataset_dir) / f"train_{S3_PRECMD_V4_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V4_SCHEMA_VERSION)
    X_va4, y_va, rows_va4 = load_schema_parquet_split(Path(v4_dataset_dir) / f"validation_{S3_PRECMD_V4_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V4_SCHEMA_VERSION)
    X_te4, y_te, rows_te4 = load_schema_parquet_split(Path(v4_dataset_dir) / f"test_{S3_PRECMD_V4_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V4_SCHEMA_VERSION)

    X_tr2, _, rows_tr2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"train_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_va2, _, rows_va2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"validation_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
    X_te2, _, rows_te2 = load_schema_parquet_split(Path(v2_dataset_dir) / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)

    X_te3, _, rows_te3 = load_schema_parquet_split(Path(v3_dataset_dir) / f"test_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    _, _, rows_va3 = load_schema_parquet_split(Path(v3_dataset_dir) / f"validation_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)

    _verify_v2_v3_alignment(rows_tr2, rows_tr4, "train")
    _verify_v2_v3_alignment(rows_va2, rows_va4, "validation")
    _verify_v2_v3_alignment(rows_te2, rows_te4, "test")

    vis_tr = [str(r["visitor_id"]) for r in rows_tr4]
    vis_va = [str(r["visitor_id"]) for r in rows_va4]
    vis_te = [str(r["visitor_id"]) for r in rows_te4]
    fold_tr = _visitor_folds(vis_tr, n_folds=5)
    val_half = _visitor_folds(vis_va, n_folds=2)
    fam_tr = np.asarray(classify_client_families(X_tr2)[0])
    fam_va = np.asarray(classify_client_families(X_va2)[0])
    fam_te = np.asarray(classify_client_families(X_te2)[0])

    # Stage A: Train CV5 + Train->Val LOFO + Validation + Validation Platt (NO TEST TOUCHED)
    specs = _build_v4_candidates()
    trained_models: Dict[str, Any] = {}
    val_results: Dict[str, Dict[str, Any]] = {}

    for cname, group_name, factory in specs:
        oof = np.zeros(len(rows_tr4), dtype=np.float64)
        fold_imps: List[Dict[str, float]] = []
        for fk in range(5):
            mf = factory().fit(X_tr4[fold_tr != fk], y_tr[fold_tr != fk])
            oof[fold_tr == fk] = np.asarray(mf.predict_raw_proba(X_tr4[fold_tr == fk]), dtype=np.float64)
            fold_imps.append(mf.feature_summary())
        cv5_ap = pr_auc_score(oof.tolist(), y_tr.tolist())

        # Train->Val LOFO generalization (hold out libssh / Go from train -> eval on val target family)
        lofo_val_scores: Dict[str, Optional[float]] = {}
        for target_fam in ("Go", "libssh"):
            tr_keep = fam_tr != target_fam
            va_target = fam_va == target_fam
            if np.any(va_target) and len(set(y_tr[tr_keep].tolist())) == 2 and len(set(y_va[va_target].tolist())) == 2:
                m_lofo = factory().fit(X_tr4[tr_keep], y_tr[tr_keep])
                sc_lofo = m_lofo.predict_raw_proba(X_va4[va_target])
                lofo_val_scores[target_fam] = round(pr_auc_score(sc_lofo, y_va[va_target].tolist()), 6)
            else:
                lofo_val_scores[target_fam] = None

        full_m = factory().fit(X_tr4, y_tr)
        raw_va = full_m.predict_raw_proba(X_va4)
        h0, h1 = val_half == 0, val_half == 1
        platt_h0 = fit_logistic_recalibration(np.asarray(raw_va)[h0].tolist(), y_va[h0].tolist())
        cal_h1 = compute_calibration_metrics(apply_logistic_recalibration(np.asarray(raw_va)[h1].tolist(), **platt_h0), y_va[h1].tolist())
        full_m.platt_calibrator = fit_logistic_recalibration(raw_va, y_va.tolist())
        cal_va = full_m.predict_proba(X_va4)
        trained_models[cname] = full_m

        val_block = _score_eval_block(cal_va, y_va, vis_va, X_va2, budgets=(0.01, 0.05, 0.10), n_boot=min(n_boot, 300), seed=seed)
        para_sub = val_block["subgroups_10pct"].get("Paramiko", {})
        para_t10 = (float(para_sub["global_top10_impact"]["expected_selected"]) / float(para_sub["n_sessions"])) if para_sub.get("present") and para_sub.get("n_sessions", 0) > 0 else 0.0

        imp_stability = {
            f: {
                "mean": round(float(np.mean([fi[f] for fi in fold_imps])), 6),
                "std": round(float(np.std([fi[f] for fi in fold_imps])), 6),
            }
            for f in full_m.active_features
        }

        val_results[cname] = {
            "feature_group": group_name,
            "model_family": full_m.to_dict()["model_family"],
            "active_features": list(full_m.active_features),
            "cv5_visitor_pr_auc": round(cv5_ap, 6),
            "val_lofo_pr_auc": lofo_val_scores,
            "val_half_platt_brier": cal_h1["brier_score"],
            "val_half_platt_ece": cal_h1["ece"],
            "platt_calibrator": dict(full_m.platt_calibrator),
            "paramiko_val_top10_rate": round(para_t10, 6),
            "importance_cv5_stability": imp_stability,
            **val_block,
        }
        print(
            f"StageA {cname:28s} | CV5={cv5_ap:.4f} ValAP={val_block['pr_auc']:.4f} "
            f"valH1B={cal_h1['brier_score']:.4f} ParaT10={para_t10:.2f} "
            f"LOFO_lib={lofo_val_scores.get('libssh')}",
            flush=True,
        )

    # Pre-registered selection STRICTLY using train-CV, val-LOFO, and validation metrics
    eligible = [
        cname for cname, v in val_results.items()
        if v["unique_scores"] >= 100
        and v["paramiko_val_top10_rate"] <= 0.10
        and (v["val_lofo_pr_auc"].get("libssh") or 0.0) >= 0.85
    ]
    pool = eligible if eligible else list(val_results)
    selected_name = max(
        pool,
        key=lambda c: (
            0.5 * val_results[c]["pr_auc"] + 0.5 * val_results[c]["cv5_visitor_pr_auc"],
            float((val_results[c]["subgroups_10pct"].get("Go", {}).get("within_family_ranking") or {}).get("pr_auc") or 0.0),
            -val_results[c]["val_half_platt_brier"],
        ),
    )

    # Save versioned Sprint 19 artifacts separately under models/candidates/s3_precmd_v4/
    models_out = Path(v4_models_dir)
    models_out.mkdir(parents=True, exist_ok=True)
    saved_artifacts: Dict[str, Dict[str, Any]] = {}
    for cname in val_results:
        fpath = models_out / f"{cname.lower()}.json"
        sha = save_v4_model(trained_models[cname], fpath, metadata={"candidate_name": cname, "selected_overall": cname == selected_name, **val_results[cname]})
        saved_artifacts[cname] = {"path": str(fpath), "sha256": sha}

    sel_path = models_out / "selected_candidate.json"
    sel_sha = save_v4_model(
        trained_models[selected_name],
        sel_path,
        metadata={
            "candidate_name": selected_name,
            "selection_criterion": "validation_plus_cv5_and_lofo_robustness_no_test_tuning",
            "selected_at_utc": datetime.now(timezone.utc).isoformat(),
            **val_results[selected_name],
        },
    )

    # Stage B: Retrospective Diagnostic Evaluation on previously examined `test` (2025-08-09)
    # Explicitly labeled retrospective diagnostic only; zero effect on training, calibration, or selection.
    v2_model, _ = load_candidate_model(v2_candidate_path)
    v3_model = load_recovery_model(v3_candidate_path)
    v2_te = v2_model.predict_proba(X_te2)
    v3_te = v3_model.predict_proba(X_te3)

    train_prev = float(np.mean(y_tr))
    kex_idx = S3_PRECMD_V4_FEATURES.index("s1_kex_count")
    algo_idx = S3_PRECMD_V4_FEATURES.index("s1_algo_sum")
    retro_baselines = {
        "Baseline_R0_random": _score_eval_block(score_r0_random(len(y_te), seed=seed), y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
        "Baseline_constant_prevalence": _score_eval_block([train_prev] * len(y_te), y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
        "Rule_S1_kex_count": _score_eval_block(X_te4[:, kex_idx].tolist(), y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
        "Rule_S1_algo_sum": _score_eval_block(X_te4[:, algo_idx].tolist(), y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
        "Frozen_Sprint13_V2_GBDT": _score_eval_block(v2_te, y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
        "Frozen_Sprint17_V3_Blend": _score_eval_block(v3_te, y_te, vis_te, X_te2, n_boot=n_boot, seed=seed),
    }

    retro_v4_models: Dict[str, Any] = {}
    for cname, m in trained_models.items():
        sc_te = m.predict_proba(X_te4)
        block = _score_eval_block(sc_te, y_te, vis_te, X_te2, n_boot=n_boot, seed=seed)
        delta_v2 = paired_cluster_bootstrap_delta(sc_te, v2_te, y_te.tolist(), vis_te, budget=0.10, n_boot=n_boot, seed=seed)
        delta_v3 = paired_cluster_bootstrap_delta(sc_te, v3_te, y_te.tolist(), vis_te, budget=0.10, n_boot=n_boot, seed=seed)

        # Retrospective LOFO on test families too
        lofo_te: Dict[str, Any] = {}
        for target_fam in ("Go", "libssh", "Unknown"):
            keep_tr = fam_tr != target_fam
            te_mask = fam_te == target_fam
            if np.any(te_mask) and len(set(y_tr[keep_tr].tolist())) == 2 and len(set(y_te[te_mask].tolist())) == 2:
                spec_fn = next(f for n, _, f in specs if n == cname)
                ml = spec_fn().fit(X_tr4[keep_tr], y_tr[keep_tr])
                lofo_te[target_fam] = {
                    "within_family_pr_auc": round(pr_auc_score(ml.predict_raw_proba(X_te4[te_mask]), y_te[te_mask].tolist()), 6),
                    "global_test_pr_auc": round(pr_auc_score(ml.predict_raw_proba(X_te4), y_te.tolist()), 6),
                }

        retro_v4_models[cname] = {
            **block,
            "paired_delta_vs_v2": delta_v2,
            "paired_delta_vs_v3": delta_v3,
            "retrospective_test_lofo": lofo_te,
        }

    frozen_after = verify_frozen_artifacts(PROJECT_ROOT) if verify_repo_frozen else None
    v3_sha_after = _sha256_file(v3_candidate_path) if Path(v3_candidate_path).is_file() else None
    exp2_eval_path = PROJECT_ROOT / "results" / "exp2_precmd_candidates_20261209" / "candidate_evaluation.json"
    orig_ref = json.loads(exp2_eval_path.read_text(encoding="utf-8")).get("original_model_reference", {}) if exp2_eval_path.is_file() else {}

    out_dir = Path(results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "schema_version": S3_PRECMD_V4_SCHEMA_VERSION,
        "features": list(S3_PRECMD_V4_FEATURES),
        "feature_groups": {
            "Protocol": list(V4_PROTOCOL_FEATURES),
            "Behavior": list(V4_BEHAVIOR_FEATURES),
            "ClientRobust": list(V4_CLIENT_ROBUST_FEATURES),
            "CampaignRobust": list(V4_CAMPAIGN_ROBUST_FEATURES),
            "Hybrid": list(V4_HYBRID_FEATURES),
        },
        "artifact_integrity": {
            "frozen_v2_unchanged": (frozen_before["hashes"] == frozen_after["hashes"]) if (frozen_before and frozen_after) else None,
            "frozen_v3_unchanged": v3_sha_before == v3_sha_after,
            "original_model_sha256": frozen_after["original_model_sha256"] if frozen_after else None,
            "frozen_v2_sha256": frozen_after["selected_candidate_sha256"] if frozen_after else None,
            "frozen_v3_sha256": v3_sha_after,
        },
        "selection": {
            "selected_candidate": selected_name,
            "selected_artifact": {"path": str(sel_path), "sha256": sel_sha},
            "family_artifacts": saved_artifacts,
            "selection_pool": pool,
        },
        "validation_candidates": val_results,
        "historical_original_model_reference": orig_ref,
        "retrospective_diagnostic_evaluation": {
            "warning": "Evaluated on previously examined test split (2025-08-09); not used for selection or calibration.",
            "baselines": retro_baselines,
            "v4_candidates": retro_v4_models,
        },
    }
    (out_dir / "v4_generalization_evaluation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sprint 19 s3_precmd_v4 generalization pipeline")
    p.add_argument("--build-datasets", action="store_true", help="Build aligned s3_precmd_v4 Parquets first")
    p.add_argument("--build-only", action="store_true", help="Exit after building s3_precmd_v4 Parquets")
    p.add_argument("--n-boot", type=int, default=500)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.build_datasets or args.build_only:
        t0 = time.perf_counter()
        man = build_v4_datasets_from_v2_sessions()
        print(f"Built s3_precmd_v4 Parquets in {time.perf_counter()-t0:.1f}s (passed={man['validation']['passed']})", flush=True)
        if args.build_only:
            return 0
    rep = run_v4_experiment(n_boot=args.n_boot)
    sel = rep["selection"]["selected_candidate"]
    vc = rep["validation_candidates"][sel]
    rc = rep["retrospective_diagnostic_evaluation"]["v4_candidates"][sel]
    print(f"Selected V4: {sel} | CV5={vc['cv5_visitor_pr_auc']:.4f} ValAP={vc['pr_auc']:.4f} ValLOFO_lib={vc['val_lofo_pr_auc'].get('libssh')} ParaT10_val={vc['paramiko_val_top10_rate']:.2f}", flush=True)
    print(f"Retrospective Test {sel}: AP={rc['pr_auc']:.4f} P1={rc['budgets']['1%']['precision']:.4f} P5={rc['budgets']['5%']['precision']:.4f} R5={rc['budgets']['5%']['recall']:.4f} R10={rc['budgets']['10%']['recall']:.4f} Brier={rc['calibration']['brier_score']:.4f} ECE={rc['calibration']['ece']:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
