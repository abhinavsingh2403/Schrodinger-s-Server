"""Sprint 9 functional tests for Prospective S3 Collection Health API and dashboard views."""

from __future__ import annotations

import http.server
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from analysis.prospective_s3_pipeline import export_prospective_dataset
from dashboard.app import DashboardServer, api_response, make_dashboard_handler
from gatekeeper.decision_api import DecisionEngine
from sensor.run_sensor import LifecycleBridge


def test_prospective_health_empty_and_nonexistent_db(tmp_path: Path) -> None:
    """Missing, table-less, and initialized empty SQLite DBs report clean NO DATA without errors."""
    missing_db = tmp_path / "does_not_exist.db"
    code, body = api_response(DashboardServer(db_path=missing_db), "/api/prospective/health")
    assert code == 200
    assert body["status"] == "NO DATA"
    assert body["data"] is None
    assert body["summary"]["captured_snapshots"] == 0
    assert body["summary"]["exported_records"] is None

    # Pre-Sprint-6 DB with only decision_log
    legacy_db = tmp_path / "only_decision_log.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            "CREATE TABLE decision_log (id INTEGER PRIMARY KEY, session_id TEXT, visitor_id TEXT, stage TEXT, score REAL, tier_decided TEXT, latency_ms REAL, timestamp TEXT)"
        )
    code_leg, body_leg = api_response(DashboardServer(db_path=legacy_db), "/api/prospective/health")
    assert code_leg == 200
    assert body_leg["status"] == "NO DATA"
    assert body_leg["summary"]["captured_snapshots"] == 0

    # Fresh DecisionEngine DB with empty S3 tables
    empty_db = tmp_path / "fresh_empty.db"
    DecisionEngine(db_path=empty_db, salt=b"dash-s9")
    code_emp, body_emp = api_response(DashboardServer(db_path=empty_db), "/api/prospective/health")
    assert code_emp == 200
    assert body_emp["status"] == "NO DATA"
    assert body_emp["summary"]["captured_snapshots"] == 0


