"""Exercise the public API against the persisted SQLite column types."""
import sqlite3
from dashboard.app import DashboardServer, api_response


def test_timelines_and_summary(tmp_path):
    path = tmp_path / "decision.sqlite"
    server = DashboardServer(db_path=path)
    summary = "/api/decisions/summary"
    assert api_response(server, summary)[1]["data"] is None
    assert api_response(server, "/api/sessions", include_summary=True)[1]["summary"] is None
    assert not path.exists()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE decision_log(id INTEGER, session_id, visitor_id, stage, tier_decided, score, score_source, latency_ms, timestamp, provenance, policy_profile)")
        db.executemany("INSERT INTO decision_log VALUES (?, 'private-session','private-visitor', ?, ?, 0.5, 'ml_model_s3', ?, '2026-01-01T12:00:00', 'LAB', 'LAB_DEMO')",
                       [(2,'S3','T2',3), (1,'S1','T1',None), (3,'S4','T2',1)])
    data = api_response(server, summary)[1]
    assert data["demo_label"] == "LAB_DEMO_NOT_ML"
    assert data["data"]["total_sessions"] == 1
    assert data["data"]["latency_ms"] == dict(min=1, median=2, p95=3, max=3)
    assert data["data"]["counts"]["tier"] == {"T1":1, "T2":2}
    sessions = api_response(server, "/api/sessions")[1]
    snapshot = api_response(server, "/api/sessions", include_summary=True)[1]
    assert snapshot.pop("summary") == data["data"]
    assert snapshot == sessions
    assert "private-" not in str(sessions)
    sid = sessions["sessions"][0]["session_id"]
    rows = api_response(server, "/api/session/" + sid)[1]["data"]["decisions"]
    assert [r["stage"] for r in rows] == ["S1","S3","S4"]
    assert rows[0]["latency_ms"] is None
    assert api_response(server, "/api/session/private-session")[0] == 404


def test_masked_identifier_privacy():
    from dashboard.decision_views import masked
    # 1. Default unsalted SHA-256: deterministic and 24 chars
    m1 = masked("test-session", "ses_")
    assert m1.startswith("ses_") and len(m1) == 28
    assert m1 == masked("test-session", "ses_")
    
    # 2. Keyed HMAC produces different pseudonyms when salt is supplied
    m_keyed1 = masked("test-session", "ses_", salt=b"secret-salt-1")
    m_keyed2 = masked("test-session", "ses_", salt=b"secret-salt-2")
    assert m_keyed1.startswith("ses_") and len(m_keyed1) == 28
    assert m_keyed1 != m1
    assert m_keyed1 != m_keyed2
    # Deterministic with same salt
    assert m_keyed1 == masked("test-session", "ses_", salt=b"secret-salt-1")


def test_bounded_window_keeps_totals_and_historical_detail(tmp_path, monkeypatch):
    from dashboard import app, decision_views
    from gatekeeper.decision_api import DecisionEngine

    monkeypatch.setattr(app, "MAX_DECISIONS", 2)
    path = tmp_path / "window.db"
    engine = DecisionEngine(path)
    for name in ("old", "middle", "latest"):
        engine.decide(name, stage="S1", provenance="SYNTHETIC")
    server = DashboardServer(db_path=path)
    recent = server.get_sessions_data(include_summary=True)
    assert recent["recent_decision_limit"] == recent["summary"]["total_sessions"] == 2
    assert server.get_decisions_data(limit=100)["count"] == 2
    key = decision_views.masked("old", "ses_")
    assert api_response(server, "/api/session/" + key)[0] == 200
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA index_info(idx_decision_latency)").fetchone()[2] == "latency_ms"
        db.execute("UPDATE decision_log SET latency_ms=id")
    stats = server.get_stats_data()["sensor"]
    assert stats["total_decisions"] == 3
    assert stats["p95_latency_ms"] == 3
