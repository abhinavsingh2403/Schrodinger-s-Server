"""Sprint 7 tests for prospective S3 collection, outcome integrity, export, and validation."""

from __future__ import annotations

import http.server
import json
import sqlite3
import threading
import urllib.error
from pathlib import Path

import pytest

from analysis.prospective_s3_pipeline import (
    PROSPECTIVE_DATASET_SCHEMA_VERSION,
    export_prospective_dataset,
    main as pipeline_main,
    validate_prospective_collection,
)
from gatekeeper.decision_api import DecisionEngine, GatekeeperClient, GatekeeperHTTPHandler
from sensor.run_sensor import LifecycleBridge


def _send_session(
    bridge: LifecycleBridge,
    sid: str,
    src_ip: str,
    *,
    events: list[dict],
) -> None:
    for ev in events:
        bridge.event({"session": sid, "src_ip": src_ip, **ev})


def test_full_prospective_lifecycle_distinct_commands_transfer_and_http_immutability(tmp_path: Path) -> None:
    """Full lifecycle over HTTP preserves immutable snapshots and derives genuine post-S3 outcomes."""
    db_path = tmp_path / "prospective_http.db"
    engine = DecisionEngine(db_path=db_path, salt=b"sprint7-salt")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GatekeeperHTTPHandler)
    server.decision_engine = engine  # type: ignore[attr-defined]
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        client = GatekeeperClient(base_url=f"http://127.0.0.1:{port}", timeout=2.0)
        bridge = LifecycleBridge(client=client, provenance="LAB")

        # 1. Primary snapshot + 5 distinct post-S3 commands + transfer -> POSITIVE (1).
        _send_session(
            bridge,
            "s-pos-cmds",
            "203.0.113.10",
            events=[
                {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T10:00:00Z"},
                {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-OpenSSH_8.9", "timestamp": "2026-12-09T10:00:01Z"},
                {"eventid": "cowrie.client.kex", "seq": 3, "kexAlgs": ["curve25519-sha256"], "timestamp": "2026-12-09T10:00:02Z"},
                {"eventid": "cowrie.login.success", "seq": 4, "username": "root", "timestamp": "2026-12-09T10:00:03Z"},
                {"eventid": "cowrie.client.size", "seq": 5, "width": 80, "height": 24, "timestamp": "2026-12-09T10:00:04Z"},
                {"eventid": "cowrie.session.params", "seq": 6, "channel": "session", "timestamp": "2026-12-09T10:00:05Z"},
            ],
        )
        snap_before = engine.get_s3_snapshot("s-pos-cmds", include_outcome=False)
        assert snap_before is not None

        _send_session(
            bridge,
            "s-pos-cmds",
            "203.0.113.10",
            events=[
                {"eventid": "cowrie.command.input", "seq": 7, "input": "id", "timestamp": "2026-12-09T10:00:06Z"},
                {"eventid": "cowrie.command.input", "seq": 8, "input": "uname -a", "timestamp": "2026-12-09T10:00:07Z"},
                {"eventid": "cowrie.command.input", "seq": 9, "input": "whoami", "timestamp": "2026-12-09T10:00:08Z"},
                {"eventid": "cowrie.command.input", "seq": 10, "input": "cat /etc/os-release", "timestamp": "2026-12-09T10:00:09Z"},
                {"eventid": "cowrie.command.input", "seq": 11, "input": "ls -la /tmp", "timestamp": "2026-12-09T10:00:10Z"},
                {"eventid": "cowrie.session.file_download", "seq": 12, "url": "http://bad/x", "timestamp": "2026-12-09T10:00:11Z"},
                {"eventid": "cowrie.session.closed", "seq": 13, "timestamp": "2026-12-09T10:00:12Z"},
            ],
        )

        # 2. Fallback snapshot + same command repeated 6 times -> NEGATIVE (0), NOT inflated to positive!
        _send_session(
            bridge,
            "s-neg-rep",
            "203.0.113.11",
            events=[
                {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T10:01:00Z"},
                {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-09T10:01:01Z"},
                {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-09T10:01:02Z"},
                {"eventid": "cowrie.client.size", "seq": 4, "width": 100, "height": 30, "timestamp": "2026-12-09T10:01:03Z"},
                {"eventid": "cowrie.command.input", "seq": 5, "input": "id", "timestamp": "2026-12-09T10:01:04Z"},
                {"eventid": "cowrie.command.input", "seq": 6, "input": "id", "timestamp": "2026-12-09T10:01:05Z"},
                {"eventid": "cowrie.command.input", "seq": 7, "input": "id", "timestamp": "2026-12-09T10:01:06Z"},
                {"eventid": "cowrie.command.input", "seq": 8, "input": "id", "timestamp": "2026-12-09T10:01:07Z"},
                {"eventid": "cowrie.command.input", "seq": 9, "input": "id", "timestamp": "2026-12-09T10:01:08Z"},
                {"eventid": "cowrie.command.input", "seq": 10, "input": "id", "timestamp": "2026-12-09T10:01:09Z"},
                {"eventid": "cowrie.session.closed", "seq": 11, "timestamp": "2026-12-09T10:01:10Z"},
            ],
        )
    except urllib.error.URLError as exc:
        if "10013" in str(exc) or "forbidden by its access permissions" in str(exc):
            pytest.skip(f"Ephemeral HTTP loopback restricted: {exc}")
        raise
    finally:
        server.shutdown()
        server.server_close()
        th.join()

    snap_after = engine.get_s3_snapshot("s-pos-cmds", include_outcome=True)
    assert snap_after is not None
    assert snap_after["features"] == snap_before["features"]
    assert snap_after["decision_timestamp"] == snap_before["decision_timestamp"]
    assert snap_after["outcome"]["outcome_status"] == "POSITIVE"
    assert snap_after["outcome"]["value_label"] == 1
    assert snap_after["outcome"]["distinct_cmd_count"] == 5
    assert snap_after["outcome"]["has_transfer"] == 1
    assert snap_after["outcome"]["observation_complete"] == 1

    neg_snap = engine.get_s3_snapshot("s-neg-rep", include_outcome=True)
    assert neg_snap is not None
    assert neg_snap["boundary_event"] == "cowrie.client.size"
    assert neg_snap["outcome"]["distinct_cmd_count"] == 1
    assert neg_snap["outcome"]["cmd_count"] == 6
    assert neg_snap["outcome"]["outcome_status"] == "NEGATIVE"
    assert neg_snap["outcome"]["value_label"] == 0


def test_duplicate_events_interrupted_and_incomplete_outcomes(tmp_path: Path) -> None:
    """Duplicate events do not inflate counts; interrupted and unclosed sessions remain INCOMPLETE."""
    db_path = tmp_path / "dups_interrupted.db"
    engine = DecisionEngine(db_path=db_path, salt=b"sprint7-dups")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    # 1. Session with duplicate post-S3 events and duplicate close.
    dup_events = [
        {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T11:00:00Z"},
        {"eventid": "cowrie.login.success", "seq": 2, "username": "root", "timestamp": "2026-12-09T11:00:01Z"},
        {"eventid": "cowrie.session.params", "seq": 3, "channel": "session", "timestamp": "2026-12-09T11:00:02Z"},
        # Duplicate session.params replay at higher seq
        {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-09T11:00:02Z"},
        {"eventid": "cowrie.command.input", "seq": 5, "input": "ls", "timestamp": "2026-12-09T11:00:03Z"},
        # Exact duplicate delivery of seq=5
        {"eventid": "cowrie.command.input", "seq": 5, "input": "ls", "timestamp": "2026-12-09T11:00:03Z"},
        # Exact signature duplicate without advancing distinct payload/timestamp
        {"eventid": "cowrie.command.input", "input": "ls", "timestamp": "2026-12-09T11:00:03Z"},
        {"eventid": "cowrie.session.closed", "seq": 6, "timestamp": "2026-12-09T11:00:04Z"},
    ]
    _send_session(bridge, "s-dup-1", "203.0.113.20", events=dup_events)
    # Direct duplicate final close delivery must not inflate cmd_count or erase anything.
    dup_out = engine.record_s3_outcome(
        session_id="s-dup-1",
        source_ip="203.0.113.20",
        value_label=0,
        cmd_count=99,
        outcome_source="session_closed",
        outcome_event_seq=6,
        provenance="LAB",
    )
    assert dup_out["cmd_count"] == 1
    assert dup_out["distinct_cmd_count"] == 1
    assert dup_out["duplicate_events_ignored"] >= 2

    # 2. Prematurely interrupted session (reason='timeout') with 1 cmd must NOT become value_label=0.
    _send_session(
        bridge,
        "s-interrupted",
        "203.0.113.21",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T11:01:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "username": "root", "timestamp": "2026-12-09T11:01:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T11:01:02Z"},
            {"eventid": "cowrie.command.input", "seq": 4, "input": "uname", "timestamp": "2026-12-09T11:01:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "reason": "timeout", "timestamp": "2026-12-09T11:01:04Z"},
        ],
    )
    int_out = engine.get_s3_outcome("s-interrupted")
    assert int_out is not None
    assert int_out["outcome_status"] == "INCOMPLETE"
    assert int_out["value_label"] is None
    assert int_out["interrupted"] == 1
    assert int_out["observation_complete"] == 0

    # 3. Unclosed session after S3 + 1 incremental command -> INCOMPLETE, value_label=None.
    _send_session(
        bridge,
        "s-unclosed-cmd",
        "203.0.113.22",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T11:02:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T11:02:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T11:02:02Z"},
            {"eventid": "cowrie.command.input", "seq": 4, "input": "pwd", "timestamp": "2026-12-09T11:02:03Z"},
        ],
    )
    inc_out = engine.get_s3_outcome("s-unclosed-cmd")
    assert inc_out is not None
    assert inc_out["outcome_status"] == "INCOMPLETE"
    assert inc_out["value_label"] is None
    assert inc_out["observation_complete"] == 0

    # 4. Unclosed session with S3 snapshot and zero subsequent events -> missing outcome record.
    _send_session(
        bridge,
        "s-missing-out",
        "203.0.113.23",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T11:03:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T11:03:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T11:03:02Z"},
        ],
    )
    assert engine.get_s3_outcome("s-missing-out") is None

    rep = validate_prospective_collection(db_path)
    assert rep["passed"] is True
    assert rep["snapshots_total"] == 4
    assert rep["eligible_for_evaluation"] == 1
    assert rep["duplicate_handling"]["sessions_with_repeated_s3_decisions"] == 1
    assert rep["duplicate_handling"]["duplicate_outcome_events_ignored"] >= 2
    assert rep["outcomes"]["missing_outcome_records"] == 1
    assert rep["outcomes"]["interrupted_sessions"] == 1
    assert rep["outcomes"]["status_counts"]["INCOMPLETE"] == 2


def test_deterministic_export_validation_filtering_and_privacy(tmp_path: Path) -> None:
    """Export includes only eligible prospective rows, protects privacy, and is reproducible."""
    db_path = tmp_path / "export_test.db"
    engine = DecisionEngine(db_path=db_path, salt=b"sprint7-export")
    lab_bridge = LifecycleBridge(client=engine, provenance="LAB")
    syn_bridge = LifecycleBridge(client=engine, provenance="SYNTHETIC")

    # Eligible primary positive (transfer)
    _send_session(
        lab_bridge,
        "lab-prim-1",
        "203.0.113.50",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T12:00:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T12:00:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T12:00:02Z"},
            {"eventid": "cowrie.direct-tcpip.request", "seq": 4, "timestamp": "2026-12-09T12:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-09T12:00:04Z"},
        ],
    )
    # Eligible fallback negative (client.var -> clean close)
    _send_session(
        lab_bridge,
        "lab-fb-2",
        "203.0.113.51",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T12:01:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T12:01:01Z"},
            {"eventid": "cowrie.client.var", "seq": 3, "timestamp": "2026-12-09T12:01:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-09T12:01:03Z"},
        ],
    )
    # Ineligible: command before S3 boundary (MISSING_S3_BOUNDARY)
    _send_session(
        lab_bridge,
        "lab-cmd-early",
        "203.0.113.52",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T12:02:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T12:02:01Z"},
            {"eventid": "cowrie.command.input", "seq": 3, "input": "id", "timestamp": "2026-12-09T12:02:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-09T12:02:03Z"},
        ],
    )
    # Ineligible: ORDERING_UNVERIFIED (regressive seq)
    _send_session(
        lab_bridge,
        "lab-unverified",
        "203.0.113.53",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 5, "timestamp": "2026-12-09T12:03:00Z"},
            {"eventid": "cowrie.login.success", "seq": 1, "timestamp": "2026-12-09T12:03:01Z"},
            {"eventid": "cowrie.session.params", "seq": 2, "timestamp": "2026-12-09T12:03:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 3, "timestamp": "2026-12-09T12:03:03Z"},
        ],
    )
    # Ineligible: SYNTHETIC provenance must never enter prospective evaluation export
    _send_session(
        syn_bridge,
        "syn-excluded",
        "203.0.113.54",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T12:04:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T12:04:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T12:04:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-09T12:04:03Z"},
        ],
    )

    out_a = tmp_path / "exp_a"
    out_b = tmp_path / "exp_b"
    man_a = export_prospective_dataset(db_path, out_a)
    man_b = export_prospective_dataset(db_path, out_b)

    assert man_a["schema_version"] == PROSPECTIVE_DATASET_SCHEMA_VERSION
    assert man_a["dataset_sha256"] == man_b["dataset_sha256"]
    assert man_a["eligible_rows"] == 2
    assert man_a["excluded_snapshot_rows"] == 2  # unverified + synthetic
    assert man_a["label_distribution"] == {"positive": 1, "negative": 1}
    assert man_a["boundary_kind_distribution"] == {"FALLBACK": 1, "PRIMARY": 1}
    assert man_a["validation"]["missing_boundary_count"] == 1
    assert man_a["validation"]["missing_boundary_reasons"] == {"command_before_s3_boundary": 1}
    assert man_a["validation"]["ordering_unverified_count"] == 1

    exported_text = (out_a / "prospective_s3_dataset.jsonl").read_text(encoding="utf-8")
    for raw in ("203.0.113.", "lab-prim-1", "lab-fb-2", "cnt_direct_tcpip_request", "cnt_file_download"):
        assert raw not in exported_text

    # CLI validate & export work end-to-end and refuse SYNTHETIC or historical exp0 directory.
    assert pipeline_main(["export", "--db", str(db_path), "--output-dir", str(tmp_path / "exp_cli")]) == 0
    assert pipeline_main(["validate", "--db", str(db_path), "--dataset", str(out_a / "prospective_s3_dataset.jsonl")]) == 0

    with pytest.raises(ValueError, match="SYNTHETIC"):
        export_prospective_dataset(db_path, tmp_path / "exp_syn", allowed_provenances=("SYNTHETIC",))

    exp0_dir = Path(__file__).resolve().parent.parent / "results" / "exp0"
    with pytest.raises(ValueError, match="historical"):
        export_prospective_dataset(db_path, exp0_dir)


