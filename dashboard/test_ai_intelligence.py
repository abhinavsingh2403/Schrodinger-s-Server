"""Tests for read-only AI Decision Intelligence dashboard API and UI integration."""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import sqlite3

from dashboard.app import DashboardServer, api_response, make_dashboard_handler
from gatekeeper.decision_api import DecisionEngine


def _render(server: DashboardServer, path: str) -> tuple[int, str]:
    cls = make_dashboard_handler(server)
    req = object.__new__(cls)
    req.path = path
    req.wfile = BytesIO()
    codes: list[int] = []
    req.send_response = codes.append
    req.send_header = lambda *_: None
    req.end_headers = lambda: None
    req.do_GET()
    return codes[0], req.wfile.getvalue().decode("utf-8")


def test_ai_intelligence_handles_empty_and_legacy_db_gracefully(tmp_path: Path) -> None:
    missing_db = tmp_path / "missing.db"
    server = DashboardServer(db_path=missing_db, mode="LAB")
    code, payload = api_response(server, "/api/ai-intelligence")
    assert code == 200
    assert payload["status"] == "NO DATA"
    assert payload["kpis"]["active_decision_mode"] == "UNKNOWN"
    assert payload["kpis"]["ml_influence_rate_pct"] is None
    assert payload["decisions"] == []

    # Legacy DB without decision_explanations or decision_mode column
    legacy_db = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            "CREATE TABLE decision_log(id INTEGER PRIMARY KEY, session_id TEXT, visitor_id TEXT, "
            "stage TEXT, score REAL, tier_decided TEXT, latency_ms REAL, timestamp TEXT)"
        )
        conn.execute(
            "INSERT INTO decision_log VALUES(1, 'legacy_raw_sid', 'legacy_vis', 'S2', 0.7, 'T2', 0.4, '2026-01-01T00:00:00Z')"
        )
    server_leg = DashboardServer(db_path=legacy_db, mode="LAB")
    code_leg, pay_leg = api_response(server_leg, "/api/ai-intelligence")
    assert code_leg == 200
    assert pay_leg["status"] == "ok"
    assert pay_leg["source"] == "UNKNOWN"
    assert pay_leg["kpis"]["total_decisions"] == 1
    assert "legacy_raw_sid" not in json.dumps(pay_leg)


def test_ai_intelligence_preserves_masking_provenance_and_explanations(tmp_path: Path) -> None:
    db_path = tmp_path / "hybrid_dash.db"
    engine = DecisionEngine(db_path=db_path, decision_mode="HYBRID", salt=b"dash-salt")
    for i in range(9):
        engine.decide(f"seed_{i}", source_ip=f"198.51.9.{i + 1}", stage="S1", provenance="SYNTHETIC")

    engine.decide(
        session_id="sess_dash_secret_01",
        source_ip="203.0.113.42",
        stage="S3",
        features={
            "cnt_session_connect": 1,
            "cnt_client_version": 0,
            "cnt_client_kex": 1,
            "cnt_client_fingerprint": 0,
            "cnt_login_failed": 0,
            "cnt_login_success": 1,
            "cnt_client_size": 0,
            "cnt_client_var": 0,
            "cnt_session_params": 6,
        },
        provenance="SYNTHETIC",
    )

    server = DashboardServer(db_path=db_path, mode="LAB")
    code, payload = api_response(server, "/api/ai-intelligence")
    assert code == 200
    assert payload["status"] == "ok"
    assert payload["source"] == "SYNTHETIC"
    assert payload["kpis"]["active_decision_mode"] == "HYBRID"
    assert payload["kpis"]["model_availability"] == "AVAILABLE"
    assert payload["kpis"]["ml_triggered_upgrades"] == 1
    assert payload["kpis"]["total_decisions"] == 10

    serialized = json.dumps(payload)
    assert "203.0.113.42" not in serialized
    assert "sess_dash_secret_01" not in serialized

    s3_rows = [d for d in payload["decisions"] if d["stage"] == "S3"]
    assert len(s3_rows) == 1
    row = s3_rows[0]
    assert row["visitor_id"].startswith("vis_")
    assert row["session_id"].startswith("ses_")
    assert row["final_tier"] == "T2"
    assert row["ml_score"] is not None
    assert row["applied_threshold"] is not None
    assert len(row["important_features"]) > 0


def test_dashboard_html_renders_ai_decision_intelligence_section() -> None:
    code, html = _render(DashboardServer(), "/")
    assert code == 200
    assert "AI Decision Intelligence" in html
    for label in (
        "Active Decision Mode",
        "Active ML Model",
        "Model Availability",
        "ML Influence Rate",
        "ML-Triggered Upgrades",
        "Rule-Triggered Upgrades",
        "Budget-Blocked",
        "Average Decision Latency",
        "Model Fallback Count",
        "Budget Utilization",
    ):
        assert label in html
    assert "aiDetailsPanel" in html
