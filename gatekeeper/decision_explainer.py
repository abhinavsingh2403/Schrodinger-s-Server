"""Explainable AI decision reporting and LR log-odds feature attribution.

Computes structured reason codes, policy metadata, and additive linear/log-odds feature
contributions for PurePythonLogisticRegression without heavy dependencies or causal claims.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from gatekeeper.features import STAGE_ALLOWED_FEATURES

EXPLANATION_NOTE = (
    "Feature contributions measure additive changes to the model's linear log-odds score "
    "before sigmoid probability mapping; they are associative, not causal."
)


def compute_lr_feature_contributions(
    model: Any,
    feature_names: Sequence[str],
    raw_vector: Sequence[float],
) -> dict[str, Any] | None:
    """Compute exact min-max normalized linear / log-odds feature contributions for LR.

    Returns None when model attributes are missing or incompatible.
    """
    if model is None:
        return None
    weights = getattr(model, "weights", None)
    mins = getattr(model, "mins", None)
    ranges = getattr(model, "ranges", None)
    bias = getattr(model, "bias", None)
    if (
        not isinstance(weights, (list, tuple))
        or not isinstance(mins, (list, tuple))
        or not isinstance(ranges, (list, tuple))
        or bias is None
        or len(weights) != len(feature_names)
        or len(mins) != len(feature_names)
        or len(ranges) != len(feature_names)
        or len(raw_vector) != len(feature_names)
    ):
        return None

    contributions: list[dict[str, Any]] = []
    linear_sum = float(bias)
    if not math.isfinite(linear_sum):
        return None

    for idx, fname in enumerate(feature_names):
        raw_val = float(raw_vector[idx])
        lo = float(mins[idx])
        span = float(ranges[idx])
        w = float(weights[idx])
        if not (math.isfinite(raw_val) and math.isfinite(lo) and math.isfinite(span) and span > 0.0 and math.isfinite(w)):
            return None
        norm_val = (raw_val - lo) / span
        contrib = w * norm_val
        linear_sum += contrib
        contributions.append({
            "feature": str(fname),
            "raw_value": round(raw_val, 6),
            "normalized_value": round(norm_val, 6),
            "weight": round(w, 6),
            "contribution": round(contrib, 6),
            "direction": "increases_score" if contrib > 0 else ("decreases_score" if contrib < 0 else "neutral"),
        })

    clipped_z = max(-20.0, min(20.0, linear_sum))
    prob = 1.0 / (1.0 + math.exp(-clipped_z))
    ordered = sorted(contributions, key=lambda item: abs(item["contribution"]), reverse=True)
    top_readable = [
        f"{c['feature']}={c['raw_value']:g} ({c['contribution']:+.4f} log-odds)"
        for c in ordered[:5]
    ]

    return {
        "model_family": "LogisticRegression",
        "bias": round(float(bias), 6),
        "linear_score": round(linear_sum, 6),
        "clipped_linear_score": round(clipped_z, 6),
        "predicted_probability": round(prob, 6),
        "contributions": ordered,
        "top_features": top_readable,
        "note": EXPLANATION_NOTE,
    }


def determine_ml_influence_status(
    *,
    decision_mode: str,
    stage: str,
    model_available: bool,
    ml_recommendation: str | None,
    rule_recommendation: str | None,
    mandatory_floor: str,
    final_tier: str,
    budget_blocked: bool,
) -> str:
    """Classify whether ML changed or was blocked/overridden on this decision."""
    if decision_mode == "RULE_ONLY":
        return "DISABLED_IN_MODE"
    if stage != "S3":
        return "NOT_ELIGIBLE"
    if not model_available or ml_recommendation is None:
        return "MODEL_UNAVAILABLE"
    if mandatory_floor in ("T2", "T3"):
        return "ML_OVERRIDDEN_BY_MANDATORY_FLOOR"
    if budget_blocked and ml_recommendation in ("T2", "T3"):
        return "ML_UPGRADE_BLOCKED_BY_BUDGET"
    if ml_recommendation != (rule_recommendation or "T1"):
        if final_tier == ml_recommendation and final_tier == "T2":
            return "ML_UPGRADE_TRIGGERED"
        if final_tier == ml_recommendation and final_tier == "T1":
            return "ML_RESTRAINED_RULE_UPGRADE"
    if final_tier == "T2" and ml_recommendation == "T2":
        return "ML_AGREED_UPGRADE"
    return "ML_AGREED_T1"


def format_decision_reason(
    *,
    stage: str,
    decision_mode: str,
    final_tier: str,
    reason_codes: list[str],
    ml_score: float | None,
    ml_threshold: float | None,
    rule_source: str,
) -> str:
    """Create a factual, concise explanation sentence grounded in actual reason codes."""
    if "VISITOR_MEMORY_RETAINED" in reason_codes:
        return f"[{decision_mode} {stage}] Retained {final_tier} due to returning visitor memory obligation."
    if "MANDATORY_TIER_RETAINED" in reason_codes:
        return f"[{decision_mode} {stage}] Retained existing session tier {final_tier} (upward-only policy)."
    if "BUDGET_BLOCKED" in reason_codes:
        return f"[{decision_mode} {stage}] Upgrade recommended but blocked by 10% discretionary budget; stayed {final_tier}."
    if "MODEL_SCHEMA_MISMATCH" in reason_codes:
        return f"[{decision_mode} {stage}] S3 ML artifact rejected due to schema mismatch; safe fallback to {final_tier} ({rule_source})."
    if "MODEL_UNAVAILABLE" in reason_codes:
        return f"[{decision_mode} {stage}] S3 ML artifact unavailable; safe fallback to {final_tier} ({rule_source})."
    if "ML_ABOVE_THRESHOLD" in reason_codes and ml_score is not None and ml_threshold is not None:
        return f"[{decision_mode} {stage}] S3 ML score {ml_score:.6f} >= {ml_threshold:.6f}; admitted {final_tier}."
    if "ML_BELOW_THRESHOLD" in reason_codes and ml_score is not None and ml_threshold is not None:
        return f"[{decision_mode} {stage}] S3 ML score {ml_score:.6f} < {ml_threshold:.6f}; retained {final_tier}."
    if "S2_AUTH_DEFERRED_TO_S3" in reason_codes:
        return f"[{decision_mode} {stage}] Auth rule ({rule_source}) recorded; discretionary upgrade deferred to S3 ML."
    if "S5_AWAITING_THIRD_COMMAND" in reason_codes:
        return f"[{decision_mode} {stage}] Command count below S5 3rd-command boundary; retained {final_tier}."
    if "RULE_RECOMMENDATION" in reason_codes:
        return f"[{decision_mode} {stage}] Rule signal {rule_source} evaluated -> {final_tier}."
    return f"[{decision_mode} {stage}] Evaluated under {rule_source} -> {final_tier}."


def build_decision_explanation(
    *,
    session_id: str,
    visitor_id: str,
    timestamp: str,
    stage: str,
    decision_mode: str,
    model_id: str,
    model_version: str,
    ml_score: float | None,
    ml_threshold: float | None,
    rule_recommendation: str,
    ml_recommendation: str | None,
    previous_tier: str,
    mandatory_tier_floor: str,
    proposed_tier: str,
    final_tier: str,
    budget_status: dict[str, Any] | None,
    reason_codes: list[str],
    rule_source: str,
    model_available: bool,
    fallback_used: bool,
    fallback_reason: str | None,
    latency_ms: float,
    provenance: str,
    lr_contributions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the canonical explainability record returned by API and stored in SQLite."""
    blocked = bool((budget_status or {}).get("blocked", False))
    ml_influence_status = determine_ml_influence_status(
        decision_mode=decision_mode,
        stage=stage,
        model_available=model_available,
        ml_recommendation=ml_recommendation,
        rule_recommendation=rule_recommendation,
        mandatory_floor=mandatory_tier_floor,
        final_tier=final_tier,
        budget_blocked=blocked,
    )
    decision_reason = format_decision_reason(
        stage=stage,
        decision_mode=decision_mode,
        final_tier=final_tier,
        reason_codes=reason_codes,
        ml_score=ml_score,
        ml_threshold=ml_threshold,
        rule_source=rule_source,
    )
    return {
        "session_id": session_id,
        "visitor_id": visitor_id,
        "timestamp": timestamp,
        "stage": stage,
        "decision_mode": decision_mode,
        "model_id": model_id,
        "model_version": model_version,
        "ml_score": round(ml_score, 6) if ml_score is not None else None,
        "ml_threshold": round(ml_threshold, 6) if ml_threshold is not None else None,
        "rule_recommendation": rule_recommendation,
        "ml_recommendation": ml_recommendation,
        "previous_tier": previous_tier,
        "mandatory_tier_floor": mandatory_tier_floor,
        "proposed_tier": proposed_tier,
        "final_tier": final_tier,
        "budget_status": {
            "blocked": blocked,
            "sessions": (budget_status or {}).get("sessions", 0),
            "escalated_sessions": (budget_status or {}).get("escalated_sessions", 0),
            "limit": (budget_status or {}).get("limit", 0),
            "mandatory_over_cap": (budget_status or {}).get("mandatory_over_cap", 0),
        },
        "reason_codes": list(reason_codes),
        "decision_reason": decision_reason,
        "ml_influence_status": ml_influence_status,
        "fallback_status": {
            "fallback_used": bool(fallback_used),
            "reason": fallback_reason,
        },
        "latency_ms": round(float(latency_ms), 3),
        "provenance": provenance,
        "feature_contributions": lr_contributions,
        "top_features": list((lr_contributions or {}).get("top_features", [])),
    }


def validate_lr_explanation_schema(feature_names: Sequence[str]) -> bool:
    """Confirm features align with canonical S3 feature order."""
    return list(feature_names) == list(STAGE_ALLOWED_FEATURES["S3"])