def test_validation_detects_corrupt_timestamps_and_migrates_legacy_db(tmp_path: Path) -> None:
    """Validation catches inconsistent timestamps; DecisionEngine safely migrates pre-Sprint-7 schema."""
    legacy_db = tmp_path / "legacy_s6.db"
    # Create an older Sprint-6-style DB missing Sprint 7 outcome columns.
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            """
            CREATE TABLE s3_decision_snapshots (
                snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL UNIQUE,
                visitor_id TEXT NOT NULL,
                stage TEXT NOT NULL CHECK(stage = 'S3'),
                snapshot_version TEXT NOT NULL,
                event_seq INTEGER,
                boundary_event TEXT NOT NULL,
                ordering_guarantee TEXT NOT NULL,
                decision_timestamp TEXT NOT NULL,
                selected_tier TEXT NOT NULL,
                score REAL NOT NULL,
                score_source TEXT NOT NULL,
                threshold_applied REAL NOT NULL,
                decision_reason TEXT NOT NULL,
                policy_profile TEXT NOT NULL,
                provenance TEXT NOT NULL,
                features_json TEXT NOT NULL,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE s3_session_outcomes (
                session_key TEXT PRIMARY KEY,
                visitor_id TEXT NOT NULL,
                value_label INTEGER,
                tier_served TEXT NOT NULL,
                cmd_count INTEGER,
                has_transfer INTEGER,
                has_tcpip INTEGER,
                outcome_source TEXT NOT NULL,
                s3_snapshot_status TEXT NOT NULL DEFAULT 'UNSET',
                missing_reason TEXT,
                recorded_at_utc TEXT NOT NULL
            )
            """
        )

    # Opening DecisionEngine runs safe additive ALTER TABLE migration.
    engine = DecisionEngine(db_path=legacy_db, salt=b"mig-salt")
    engine.decide(
        session_id="mig-sess-1",
        source_ip="203.0.113.80",
        stage="S3",
        features={"cnt_session_connect": 1, "cnt_login_success": 1, "cnt_session_params": 1},
        provenance="LAB",
        event_seq=4,
        boundary_event="cowrie.session.params",
        ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
    )
    engine.record_s3_outcome(
        session_id="mig-sess-1",
        source_ip="203.0.113.80",
        value_label=0,
        cmd_count=2,
        distinct_cmd_count=2,
        outcome_source="session_closed",
        provenance="LAB",
        outcome_event_seq=7,
    )
    manifest = export_prospective_dataset(legacy_db, tmp_path / "mig_export")
    assert manifest["eligible_rows"] == 1

    # Corrupt DB timestamp (closed_at_utc earlier than decision_timestamp) must fail validation.
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            "UPDATE s3_session_outcomes SET closed_at_utc = '2020-01-01T00:00:00Z'"
        )
    bad_report = validate_prospective_collection(legacy_db)
    assert bad_report["passed"] is False
    assert any("closed_at_utc precedes decision_timestamp" in err for err in bad_report["errors"])

    # Re-opening migrated DB and fresh DB must be cleanly idempotent.
    DecisionEngine(db_path=legacy_db, salt=b"mig-salt")
    fresh_engine = DecisionEngine(db_path=tmp_path / "fresh.db", salt=b"mig-salt")
    fresh_engine.record_s3_outcome(
        session_id="unk-sess",
        source_ip="203.0.113.81",
        outcome_source="manual_review",
        observation_complete=0,
        outcome_status="UNKNOWN",
        provenance="LAB",
    )
    assert fresh_engine.get_s3_outcome("unk-sess")["outcome_status"] == "UNKNOWN"


