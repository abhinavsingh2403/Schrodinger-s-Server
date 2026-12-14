"""Tests for Gatekeeper decision modes (DEFAULT, RULE_ONLY, ML_ONLY, HYBRID, LAB_DEMO)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import pytest

from gatekeeper.decision_api import DecisionEngine
from gatekeeper.decision_modes import (
    DECISION_MODE_DEFAULT,
    DECISION_MODE_HYBRID,
    DECISION_MODE_ML_ONLY,
    DECISION_MODE_RULE_ONLY,
    VALID_DECISION_MODES,
    resolve_decision_mode,
)


def test_default_mode_is_application_default_and_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DECISION_MODE", raising=False)
    assert resolve_decision_mode() == DECISION_MODE_DEFAULT

    engine = DecisionEngine(db_path=tmp_path / "default.db")
    assert engine.decision_mode == DECISION_MODE_DEFAULT
    assert engine.policy_profile == "DEFAULT"


def test_decision_mode_env_var_selection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for mode in VALID_DECISION_MODES:
        monkeypatch.setenv("DECISION_MODE", mode.lower())
        assert resolve_decision_mode() == mode

    monkeypatch.setenv("DECISION_MODE", "HYBRID")
    engine = DecisionEngine(db_path=tmp_path / "env_hybrid.db")
    assert engine.decision_mode == DECISION_MODE_HYBRID
    assert engine.policy_profile == "DEFAULT"


def test_invalid_decision_mode_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="decision_mode"):
        resolve_decision_mode("UNKNOWN_EXPERIMENTAL")

    monkeypatch.setenv("DECISION_MODE", "BOGUS")
    with pytest.raises(ValueError, match="decision_mode"):
        DecisionEngine(db_path=tmp_path / "bad.db")


def test_lab_demo_preserved_even_with_decision_mode_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DECISION_MODE", "HYBRID")
    engine = DecisionEngine(db_path=tmp_path / "lab.db", lab_mode=True)
    assert engine.policy_profile == "LAB_DEMO"
    assert engine.decision_mode == DECISION_MODE_DEFAULT

    r_s3 = engine.decide("lab_s1", stage="S3", features={"s3_has_pty": 1}, provenance="LAB")
    assert r_s3["tier"] == "T2"
    assert r_s3["score_source"] == "lab_pty_mechanism"
    assert r_s3["model_name"] == "LAB_DEMO_NOT_ML"

    # Explicit conflicting combination must fail fast rather than silently drop LAB_DEMO.
    with pytest.raises(ValueError, match="lab_mode"):
        DecisionEngine(db_path=tmp_path / "conflict.db", lab_mode=True, decision_mode="HYBRID")


def test_rule_only_never_invokes_ml(tmp_path: Path) -> None:
    class ExplodingModel:
        def predict_proba_single(self, row):
            raise AssertionError("RULE_ONLY must never invoke ML model")

    engine = DecisionEngine(
        db_path=tmp_path / "rule_only.db",
        decision_mode=DECISION_MODE_RULE_ONLY,
        model=ExplodingModel(),
    )
    for i in range(10):
        res = engine.decide(
            f"r_{i}",
            source_ip=f"198.51.100.{i + 1}",
            stage="S3",
            features={"has_pty": 1, "cnt_login_success": 1},
            provenance="SYNTHETIC",
        )
        assert res["score_source"] != "ml_model_s3"
        assert res["decision_mode"] == DECISION_MODE_RULE_ONLY
    assert res["tier"] == "T2"


def test_ml_only_handles_unavailable_or_broken_model_safely(tmp_path: Path) -> None:
    missing_model = tmp_path / "does_not_exist.json"
    engine = DecisionEngine(
        db_path=tmp_path / "ml_only_missing.db",
        decision_mode=DECISION_MODE_ML_ONLY,
        model_path=missing_model,
    )
    for i in range(10):
        engine.decide(f"fill_{i}", source_ip=f"198.51.100.{i + 1}", stage="S1", provenance="SYNTHETIC")

    # Even with PTY / chaining ops, ML_ONLY without a valid model stays at T1 and records fallback.
    res_s3 = engine.decide(
        "target_s3",
        source_ip="198.51.100.200",
        stage="S3",
        features={"has_pty": 1, "cnt_login_success": 1},
        provenance="SYNTHETIC",
    )
    assert res_s3["tier"] == "T1"
    assert res_s3["fallback_used"] is True
    assert "MODEL_UNAVAILABLE" in res_s3["reason_codes"]

    # Unsupported stage S2 also does not use R1 login escalation in ML_ONLY.
    res_s2 = engine.decide(
        "target_s2",
        source_ip="198.51.100.201",
        stage="S2",
        features={"cnt_login_success": 1},
        provenance="SYNTHETIC",
    )
    assert res_s2["tier"] == "T1"
    assert "NO_ELIGIBLE_MODEL" in res_s2["reason_codes"]


def test_ml_only_preserves_returning_visitor_floor_even_when_model_missing(tmp_path: Path) -> None:
    engine = DecisionEngine(
        db_path=tmp_path / "ml_only_mem.db",
        decision_mode=DECISION_MODE_ML_ONLY,
        model_path=tmp_path / "missing.json",
    )
    engine.record_session("198.51.100.55", tier_served="T2")
    res = engine.decide("ret_1", source_ip="198.51.100.55", stage="S3", features={}, provenance="SYNTHETIC")
    assert res["tier"] == "T2"
    assert "VISITOR_MEMORY_RETAINED" in res["reason_codes"]
    # Confirm policy_profile CHECK constraint on decision_log stays satisfied.
    with sqlite3.connect(tmp_path / "ml_only_mem.db") as conn:
        prof = conn.execute("SELECT policy_profile FROM decision_log WHERE session_id='ret_1'").fetchone()[0]
    assert prof == "DEFAULT"
