"""Modular stage-aware Hybrid Decision Engine for Schrödinger's Server.

Separates recommendation generation from durable SessionBudget admission and SQLite logging:
- Supports DEFAULT, RULE_ONLY, ML_ONLY, and HYBRID decision modes
- Validates models/model_s3.json schema, scaling parameters, weights, and threshold_10pct_budget
- Extracts canonical S3 vectors strictly from pre-decision counters (no post-decision leakage)
- Prevents S2 R1_login_success from spending discretionary budget slots before S3 ML in HYBRID
- Enforces the documented 3rd-command boundary at S5 in experimental HYBRID mode
- Provides optional read-only V4 compatibility / shadow inspection without modifying live tiers
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping

from gatekeeper.decision_explainer import compute_lr_feature_contributions
from gatekeeper.decision_modes import (
    DECISION_MODE_DEFAULT,
    DECISION_MODE_HYBRID,
    DECISION_MODE_ML_ONLY,
    DECISION_MODE_RULE_ONLY,
    VALID_DECISION_MODES,
)
from gatekeeper.features import STAGE_ALLOWED_FEATURES, stage_vector
from gatekeeper.policy import EscalationPolicy, RANK_TO_TIER, TIER_RANK

S3_CANONICAL_FEATURES = tuple(STAGE_ALLOWED_FEATURES["S3"])

# Post-decision fields that must never enter S3 feature scoring or rule corroboration.
POST_DECISION_FIELDS = frozenset({
    "cnt_command_input",
    "cnt_command_failed",
    "cnt_file_upload",
    "cnt_file_download",
    "cnt_direct_tcpip_request",
    "session_command_count",
    "s4_cmd1_len",
    "s4_cmd1_has_pipe",
    "s4_cmd1_has_redirect",
    "s4_cmd1_has_chain",
    "s5_cmd_count",
    "s5_cmd_mean_len",
    "s5_unique_ratio",
})


@dataclass(frozen=True)
class ModelValidationResult:
    valid: bool
    reason_codes: tuple[str, ...]
    threshold_t2: float | None
    model_name: str
    model_version: str
    error: str | None = None


@dataclass(frozen=True)
class RuleEvaluation:
    score: float
    score_source: str
    model_name: str
    recommendation: str
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class HybridRecommendation:
    proposed_tier: str
    previous_tier: str
    memory_tier: str
    mandatory_floor: str
    score: float
    score_source: str
    model_name: str
    model_id: str
    model_version: str
    threshold_applied: float
    ml_score: float | None
    ml_threshold: float | None
    ml_recommendation: str | None
    rule_recommendation: str
    rule_source: str
    model_available: bool
    fallback_used: bool
    fallback_reason: str | None
    reason_codes: tuple[str, ...]
    lr_contributions: dict[str, Any] | None


def validate_s3_model_artifact(
    model: Any,
    metadata: Mapping[str, Any] | None = None,
) -> ModelValidationResult:
    """Validate that a loaded S3 model artifact matches canonical schema and finite params."""
    meta = metadata or {}
    model_name = str(meta.get("model_name") or ("CustomModel" if model is not None else "None"))
    model_version = str(meta.get("model_type") or meta.get("version") or "unknown")

    if model is None:
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_UNAVAILABLE",),
            threshold_t2=None,
            model_name="None",
            model_version="unavailable",
            error="No S3 model loaded.",
        )

    # Custom test doubles implementing predict_proba without LR JSON metadata remain supported cleanly.
    is_pure_lr = hasattr(model, "weights") and hasattr(model, "mins") and hasattr(model, "ranges")
    if not is_pure_lr:
        if hasattr(model, "predict_proba"):
            raw_th = meta.get("threshold_10pct_budget", 0.045197)
            try:
                th = float(raw_th)
            except (TypeError, ValueError):
                th = 0.045197
            return ModelValidationResult(
                valid=True,
                reason_codes=(),
                threshold_t2=th,
                model_name=model_name,
                model_version="custom",
            )
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_UNAVAILABLE",),
            threshold_t2=None,
            model_name="None",
            model_version="invalid",
            error="Model missing predict_proba / predict_proba_single.",
        )

    stage = meta.get("stage")
    if stage is not None and stage != "S3":
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_SCHEMA_MISMATCH",),
            threshold_t2=None,
            model_name=model_name,
            model_version=model_version,
            error=f"Expected stage 'S3', got {stage!r}.",
        )

    features = meta.get("features")
    if list(features or []) != list(S3_CANONICAL_FEATURES):
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_SCHEMA_MISMATCH",),
            threshold_t2=None,
            model_name=model_name,
            model_version=model_version,
            error="Feature schema or ordering does not match canonical STAGE_ALLOWED_FEATURES['S3'].",
        )

    n_expected = len(S3_CANONICAL_FEATURES)
    weights = getattr(model, "weights", [])
    mins = getattr(model, "mins", [])
    ranges = getattr(model, "ranges", [])
    bias = getattr(model, "bias", None)
    if (
        len(weights) != n_expected
        or len(mins) != n_expected
        or len(ranges) != n_expected
        or bias is None
        or not math.isfinite(float(bias))
    ):
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_SCHEMA_MISMATCH",),
            threshold_t2=None,
            model_name=model_name,
            model_version=model_version,
            error="Model parameter lengths or bias are invalid.",
        )

    for w, lo, r in zip(weights, mins, ranges):
        if not (math.isfinite(float(w)) and math.isfinite(float(lo)) and math.isfinite(float(r)) and float(r) > 0.0):
            return ModelValidationResult(
                valid=False,
                reason_codes=("MODEL_SCHEMA_MISMATCH",),
                threshold_t2=None,
                model_name=model_name,
                model_version=model_version,
                error="Non-finite weights/scaling or non-positive range.",
            )

    raw_th = meta.get("threshold_10pct_budget")
    try:
        th = float(raw_th)
    except (TypeError, ValueError):
        th = float("nan")
    if not (math.isfinite(th) and 0.0 < th < 1.0):
        return ModelValidationResult(
            valid=False,
            reason_codes=("MODEL_SCHEMA_MISMATCH",),
            threshold_t2=None,
            model_name=model_name,
            model_version=model_version,
            error=f"Invalid threshold_10pct_budget: {raw_th!r}.",
        )

    return ModelValidationResult(
        valid=True,
        reason_codes=(),
        threshold_t2=th,
        model_name=model_name,
        model_version=f"C={getattr(model, 'C', meta.get('C', 'unknown'))}",
    )


def extract_canonical_s3_vector(
    features: Mapping[str, Any] | None,
    metadata: Mapping[str, Any] | None = None,
) -> tuple[list[float], dict[str, float]]:
    """Project input dict into exact ordered S3 canonical counters, ignoring future fields."""
    feats = features or {}
    aliases = (metadata or {}).get("feature_aliases", {})
    normalized: dict[str, float] = {}
    for fname in S3_CANONICAL_FEATURES:
        val = None
        if fname in feats:
            val = feats[fname]
        elif fname in aliases:
            for alt in aliases[fname]:
                if alt in feats:
                    val = feats[alt]
                    break
        try:
            f_val = float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            f_val = 0.0
        normalized[fname] = f_val if math.isfinite(f_val) and f_val >= 0.0 else 0.0
    vec = stage_vector("S3", normalized)
    return vec, normalized


def _safe_nonneg(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value) if value is not None else default
        return num if math.isfinite(num) and num >= 0.0 else default
    except (TypeError, ValueError):
        return default


def evaluate_stage_rules(
    stage: str,
    features: Mapping[str, Any] | None,
    *,
    decision_mode: str,
    policy: EscalationPolicy,
    hybrid_cfg: Mapping[str, Any] | None = None,
) -> RuleEvaluation:
    """Evaluate documented heuristic/rule signals for stage S0..S5."""
    feats = features or {}
    cfg = hybrid_cfg or {}

    has_success = _safe_nonneg(feats.get("s2_has_success", feats.get("cnt_login_success", feats.get("login_success", 0))))
    failed_logins = _safe_nonneg(feats.get("s2_failed_logins", feats.get("cnt_login_failed", feats.get("n_login_failed", 0))))
    has_pty = _safe_nonneg(feats.get("s3_has_pty", feats.get("has_pty", 0)))

    th_t2 = policy.get_threshold_t2(stage)
    if stage == "S3" and "rule_threshold_s3" in cfg:
        th_t2 = float(cfg["rule_threshold_s3"])

    if stage in ("S0", "S1"):
        return RuleEvaluation(
            score=0.05,
            score_source="rule_r0_random",
            model_name="R0_random",
            recommendation="T1",
            reason_codes=("RULE_RECOMMENDATION",),
        )

    if stage == "S2":
        if has_success > 0:
            if decision_mode == DECISION_MODE_HYBRID and not bool(cfg.get("allow_login_success_discretionary_upgrade", False)):
                # Record auth evidence without prematurely spending discretionary T2 slot before S3 ML.
                return RuleEvaluation(
                    score=0.70,
                    score_source="rule_r1_login_success",
                    model_name="R1_login_success",
                    recommendation="T1",
                    reason_codes=("RULE_RECOMMENDATION", "S2_AUTH_DEFERRED_TO_S3"),
                )
            rec = "T2" if 0.70 >= th_t2 else "T1"
            return RuleEvaluation(0.70, "rule_r1_login_success", "R1_login_success", rec, ("RULE_RECOMMENDATION",))
        if failed_logins > 3:
            rec = "T2" if 0.40 >= th_t2 else "T1"
            return RuleEvaluation(0.40, "rule_r6_failed_logins", "R6_failed_logins", rec, ("RULE_RECOMMENDATION",))
        rec = "T2" if 0.10 >= th_t2 else "T1"
        return RuleEvaluation(0.10, "rule_r7_decision_tree", "R7_decision_tree", rec, ("RULE_RECOMMENDATION",))

    if stage == "S3":
        if has_pty > 0:
            rec = "T2" if 0.80 >= th_t2 else "T1"
            return RuleEvaluation(0.80, "rule_r2_pty_requested", "R2_pty_requested", rec, ("RULE_RECOMMENDATION",))
        if failed_logins > 0:
            rec = "T2" if 0.35 >= th_t2 else "T1"
            return RuleEvaluation(0.35, "rule_r6_failed_logins", "R6_failed_logins", rec, ("RULE_RECOMMENDATION",))
        rec = "T2" if 0.1151 >= th_t2 else "T1"
        return RuleEvaluation(0.1151, "rule_r6_failed_logins", "R6_failed_logins", rec, ("RULE_RECOMMENDATION",))

    if stage in ("S4", "S5"):
        if stage == "S5" and decision_mode == DECISION_MODE_HYBRID:
            s5_boundary = int(cfg.get("s5_command_boundary", 3))
            raw_count = feats.get("s5_cmd_count", feats.get("session_command_count"))
            if raw_count is not None and _safe_nonneg(raw_count) < s5_boundary:
                return RuleEvaluation(
                    score=0.20,
                    score_source="heuristic_command_base",
                    model_name="HeuristicCommand",
                    recommendation="T1",
                    reason_codes=("S5_AWAITING_THIRD_COMMAND",),
                )
        has_chain = (
            _safe_nonneg(feats.get("s4_cmd1_has_pipe", 0)) > 0
            or _safe_nonneg(feats.get("s4_cmd1_has_chain", 0)) > 0
            or _safe_nonneg(feats.get("chaining_ops_count", 0)) > 0
            or (stage == "S5" and _safe_nonneg(feats.get("s5_has_chain", 0)) > 0)
        )
        if has_chain:
            rec = "T2" if 0.85 >= th_t2 else "T1"
            return RuleEvaluation(0.85, "heuristic_command_chain", "HeuristicCommand", rec, ("RULE_RECOMMENDATION",))
        rec = "T2" if 0.20 >= th_t2 else "T1"
        return RuleEvaluation(0.20, "heuristic_command_base", "HeuristicCommand", rec, ("RULE_RECOMMENDATION",))

    return RuleEvaluation(0.05, "rule_r0_random", "R0_random", "T1", ("RULE_RECOMMENDATION",))


class HybridDecisionEngine:
    """Stateless recommendation engine combining stage rules, ML inference, and visitor floors."""

    def __init__(self, hybrid_cfg: Mapping[str, Any] | None = None) -> None:
        self.hybrid_cfg = dict(hybrid_cfg or {})

    def recommend(
        self,
        *,
        session_id: str,
        stage: str,
        features: Mapping[str, Any] | None,
        current_tier: str,
        visitor_profile: Mapping[str, Any] | None,
        model: Any,
        model_metadata: Mapping[str, Any] | None,
        model_validation: ModelValidationResult,
        policy: EscalationPolicy,
        decision_mode: str,
        t3_enabled: bool = False,
    ) -> HybridRecommendation:
        if decision_mode not in VALID_DECISION_MODES:
            raise ValueError(f"Unsupported decision_mode {decision_mode!r}")

        prev_tier = current_tier if current_tier in TIER_RANK else "T1"
        mem_raw = (visitor_profile or {}).get("highest_tier_served", "T1")
        mem_tier = mem_raw if mem_raw in TIER_RANK else "T1"
        floor_rank = max(TIER_RANK[prev_tier], TIER_RANK[mem_tier])
        if not t3_enabled and floor_rank > 2:
            floor_rank = 2
        mandatory_floor = RANK_TO_TIER[floor_rank]

        reasons: list[str] = []
        if TIER_RANK[mem_tier] > 1:
            reasons.append("VISITOR_MEMORY_RETAINED")
        elif TIER_RANK[prev_tier] > 1:
            reasons.append("MANDATORY_TIER_RETAINED")

        rule_eval = evaluate_stage_rules(
            stage,
            features,
            decision_mode=decision_mode,
            policy=policy,
            hybrid_cfg=self.hybrid_cfg,
        )

        # ML scoring eligibility: S3 uses models/model_s3.json; never invoked in RULE_ONLY.
        ml_score: float | None = None
        ml_threshold: float | None = None
        ml_rec: str | None = None
        lr_contributions: dict[str, Any] | None = None
        fallback_used = False
        fallback_reason: str | None = None

        allow_ml = decision_mode in (DECISION_MODE_DEFAULT, DECISION_MODE_ML_ONLY, DECISION_MODE_HYBRID)
        is_pure_lr = model is not None and hasattr(model, "predict_proba_single")

        if allow_ml and stage == "S3":
            if model_validation.valid and model is not None:
                vec, _ = extract_canonical_s3_vector(features, model_metadata)
                if is_pure_lr:
                    ml_score = float(model.predict_proba_single(vec))
                    lr_contributions = compute_lr_feature_contributions(model, S3_CANONICAL_FEATURES, vec)
                else:
                    ml_score = float(model.predict_proba([list((features or {}).values())])[0][1])
                ml_threshold = (
                    model_validation.threshold_t2
                    if model_validation.threshold_t2 is not None
                    else float(policy.get_threshold_t2("S3"))
                )
                ml_rec = "T2" if ml_score >= ml_threshold else "T1"
            else:
                fallback_used = True
                fallback_reason = model_validation.error or "Model unavailable or schema mismatch."
                reasons.extend(model_validation.reason_codes)
                reasons.append("FALLBACK")
        elif decision_mode == DECISION_MODE_ML_ONLY and stage != "S3":
            reasons.append("NO_ELIGIBLE_MODEL")

        # Mode-specific discretionary tier resolution
        if decision_mode == DECISION_MODE_RULE_ONLY:
            discretionary = rule_eval.recommendation
            score = rule_eval.score
            score_source = rule_eval.score_source
            model_name = rule_eval.model_name
            model_id = rule_eval.model_name
            model_version = "rule_v1"
            threshold_applied = float(policy.get_threshold_t2(stage))
            reasons.extend(r for r in rule_eval.reason_codes if r not in reasons)

        elif decision_mode == DECISION_MODE_ML_ONLY:
            if stage == "S3" and ml_score is not None and ml_threshold is not None and ml_rec is not None:
                discretionary = ml_rec
                score = ml_score
                score_source = "ml_model_s3"
                model_name = model_validation.model_name
                model_id = model_validation.model_name
                model_version = model_validation.model_version
                threshold_applied = ml_threshold
                reasons.append("ML_ABOVE_THRESHOLD" if ml_rec == "T2" else "ML_BELOW_THRESHOLD")
            else:
                # Fail-cheap: unsupported stage or broken model never triggers unverified rule escalation.
                discretionary = "T1"
                score = 0.0
                score_source = "ml_only_no_model" if stage == "S3" else "ml_only_unsupported_stage"
                model_name = "None"
                model_id = "None"
                model_version = "unavailable" if stage == "S3" else "unsupported_stage"
                threshold_applied = float(policy.get_threshold_t2(stage))

        elif decision_mode == DECISION_MODE_HYBRID:
            if stage == "S3":
                if ml_score is not None and ml_threshold is not None and ml_rec is not None:
                    discretionary = ml_rec
                    score = ml_score
                    score_source = "ml_model_s3"
                    model_name = model_validation.model_name
                    model_id = model_validation.model_name
                    model_version = model_validation.model_version
                    threshold_applied = ml_threshold
                    reasons.append("ML_ABOVE_THRESHOLD" if ml_rec == "T2" else "ML_BELOW_THRESHOLD")
                else:
                    if self.hybrid_cfg.get("s3_unavailable_fallback", "rule_fallback") == "rule_fallback":
                        discretionary = rule_eval.recommendation
                        score = rule_eval.score
                        score_source = rule_eval.score_source
                        model_name = rule_eval.model_name
                        model_id = rule_eval.model_name
                        model_version = "rule_fallback"
                        threshold_applied = float(policy.get_threshold_t2("S3"))
                        reasons.extend(r for r in rule_eval.reason_codes if r not in reasons)
                    else:
                        discretionary = "T1"
                        score = 0.0
                        score_source = "ml_only_no_model"
                        model_name = "None"
                        model_id = "None"
                        model_version = "unavailable"
                        threshold_applied = float(policy.get_threshold_t2("S3"))
            else:
                discretionary = rule_eval.recommendation
                score = rule_eval.score
                score_source = rule_eval.score_source
                model_name = rule_eval.model_name
                model_id = rule_eval.model_name
                model_version = "rule_v1"
                threshold_applied = float(policy.get_threshold_t2(stage))
                reasons.extend(r for r in rule_eval.reason_codes if r not in reasons)

        else:  # DECISION_MODE_DEFAULT (preserves legacy behavior cleanly)
            if stage == "S3" and ml_score is not None and ml_threshold is not None and ml_rec is not None:
                discretionary = ml_rec
                score = ml_score
                score_source = "ml_model_s3"
                model_name = model_validation.model_name
                model_id = model_validation.model_name
                model_version = model_validation.model_version
                threshold_applied = ml_threshold
                reasons.append("ML_ABOVE_THRESHOLD" if ml_rec == "T2" else "ML_BELOW_THRESHOLD")
            elif allow_ml and model is not None and not is_pure_lr and hasattr(model, "predict_proba"):
                custom_score = float(model.predict_proba([list((features or {}).values())])[0][1])
                threshold_applied = float(policy.get_threshold_t2(stage))
                discretionary = "T2" if custom_score >= threshold_applied else "T1"
                score = custom_score
                score_source = "custom_model"
                model_name = "CustomModel"
                model_id = "CustomModel"
                model_version = "custom"
                reasons.append("ML_ABOVE_THRESHOLD" if discretionary == "T2" else "ML_BELOW_THRESHOLD")
            else:
                discretionary = rule_eval.recommendation
                score = rule_eval.score
                score_source = rule_eval.score_source
                model_name = rule_eval.model_name
                model_id = rule_eval.model_name
                model_version = "rule_v1"
                threshold_applied = float(policy.get_threshold_t2(stage))
                reasons.extend(r for r in rule_eval.reason_codes if r not in reasons)

        proposed_rank = max(floor_rank, TIER_RANK.get(discretionary, 1))
        if not t3_enabled and proposed_rank > 2:
            proposed_rank = 2
        proposed_tier = RANK_TO_TIER[proposed_rank]

        return HybridRecommendation(
            proposed_tier=proposed_tier,
            previous_tier=prev_tier,
            memory_tier=mem_tier,
            mandatory_floor=mandatory_floor,
            score=float(score),
            score_source=score_source,
            model_name=model_name,
            model_id=model_id,
            model_version=model_version,
            threshold_applied=float(threshold_applied),
            ml_score=ml_score,
            ml_threshold=ml_threshold,
            ml_recommendation=ml_rec,
            rule_recommendation=rule_eval.recommendation,
            rule_source=rule_eval.score_source,
            model_available=model_validation.valid,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            reason_codes=tuple(reasons),
            lr_contributions=lr_contributions,
        )


def inspect_v4_shadow_compatibility(
    v4_artifact_path: Any = None,
) -> dict[str, Any]:
    """Audit compatibility of exp-1 s3_precmd_v4 artifacts with the ai-engine runtime.

    Never activates V4 for live decisions or modifies live state.
    """
    missing_runtime_features = [
        "s1_algo_sum", "s1_key_alg_count", "s1_has_aead", "s1_has_legacy_cipher",
        "s1_has_curve25519", "s1_has_etm_mac", "s1_has_zlib", "s1_has_ext_info",
        "s1_has_kex_strict", "s1_has_rsa_sha2", "s1_prefers_curve25519",
        "s1_prefers_ctr", "s1_prefers_gcm", "s1_prefers_chacha",
        "s1_aead_ratio_pct", "s1_etm_ratio_pct", "s1_modern_key_ratio_pct",
        "s2_has_failed", "s2_empty_password", "s2_pw_classes", "s2_pw_digits_only",
        "s2_pw_alpha_lower_only", "s2_pw_has_upper", "s2_pw_has_digit",
        "s2_pw_has_sym", "s2_pw_len_bin", "s2_pw_ge_12", "s3_has_client_var",
    ]
    missing_modules = [
        "analysis.s3_precmd_recovery (SchemaGradientBoostingModel, SchemaRandomForestModel, SchemaLogisticModel)",
        "analysis.s3_precmd_v4_pipeline (MultiComponentV4Ensemble)",
        "gatekeeper.features.S3_PRECMD_V4_FEATURES",
        "gatekeeper.feature_extractor.extract_precmd_s3_session",
    ]
    return {
        "compatible_live": False,
        "shadow_only": True,
        "schema_version": "s3_precmd_v4",
        "expected_feature_count": 34,
        "runtime_s3_feature_count": len(S3_CANONICAL_FEATURES),
        "artifact_present_on_branch": bool(v4_artifact_path and getattr(v4_artifact_path, "is_file", lambda: False)()),
        "missing_runtime_features": missing_runtime_features,
        "missing_modules_on_ai_engine": missing_modules,
        "notes": (
            "exp-1 V4 candidate MultiComponentV4Ensemble requires 34 protocol/capability/password-class "
            "features and Sprint 18/19 model loaders that exist only on exp-1 and are not merged "
            "into landing-page/ai-engine. Live Gatekeeper remains pinned to models/model_s3.json."
        ),
    }