def test_distinct_same_second_events_and_post_close_out_of_order_protection(tmp_path: Path) -> None:
    """Advancing seq or distinct ports in the same second stay counted; delayed post-close updates cannot overwrite terminal state."""
    db_path = tmp_path / "same_sec_ooo.db"
    engine = DecisionEngine(db_path=db_path, salt=b"ooo-salt")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    _send_session(
        bridge,
        "s-same-sec",
        "203.0.113.90",
        events=[
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-09T14:00:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-09T14:00:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-09T14:00:02Z"},
            # Two genuinely distinct sequenced commands sharing identical wall-clock timestamp
            {"eventid": "cowrie.command.input", "seq": 4, "input": "ls", "timestamp": "2026-12-09T14:00:03Z"},
            {"eventid": "cowrie.command.input", "seq": 5, "input": "ls", "timestamp": "2026-12-09T14:00:03Z"},
            # Two distinct unsequenced tunnels on different ports in same second
            {"eventid": "cowrie.direct-tcpip.request", "dst_ip": "10.0.0.5", "dst_port": 80, "timestamp": "2026-12-09T14:00:04Z"},
            {"eventid": "cowrie.direct-tcpip.request", "dst_ip": "10.0.0.5", "dst_port": 443, "timestamp": "2026-12-09T14:00:04Z"},
            {"eventid": "cowrie.session.closed", "seq": 8, "timestamp": "2026-12-09T14:00:05Z"},
        ],
    )
    out = engine.get_s3_outcome("s-same-sec")
    assert out is not None
    assert out["cmd_count"] == 2
    assert out["distinct_cmd_count"] == 1
    assert out["has_tcpip"] == 1
    assert out["post_s3_event_count"] == 4
    assert out["duplicate_events_ignored"] == 0
    assert out["outcome_status"] == "POSITIVE"

    # Simulate terminal T2 POSITIVE close on another session, then delayed lower-tier / post-close update.
    engine.decide(
        session_id="s-ooo-final",
        source_ip="203.0.113.91",
        stage="S3",
        features={"cnt_session_connect": 1, "cnt_login_success": 1, "cnt_session_params": 1},
        provenance="LAB",
        event_seq=3,
        boundary_event="cowrie.session.params",
        ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
    )
    engine.record_s3_outcome(
        session_id="s-ooo-final",
        source_ip="203.0.113.91",
        value_label=1,
        tier_served="T2",
        cmd_count=5,
        distinct_cmd_count=5,
        outcome_source="session_closed",
        observation_complete=1,
        outcome_event_seq=10,
        provenance="LAB",
    )
    # Delayed unsequenced post_s3_event attempting to downgrade tier and label must be ignored.
    delayed = engine.record_s3_outcome(
        session_id="s-ooo-final",
        source_ip="203.0.113.91",
        value_label=0,
        tier_served="T1",
        cmd_count=1,
        distinct_cmd_count=1,
        outcome_source="post_s3_event",
        observation_complete=0,
        provenance="LAB",
    )
    assert delayed["tier_served"] == "T2"
    assert delayed["outcome_source"] == "session_closed"
    assert delayed["outcome_status"] == "POSITIVE"
    assert delayed["value_label"] == 1
    assert delayed["cmd_count"] == 5
    assert delayed["duplicate_events_ignored"] == 1
