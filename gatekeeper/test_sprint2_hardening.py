"""Regression and integration tests for Sprint 2 Gatekeeper policy, feature aliases, is_exec, and UI labels."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import pytest

from analysis.exp0_rules import PurePythonLogisticRegression
from dashboard.decision_views import SOURCES, public_row
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import (
    SessionFeatureExtractor,
    extract_session_features_from_events,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _seed_budget_capacity(engine: DecisionEngine, n_sessions: int = 19) -> None:
    """Populate baseline T1 sessions so 10% SessionBudget allows T2 admission."""
    for i in range(n_sessions):
        res = engine.decide(
            session_id=f"seed_t1_{i}",
            source_ip=f"198.51.100.{i + 1}",
            stage="S1",
            features={"cnt_session_connect": 1, "cnt_client_version": 1, "cnt_client_kex": 1},
            current_tier="T1",
            provenance="LAB",
        )
        assert res["tier"] == "T1"


def test_default_s3_prevents_bot_escalation_on_unvalidated_model(tmp_path: Path) -> None:
    """Bot-like S3 sessions and empty S3 probes must NOT escalate solely due to model_s3 score >= 0.045197."""
    engine = DecisionEngine(db_path=tmp_path / "default_bot.db", salt=b"sprint2-salt", lab_mode=False)
    _seed_budget_capacity(engine, 19)

    # Captured bot_like S3 feature vector (score=0.045197406 >= 0.045197, has_pty=0, no transfer)
    bot_s3_features = {
        "cnt_session_connect": 1,
        "cnt_client_version": 1,
        "cnt_client_kex": 1,
        "cnt_client_fingerprint": 0,
        "cnt_login_failed": 0,
        "cnt_login_success": 1,
        "cnt_client_size": 0,
        "cnt_client_var": 1,
        "cnt_session_params": 1,
        "has_pty": 0,
        "s3_has_pty": 0,
    }
    dec_bot = engine.decide(
        session_id="sess_bot_s3",
        source_ip="203.0.113.10",
        stage="S3",
        features=bot_s3_features,
        current_tier="T1",
        provenance="LAB",
    )
    assert dec_bot["score_source"] == "ml_model_s3"
    assert dec_bot["tier"] == "T1"
    assert dec_bot["decision_reason"] == "s3_held_t1_uncorroborated_ml"

    # Empty S3 payload (scores 0.154822 >= 0.045197) must also be held at T1
    dec_empty = engine.decide(
        session_id="sess_empty_s3",
        source_ip="203.0.113.11",
        stage="S3",
        features={},
        current_tier="T1",
        provenance="LAB",
    )
    assert dec_empty["tier"] == "T1"
    assert dec_empty["decision_reason"] == "s3_held_t1_uncorroborated_ml"


def test_default_s3_preserves_interactive_and_transfer_escalation(tmp_path: Path) -> None:
    """Interactive PTY and file-transfer/direct-TCPIP sessions retain T2 escalation in DEFAULT mode."""
    engine = DecisionEngine(db_path=tmp_path / "default_int_trf.db", salt=b"sprint2-salt", lab_mode=False)
    _seed_budget_capacity(engine, 25)

    # 1. Interactive session with PTY + HASSH fingerprint (scores 0.045120 < 0.045197 in raw model,
    #    still corroborated via R2 PTY signal)
    int_s3_features = {
        "cnt_session_connect": 1,
        "cnt_client_version": 1,
        "cnt_client_kex": 1,
        "cnt_client_fingerprint": 1,
        "cnt_login_failed": 0,
        "cnt_login_success": 1,
        "cnt_client_size": 1,
        "cnt_client_var": 0,
        "cnt_session_params": 0,
        "s3_has_pty": 1,
        "has_pty": 1,
    }
    dec_int = engine.decide(
        session_id="sess_interactive_s3",
        source_ip="203.0.113.20",
        stage="S3",
        features=int_s3_features,
        current_tier="T1",
        provenance="LAB",
    )
    assert dec_int["tier"] == "T2"
    assert dec_int["decision_reason"] == "s3_ml_corroborated_by_pty"

    # 2. Transfer-like session (non-PTY, file download/direct-tcpip evidence at S4)
    events = [
        {"eventid": "cowrie.session.connect", "src_ip": "203.0.113.21"},
        {"eventid": "cowrie.client.version", "version": "SSH-2.0-OpenSSH_9.2p1"},
        {"eventid": "cowrie.client.kex", "kexAlgs": ["curve25519-sha256"]},
        {"eventid": "cowrie.login.success", "username": "root"},
        {"eventid": "cowrie.session.params", "arch": "linux-x64-lsb"},
        {"eventid": "cowrie.command.input", "input": "wget -q http://127.0.0.1:8000/sample.bin"},
        {"eventid": "cowrie.session.file_download", "url": "http://127.0.0.1:8000/sample.bin"},
    ]
    extractor = SessionFeatureExtractor()
    for ev in events:
        extractor.ingest_event(ev)

    dec_trf_s3 = engine.decide(
        session_id="sess_transfer_s3",
        source_ip="203.0.113.21",
        stage="S3",
        features=extractor.extract_stage_features("S3"),
        current_tier="T1",
        provenance="LAB",
    )
    assert dec_trf_s3["tier"] == "T1"  # Pre-transfer S3 holds T1 without PTY

    dec_trf_s4 = engine.decide(
        session_id="sess_transfer_s3",
        source_ip="203.0.113.21",
        stage="S4",
        features=extractor.extract_stage_features("S4"),
        current_tier=dec_trf_s3["tier"],
        provenance="LAB",
    )
    assert dec_trf_s4["score_source"] == "heuristic_file_transfer"
    assert dec_trf_s4["tier"] == "T2"


def test_lab_mode_behavior_preserved(tmp_path: Path) -> None:
    """LAB mode retains deterministic PTY-on-S3 escalation and keeps non-PTY bots at T1."""
    engine = DecisionEngine(db_path=tmp_path / "lab_keep.db", salt=b"sprint2-salt", lab_mode=True)

    d_bot = engine.decide("lab_bot", "192.0.2.10", stage="S3", features={"has_pty": 0}, provenance="LAB")
    assert d_bot["tier"] == "T1"
    assert d_bot["score_source"] == "lab_pty_mechanism"

    d_int = engine.decide("lab_int", "192.0.2.11", stage="S3", features={"has_pty": 1}, provenance="LAB")
    assert d_int["tier"] == "T2"
    assert d_int["score_source"] == "lab_pty_mechanism"


def test_feature_alias_scale_mismatch_blocked(tmp_path: Path) -> None:
    """Scale-incompatible legacy aliases (s1_ver_len, s1_kex_count, s3_term_width) must not corrupt model_s3 logits."""
    engine = DecisionEngine(db_path=tmp_path / "alias_test.db", salt=b"sprint2-salt", lab_mode=False)

    # Empty features establish zero-counter baseline score
    zero_score, src_zero, _ = engine.score_features("S3", {})
    assert src_zero == "ml_model_s3"

    # Supplying mismatched semantic scales without cnt_* keys must NOT substitute them into cnt_* slots
    mismatched_only = {
        "s1_ver_len": 40,
        "version": "SSH-2.0-OpenSSH_9.2p1",
        "s1_kex_count": 14,
        "kex_algs": 14,
        "s1_has_hassh": 1,
        "hassh": "abcdef",
        "s3_term_width": 80,
        "width": 80,
    }
    score_mismatched, src_mm, _ = engine.score_features("S3", mismatched_only)
    assert src_mm == "ml_model_s3"
    assert abs(score_mismatched - zero_score) < 1e-12

    # Safe scale-compatible aliases (login counts) must still match exact cnt_* values
    canonical = {"cnt_login_success": 1, "cnt_login_failed": 2}
    safe_aliased = {"s2_has_success": 1, "s2_failed_logins": 2}
    s_canon, _, _ = engine.score_features("S3", canonical)
    s_alias, _, _ = engine.score_features("S3", safe_aliased)
    assert abs(s_canon - s_alias) < 1e-12

    # Non-finite values must remain safe and finite
    weird = {"cnt_login_success": float("nan"), "cnt_login_failed": float("inf"), "cnt_client_size": "bad"}
    s_weird, _, _ = engine.score_features("S3", weird)
    assert abs(s_weird - zero_score) < 1e-12


def test_is_exec_extraction_positive_negative_malformed_and_parity() -> None:
    """Verify is_exec only activates on genuine execution evidence, rejects auth/PTY alone, and resists double-counting."""
    # 1. Negative: Auth + PTY + baseline session.params without exec
    non_exec_events = [
        {"eventid": "cowrie.session.connect"},
        {"eventid": "cowrie.client.version", "version": "SSH-2.0-OpenSSH_9.2p1"},
        {"eventid": "cowrie.client.kex", "kexAlgs": ["curve25519-sha256"]},
        {"eventid": "cowrie.login.failed", "username": "root"},
        {"eventid": "cowrie.login.success", "username": "root"},
        {"eventid": "cowrie.client.size", "width": 80, "height": 24},
        {"eventid": "cowrie.session.params", "arch": "linux-x64-lsb"},
    ]
    assert extract_session_features_from_events(non_exec_events, "S3")["s3_is_exec"] == 0

    # 2. Negative / Malformed / Explicit False: empty or invalid command inputs
    malformed_events = [
        {},
        {"eventid": None},
        {"eventid": "cowrie.session.params", "is_exec": "false", "exec": ""},
        {"eventid": "cowrie.command.input", "input": None},
        {"eventid": "cowrie.command.input", "input": "   "},
    ]
    ext_bad = SessionFeatureExtractor()
    for ev in malformed_events:
        ext_bad.ingest_event(ev)
    assert ext_bad.extract_stage_features("S3")["s3_is_exec"] == 0

    # 3. Positive: exec channel via session.params or session.exec
    exec_channel_events = [
        {"eventid": "cowrie.session.connect"},
        {"eventid": "cowrie.login.success", "username": "root"},
        {"eventid": "cowrie.session.params", "channel": "exec", "exec": "uname -a"},
    ]
    assert extract_session_features_from_events(exec_channel_events, "S3")["s3_is_exec"] == 1

    # 4. Positive + no double-counting + offline/live parity
    cmd_stream = [
        {"eventid": "cowrie.session.connect"},
        {"eventid": "cowrie.login.success"},
        {"eventid": "cowrie.command.input", "input": "id"},
        {"eventid": "cowrie.command.success", "input": "id"},
        {"eventid": "cowrie.session.exec", "command": "whoami"},
    ]
    live_ext = SessionFeatureExtractor()
    for ev in cmd_stream:
        live_ext.ingest_event(ev)
    live_s5 = live_ext.extract_stage_features("S5")
    offline_s5 = extract_session_features_from_events(cmd_stream, "S5")
    assert live_s5 == offline_s5
    assert live_s5["s3_is_exec"] == 1
    assert live_s5["s5_cmd_count"] == 1  # command.success did not double-count command.input


def test_model_artifact_unchanged_and_dashboard_label_truthful() -> None:
    """Verify models/model_s3.json integrity and truthful UI model explanation."""
    model_path = PROJECT_ROOT / "models" / "model_s3.json"
    results_model_path = PROJECT_ROOT / "results" / "exp0" / "model_s3.json"
    assert model_path.is_file() and results_model_path.is_file()
    h1 = hashlib.sha256(model_path.read_bytes()).hexdigest()
    h2 = hashlib.sha256(results_model_path.read_bytes()).hexdigest()
    assert h1 == h2 == "7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd"

    model, meta = PurePythonLogisticRegression.load_json(model_path)
    assert meta["model_name"] == "LogisticRegression(C=0.01)"
    assert len(model.weights) == 9

    shell_html = (PROJECT_ROOT / "dashboard" / "templates" / "page_shell.html").read_text(encoding="utf-8")
    assert "Trained Decision Tree Model (Stage S3)" not in shell_html
    assert "Logistic Regression (C=0.01, Stage S3)" in shell_html

    assert "heuristic_file_transfer" in SOURCES
    row = public_row({
        "session_id": "s1",
        "visitor_id": "v1",
        "stage": "S4",
        "score": 0.85,
        "tier": "T2",
        "score_source": "heuristic_file_transfer",
        "latency_ms": 1.2,
        "timestamp": "2026-12-08T10:00:00Z",
    })
    assert row["score_source"] == "heuristic_file_transfer"