def test_prospective_health_counts_integrity_privacy_and_restart(tmp_path: Path) -> None:
    """Dashboard metrics accurately separate captured, completed, eligible, and exported records across restarts."""
    db_path = tmp_path / "prospective_dash.db"
    engine = DecisionEngine(db_path=db_path, salt=b"sprint9-salt")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    raw_ips = ("198.51.100.11", "198.51.100.12", "198.51.100.13", "198.51.100.14", "198.51.100.15", "198.51.100.16")

    # 1. Eligible primary POSITIVE (5 distinct commands + duplicate command + duplicate session.params)
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "s9-prim-pos", "src_ip": raw_ips[0], "seq": 1, "timestamp": "2026-12-09T15:00:00Z"},
        {"eventid": "cowrie.login.success", "session": "s9-prim-pos", "username": "root", "seq": 2, "timestamp": "2026-12-09T15:00:01Z"},
        {"eventid": "cowrie.session.params", "session": "s9-prim-pos", "channel": "session", "seq": 3, "timestamp": "2026-12-09T15:00:02Z"},
        {"eventid": "cowrie.session.params", "session": "s9-prim-pos", "channel": "session", "seq": 4, "timestamp": "2026-12-09T15:00:02Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "id", "seq": 5, "timestamp": "2026-12-09T15:00:03Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "id", "seq": 5, "timestamp": "2026-12-09T15:00:03Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "uname -a", "seq": 6, "timestamp": "2026-12-09T15:00:04Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "whoami", "seq": 7, "timestamp": "2026-12-09T15:00:05Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "pwd", "seq": 8, "timestamp": "2026-12-09T15:00:06Z"},
        {"eventid": "cowrie.command.input", "session": "s9-prim-pos", "input": "ls -la", "seq": 9, "timestamp": "2026-12-09T15:00:07Z"},
        {"eventid": "cowrie.session.closed", "session": "s9-prim-pos", "seq": 10, "timestamp": "2026-12-09T15:00:08Z"},
    ):
        bridge.event(ev)
    # Also fire a stale duplicate session_closed update directly
    engine.record_s3_outcome(
        session_id="s9-prim-pos",
        source_ip=raw_ips[0],
        value_label=0,
        outcome_source="session_closed",
        outcome_event_seq=10,
        provenance="LAB",
    )

    # 2. Eligible fallback NEGATIVE (cowrie.client.size -> clean close)
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "s9-fb-neg", "src_ip": raw_ips[1], "seq": 1, "timestamp": "2026-12-09T15:01:00Z"},
        {"eventid": "cowrie.login.success", "session": "s9-fb-neg", "username": "root", "seq": 2, "timestamp": "2026-12-09T15:01:01Z"},
        {"eventid": "cowrie.client.size", "session": "s9-fb-neg", "width": 80, "height": 24, "seq": 3, "timestamp": "2026-12-09T15:01:02Z"},
        {"eventid": "cowrie.session.closed", "session": "s9-fb-neg", "seq": 4, "timestamp": "2026-12-09T15:01:03Z"},
    ):
        bridge.event(ev)

    # 3. Completed but UNATTRIBUTED identity (missing src_ip): completed, NOT eligible for export!
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "s9-unattr-1", "seq": 1, "timestamp": "2026-12-09T15:02:00Z"},
        {"eventid": "cowrie.login.success", "session": "s9-unattr-1", "username": "root", "seq": 2, "timestamp": "2026-12-09T15:02:01Z"},
        {"eventid": "cowrie.session.params", "session": "s9-unattr-1", "seq": 3, "timestamp": "2026-12-09T15:02:02Z"},
        {"eventid": "cowrie.session.closed", "session": "s9-unattr-1", "seq": 4, "timestamp": "2026-12-09T15:02:03Z"},
    ):
        bridge.event(ev)

    # 4. Interrupted session (timeout close after 1 cmd -> INCOMPLETE, never NEGATIVE)
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "s9-interrupted", "src_ip": raw_ips[2], "seq": 1},
        {"eventid": "cowrie.login.success", "session": "s9-interrupted", "seq": 2},
        {"eventid": "cowrie.session.params", "session": "s9-interrupted", "seq": 3},
        {"eventid": "cowrie.command.input", "session": "s9-interrupted", "input": "ls", "seq": 4},
        {"eventid": "cowrie.session.closed", "session": "s9-interrupted", "reason": "timeout", "seq": 5},
    ):
        bridge.event(ev)

    # 5. Snapshot with UNKNOWN explicit outcome status (distinct from INCOMPLETE)
    engine.decide(
        session_id="s9-unknown-out",
        source_ip=raw_ips[3],
        stage="S3",
        features={"cnt_session_connect": 1, "cnt_login_success": 1, "cnt_session_params": 1},
        provenance="LAB",
        event_seq=3,
        boundary_event="cowrie.session.params",
        ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
    )
    engine.record_s3_outcome(
        session_id="s9-unknown-out",
        source_ip=raw_ips[3],
        outcome_source="manual_review",
        observation_complete=0,
        outcome_status="UNKNOWN",
        provenance="LAB",
    )

    # 6. Snapshot awaiting any outcome record
    engine.decide(
        session_id="s9-awaiting",
        source_ip=raw_ips[4],
        stage="S3",
        features={"cnt_session_connect": 1, "cnt_login_success": 1, "cnt_client_var": 1},
        provenance="LAB",
        event_seq=3,
        boundary_event="cowrie.client.var",
        ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
    )

    # 7. Missing S3 boundary (command before S3 setup)
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "s9-missing-s3", "src_ip": raw_ips[5], "seq": 1},
        {"eventid": "cowrie.login.success", "session": "s9-missing-s3", "seq": 2},
        {"eventid": "cowrie.command.input", "session": "s9-missing-s3", "input": "whoami", "seq": 3},
        {"eventid": "cowrie.session.closed", "session": "s9-missing-s3", "seq": 4},
    ):
        bridge.event(ev)

    # Simulate Gatekeeper restart with new DecisionEngine instance over the same SQLite DB
    restarted_engine = DecisionEngine(db_path=db_path, salt=b"sprint9-salt")
    snap_before = restarted_engine.get_s3_snapshot("s9-prim-pos")
    assert snap_before is not None

    # Query dashboard BEFORE dataset export: exported_records must remain None (NOT EXPORTED)
    dash_pre = DashboardServer(db_path=db_path, port=0)
    code_pre, resp_pre = api_response(dash_pre, "/api/prospective/health")
    assert code_pre == 200
    assert resp_pre["status"] == "ok"
    d = resp_pre["data"]
    assert d["captured_snapshots"] == 6
    assert d["identity"] == {"attributed": 5, "unattributed": 1}
    assert d["boundaries"]["primary"] == 4
    assert d["boundaries"]["fallback"] == 2
    assert d["boundaries"]["missing_s3"] == 1
    assert d["boundaries"]["missing_reasons"] == {"command_before_s3_boundary": 1}
    assert d["outcomes"]["positive"] == 1
    assert d["outcomes"]["negative"] == 2  # s9-fb-neg and completed unattributed s9-unattr-1
    assert d["outcomes"]["incomplete"] == 1
    assert d["outcomes"]["unknown"] == 1
    assert d["outcomes"]["interrupted"] == 1
    assert d["outcomes"]["awaiting_outcome"] == 1
    assert d["duplicates"]["rejected_duplicate_s3_attempts"] >= 1
    assert d["duplicates"]["rejected_outcome_and_stale_events"] >= 2
    assert d["feature_integrity"]["complete"] == 6
    assert d["feature_integrity"]["post_decision_leakage"] == 0
    assert d["completed_observations"] == 3  # prim-pos, fb-neg, unattr-1
    assert d["eligible_records"] == 2        # excludes unattr-1 cleanly!
    assert d["exported_records"] is None

    # Export dataset and bind manifest path to live HTTP DashboardServer
    export_dir = tmp_path / "prospective_out"
    manifest = export_prospective_dataset(db_path, export_dir)
    assert manifest["eligible_rows"] == 2

    dash_post = DashboardServer(
        db_path=db_path,
        host="127.0.0.1",
        port=0,
        export_manifest_path=export_dir / "prospective_s3_manifest.json",
    )
    handler_cls = make_dashboard_handler(dash_post)
    httpd = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/prospective/health", timeout=2.0) as r:
            assert r.status == 200
            live_payload = json.loads(r.read().decode("utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/lab", timeout=2.0) as r:
            assert r.status == 200
            assert "Prospective S3 Collection Health" in r.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/", timeout=2.0) as r:
            assert r.status == 200
            assert "Prospective S3 Collection Health" in r.read().decode("utf-8")
    except urllib.error.URLError as exc:
        if "10013" in str(exc) or "forbidden by its access permissions" in str(exc):
            pytest.skip(f"Ephemeral HTTP loopback restricted: {exc}")
        raise
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join()

    assert live_payload["data"]["exported_records"] == 2
    assert live_payload["data"]["export_manifest"]["dataset_sha256"] == manifest["dataset_sha256"]

    # Privacy guarantee: zero raw attacker IPs or raw session identifiers anywhere in dashboard JSON
    serialized = json.dumps(live_payload)
    for ip in raw_ips:
        assert ip not in serialized
    for raw_sid in ("s9-prim-pos", "s9-fb-neg", "s9-unattr-1", "s9-interrupted", "s9-unknown-out", "s9-awaiting", "s9-missing-s3"):
        assert raw_sid not in serialized

    # Snapshot immutability preserved across dashboard reads
    snap_after = restarted_engine.get_s3_snapshot("s9-prim-pos")
    assert snap_after == snap_before
