"""Tests for read-only paired counterfactual ML influence measurement."""
from __future__ import annotations

from pathlib import Path
import sqlite3

from analysis.ml_influence import measure_counterfactual_influence
from gatekeeper.decision_api import DecisionEngine


def test_counterfactual_influence_is_strictly_read_only(tmp_path: Path) -> None:
    db_path = tmp_path / "cf_readonly.db"
    engine = DecisionEngine(db_path=db_path, decision_mode="HYBRID", salt=b"cf-salt")
    for i in range(9):
        engine.decide(f"seed_{i}", source_ip=f"198.51.1.{i + 1}", stage="S1", provenance="SYNTHETIC")
    engine.record_session("198.51.1.250", tier_served="T2")

    with sqlite3.connect(db_path) as conn:
        before_decisions = conn.execute("SELECT count(*) FROM decision_log").fetchone()[0]
        before_budget = conn.execute("SELECT count(*), sum(tier >= 2) FROM session_budget").fetchone()
        before_visitors = conn.execute("SELECT count(*), sum(n_sessions) FROM visitors").fetchone()

    samples = [
        # S3 high-ML without PTY -> ML recommends T2 while S3 rule fallback recommends T1!
        {
            "session_id": "cf_1",
            "source_ip": "198.51.2.1",
            "stage": "S3",
            "current_tier": "T1",
            "features": {
                "cnt_session_connect": 1, "cnt_client_version": 0, "cnt_client_kex": 1,
                "cnt_client_fingerprint": 0, "cnt_login_failed": 0, "cnt_login_success": 1,
                "cnt_client_size": 0, "cnt_client_var": 0, "cnt_session_params": 10,
                "has_pty": 0,
            },
            "label": 1,
        },
        # S3 low-ML WITH PTY -> ML recommends T1 while S3 rule fallback (R2) recommends T2!
        {
            "session_id": "cf_2",
            "source_ip": "198.51.2.2",
            "stage": "S3",
            "current_tier": "T1",
            "features": {
                "cnt_session_connect": 1, "cnt_client_version": 1, "cnt_client_kex": 1,
                "cnt_client_fingerprint": 1, "cnt_login_failed": 0, "cnt_login_success": 1,
                "cnt_client_size": 1, "cnt_client_var": 0, "cnt_session_params": 1,
                "has_pty": 1,
            },
            "label": 0,
        },
        # Returning visitor floor T2 -> memory overrides both.
        {
            "session_id": "cf_3",
            "source_ip": "198.51.1.250",
            "stage": "S3",
            "current_tier": "T1",
            "features": {"cnt_client_version": 1, "cnt_login_success": 1},
            "label": 1,
        },
        # Unsupported stage S2 -> not eligible for S3 ML.
        {
            "session_id": "cf_4",
            "source_ip": "198.51.2.4",
            "stage": "S2",
            "current_tier": "T1",
            "features": {"cnt_login_success": 1},
            "label": 0,
        },
    ]

    result = measure_counterfactual_influence(
        engine=engine,
        records=samples,
        budget_available_slots=1,
    )

    with sqlite3.connect(db_path) as conn:
        after_decisions = conn.execute("SELECT count(*) FROM decision_log").fetchone()[0]
        after_budget = conn.execute("SELECT count(*), sum(tier >= 2) FROM session_budget").fetchone()
        after_visitors = conn.execute("SELECT count(*), sum(n_sessions) FROM visitors").fetchone()

    assert after_decisions == before_decisions
    assert after_budget == before_budget
    assert after_visitors == before_visitors

    assert result["total_decisions"] == 4
    assert result["eligible_decisions"] == 3
    # cf_1 (ML=T2 vs rule=T1), cf_2 (ML=T1 vs rule=T2) both diverge in recommendations; cf_3 also diverges in rec before memory floor
    assert result["recommendation_changes"] >= 2
    assert result["final_tier_changes"] == 2
    assert abs(result["final_admitted_tier_influence_rate_pct"] - (2 / 3 * 100.0)) < 1e-4
    assert result["ml_triggered_upgrades"] == 1
    assert result["memory_triggered_upgrades"] == 1
    assert result["additional_valuable_sessions_identified"] == 1
    assert result["valuable_sessions_missed"] == 0
    assert result["read_only_verified"] is True


def test_counterfactual_budget_blocked_ml_accounting(tmp_path: Path) -> None:
    engine = DecisionEngine(db_path=tmp_path / "cf_blocked.db", decision_mode="HYBRID")
    records = [
        {
            "session_id": "blk_1",
            "source_ip": "198.51.3.1",
            "stage": "S3",
            "current_tier": "T1",
            "features": {
                "cnt_session_connect": 1, "cnt_client_version": 0, "cnt_client_kex": 1,
                "cnt_client_fingerprint": 0, "cnt_login_failed": 0, "cnt_login_success": 1,
                "cnt_client_size": 0, "cnt_client_var": 0, "cnt_session_params": 10,
                "has_pty": 0,
            },
            "label": 1,
        }
    ]
    result = measure_counterfactual_influence(engine=engine, records=records, budget_available_slots=0)
    assert result["budget_blocked_ml_recommendations"] == 1
    assert result["final_tier_changes"] == 0
    assert result["valuable_sessions_missed"] == 1
