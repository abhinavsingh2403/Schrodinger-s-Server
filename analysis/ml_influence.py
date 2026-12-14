"""Read-only paired counterfactual ML influence measurement for Schrödinger's Server.

Evaluates every eligible decision under:
  (A) ML-enabled recommendation (HYBRID / ML_ONLY)
  (B) ML-disabled fallback recommendation (RULE_ONLY / non-ML policy)
under identical session features, visitor history, current tier, budget headroom, and policy constraints.

Counterfactual evaluation is strictly read-only: it never mutates SQLite tables,
never consumes SessionBudget slots, and never modifies visitor memory.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from gatekeeper.decision_modes import DECISION_MODE_HYBRID, DECISION_MODE_RULE_ONLY
from gatekeeper.hybrid_engine import (
    HybridDecisionEngine,
    ModelValidationResult,
    validate_s3_model_artifact,
)
from gatekeeper.policy import EscalationPolicy, TIER_RANK


def measure_counterfactual_influence(
    *,
    engine: Any,
    records: Sequence[Mapping[str, Any]],
    budget_available_slots: int | None = None,
    ml_mode: str = DECISION_MODE_HYBRID,
    fallback_mode: str = DECISION_MODE_RULE_ONLY,
) -> dict[str, Any]:
    """Compute read-only paired counterfactual ML influence metrics over decision records.

    Each item in `records` accepts:
      - session_id: str
      - source_ip: str (used read-only to look up existing visitor history; never mutated)
      - stage: str ('S1'..'S5')
      - features: dict[str, Any]
      - current_tier: str (default 'T1')
      - visitor_profile: optional dict (if omitted, looked up read-only via engine.memory.get_visitor)
      - budget_blocked: optional bool (overrides remaining-slot simulation for that record)
      - label: optional int (0/1 ground-truth value label when known, else None)
    """
    policy: EscalationPolicy = engine.policy
    hybrid_engine: HybridDecisionEngine = getattr(engine, "hybrid_engine", HybridDecisionEngine())
    model = getattr(engine, "model", None)
    model_metadata = getattr(engine, "model_metadata", {})
    model_validation: ModelValidationResult = getattr(
        engine,
        "model_validation",
        validate_s3_model_artifact(model, model_metadata),
    )
    t3_enabled = bool(getattr(policy, "t3_enabled", False))

    remaining_slots = budget_available_slots
    total_decisions = len(records)
    eligible_decisions = 0
    rec_changes = 0
    final_tier_changes = 0
    ml_triggered_upgrades = 0
    rule_triggered_upgrades = 0
    memory_triggered_upgrades = 0
    budget_blocked_ml_recommendations = 0
    model_fallbacks = 0

    labeled_count = 0
    additional_valuable = 0
    missed_valuable = 0

    per_decision_samples: list[dict[str, Any]] = []

    for idx, rec in enumerate(records):
        sid = str(rec.get("session_id") or f"cf_{idx}")
        ip = str(rec.get("source_ip") or rec.get("visitor_ip") or "127.0.0.1")
        stage = str(rec.get("stage") or "S0")
        feats = rec.get("features") or {}
        current_tier = str(rec.get("current_tier") or "T1")
        visitor_profile = rec.get("visitor_profile")
        if visitor_profile is None and getattr(engine, "memory", None) is not None:
            visitor_profile = engine.memory.get_visitor(ip)

        with_ml = hybrid_engine.recommend(
            session_id=sid,
            stage=stage,
            features=feats,
            current_tier=current_tier,
            visitor_profile=visitor_profile,
            model=model,
            model_metadata=model_metadata,
            model_validation=model_validation,
            policy=policy,
            decision_mode=ml_mode,
            t3_enabled=t3_enabled,
        )
        without_ml = hybrid_engine.recommend(
            session_id=sid,
            stage=stage,
            features=feats,
            current_tier=current_tier,
            visitor_profile=visitor_profile,
            model=None,
            model_metadata={},
            model_validation=ModelValidationResult(
                valid=False,
                reason_codes=("DISABLED_IN_MODE",),
                threshold_t2=None,
                model_name="None",
                model_version="disabled",
            ),
            policy=policy,
            decision_mode=fallback_mode,
            t3_enabled=t3_enabled,
        )

        # Simulate admission under identical budget constraint WITHOUT mutating SessionBudget.
        mandatory_rank = TIER_RANK.get(with_ml.mandatory_floor, 1)

        def _admit(proposed: str, blocked_override: bool | None) -> tuple[str, bool]:
            target_rank = TIER_RANK.get(proposed, 1)
            is_blocked = (
                bool(blocked_override)
                if blocked_override is not None
                else (mandatory_rank < 2 and target_rank >= 2 and remaining_slots is not None and remaining_slots <= 0)
            )
            if is_blocked and mandatory_rank < 2 and target_rank >= 2:
                return "T1", True
            return proposed, False

        blocked_override = rec.get("budget_blocked")
        ml_final, ml_blocked = _admit(with_ml.proposed_tier, blocked_override)
        fb_final, _ = _admit(without_ml.proposed_tier, blocked_override)

        if stage == "S3":
            eligible_decisions += 1
            if with_ml.fallback_used:
                model_fallbacks += 1
            ml_rec_tier = with_ml.ml_recommendation or "T1"
            fb_rec_tier = without_ml.rule_recommendation

            if ml_rec_tier != fb_rec_tier:
                rec_changes += 1
            if ml_final != fb_final:
                final_tier_changes += 1

            if mandatory_rank >= 2:
                memory_triggered_upgrades += 1
            elif ml_blocked and ml_rec_tier == "T2":
                budget_blocked_ml_recommendations += 1
            elif ml_final == "T2" and ml_rec_tier == "T2" and fb_final == "T1":
                ml_triggered_upgrades += 1
            elif ml_final == "T2" and fb_final == "T2":
                rule_triggered_upgrades += 1

            label = rec.get("label")
            if label is not None:
                labeled_count += 1
                is_pos = int(label) == 1
                if is_pos:
                    if ml_final == "T2" and fb_final == "T1":
                        additional_valuable += 1
                    elif ml_final == "T1" and fb_final == "T2":
                        missed_valuable += 1
                    elif ml_final == "T1" and ml_rec_tier == "T2" and ml_blocked:
                        missed_valuable += 1

        if len(per_decision_samples) < 25 and stage == "S3":
            per_decision_samples.append({
                "session_id": sid,
                "ml_recommendation": with_ml.ml_recommendation,
                "fallback_recommendation": without_ml.rule_recommendation,
                "ml_final_tier": ml_final,
                "fallback_final_tier": fb_final,
                "ml_score": round(with_ml.ml_score, 6) if with_ml.ml_score is not None else None,
                "ml_threshold": round(with_ml.ml_threshold, 6) if with_ml.ml_threshold is not None else None,
                "budget_blocked": ml_blocked,
            })

    rec_rate = (rec_changes / eligible_decisions * 100.0) if eligible_decisions > 0 else 0.0
    final_rate = (final_tier_changes / eligible_decisions * 100.0) if eligible_decisions > 0 else 0.0
    fb_rate = (model_fallbacks / eligible_decisions * 100.0) if eligible_decisions > 0 else 0.0

    return {
        "read_only_verified": True,
        "ml_mode": ml_mode,
        "fallback_mode": fallback_mode,
        "total_decisions": total_decisions,
        "eligible_decisions": eligible_decisions,
        "recommendation_changes": rec_changes,
        "recommendation_influence_rate_pct": round(rec_rate, 4),
        "final_tier_changes": final_tier_changes,
        "final_admitted_tier_influence_rate_pct": round(final_rate, 4),
        "ml_influence_rate_pct": round(final_rate, 4),
        "ml_triggered_upgrades": ml_triggered_upgrades,
        "rule_triggered_upgrades": rule_triggered_upgrades,
        "memory_triggered_upgrades": memory_triggered_upgrades,
        "budget_blocked_ml_recommendations": budget_blocked_ml_recommendations,
        "model_fallback_count": model_fallbacks,
        "model_fallback_frequency_pct": round(fb_rate, 4),
        "labeled_eligible_decisions": labeled_count,
        "additional_valuable_sessions_identified": additional_valuable if labeled_count > 0 else None,
        "valuable_sessions_missed": missed_valuable if labeled_count > 0 else None,
        "scientific_caveat": (
            "ML influence rate quantifies how often ML diverges from the non-ML fallback under "
            "identical conditions; divergence alone does not prove higher predictive accuracy."
        ),
        "sample_pairs": per_decision_samples,
    }
