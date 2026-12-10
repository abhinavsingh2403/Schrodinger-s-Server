"""Sprint 16 regression tests: LIVE deployment QA, provenance isolation, client diversity & readiness."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from analysis.prospective_s3_pipeline import (
    PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION,
    export_prospective_dataset,
    prepare_prospective_s3_precmd_dataset,
    validate_prospective_collection,
)
from dashboard.app import DashboardServer, api_response
from dashboard.decision_views import _classify_snapshot_client_family, compute_prospective_health
from gatekeeper.decision_api import DecisionEngine, GatekeeperClient
from infra.live_readiness import audit_live_deployment_readiness, backup_sqlite_database
from sensor.run_sensor import LifecycleBridge, make_parser

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_ORIGINAL_MODEL_SHA256 = "7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd"
EXPECTED_SELECTED_CANDIDATE_SHA256 = "0e31cb2e9122783996f27b3ee6ccaabd5cd9ca60de5ad726492d8bcfe70905c1"


def _send(bridge: LifecycleBridge, sid: str, src_ip: str | None, events: list[dict]) -> None:
    for ev in events:
        payload = {"session": sid, **ev}
        if src_ip is not None and "src_ip" not in payload:
            payload["src_ip"] = src_ip
        bridge.event(payload)


def test_live_deployment_readiness_enforces_strict_isolation_and_salts() -> None:
    # Missing LIVE vars / LAB_DEMO / dev salt must fail cleanly.
    bad_env = {
        "DEPLOYMENT_MODE": "LIVE",
        "GATEKEEPER_PROFILE": "LAB_DEMO",
        "SENSOR_PROVENANCE": "LAB",
        "VISITOR_SALT": "schrodinger-dev-salt-2026",
        "DASHBOARD_MASKING_SALT": "short",
        "LIVE_SSH_BIND_IP": "",
    }
    bad = audit_live_deployment_readiness(bad_env)
    assert bad["passed"] is False
    assert any("GATEKEEPER_PROFILE" in e for e in bad["errors"])
    assert any("SENSOR_PROVENANCE" in e for e in bad["errors"])
    assert any("VISITOR_SALT" in e for e in bad["errors"])
    assert any("LIVE_SSH_BIND_IP" in e for e in bad["errors"])

    good_env = {
        "DEPLOYMENT_MODE": "LIVE",
        "GATEKEEPER_PROFILE": "DEFAULT",
        "SENSOR_PROVENANCE": "LIVE",
        "DASHBOARD_MODE": "LIVE",
        "VISITOR_SALT": "unit-test-live-visitor-salt-9876543210",
        "DASHBOARD_MASKING_SALT": "unit-test-live-dashboard-salt-0123456789",
        "LIVE_SSH_BIND_IP": "127.0.0.1",
        "TRUSTED_PROXIES": "172.16.0.0/12",
    }
    good = audit_live_deployment_readiness(good_env)
    assert good["passed"] is True, good["errors"]


def test_entrypoints_refuse_live_lab_mismatch_and_weak_salt() -> None:
    sensor_proc = subprocess.run(
        [sys.executable, "infra/sensor_entrypoint.py"],
        cwd=str(REPO_ROOT),
        env={**os.environ, "DEPLOYMENT_MODE": "LIVE", "SENSOR_PROVENANCE": "LAB"},
        capture_output=True,
        text=True,
    )
    assert sensor_proc.returncode != 0
    assert "SENSOR_PROVENANCE=LIVE" in sensor_proc.stderr

    gk_proc = subprocess.run(
        [sys.executable, "infra/gatekeeper_entrypoint.py"],
        cwd=str(REPO_ROOT),
        env={**os.environ, "DEPLOYMENT_MODE": "LIVE", "GATEKEEPER_PROFILE": "LAB_DEMO", "VISITOR_SALT": "x" * 32},
        capture_output=True,
        text=True,
    )
    assert gk_proc.returncode != 0
    assert "GATEKEEPER_PROFILE=DEFAULT" in gk_proc.stderr

    gk_salt_proc = subprocess.run(
        [sys.executable, "infra/gatekeeper_entrypoint.py"],
        cwd=str(REPO_ROOT),
        env={**os.environ, "DEPLOYMENT_MODE": "LIVE", "GATEKEEPER_PROFILE": "DEFAULT", "VISITOR_SALT": "schrodinger-dev-salt-2026"},
        capture_output=True,
        text=True,
    )
    assert gk_salt_proc.returncode != 0
    assert "VISITOR_SALT" in gk_salt_proc.stderr

    # Sensor parser supports LIVE opt-in while safely defaulting to LAB on loopback.
    default_args = make_parser().parse_args(["--state-dir", "."])
    assert default_args.provenance == "LAB"
    assert default_args.listen_interface == "127.0.0.1"
    live_args = make_parser().parse_args(["--state-dir", ".", "--provenance", "LIVE"])
    assert live_args.provenance == "LIVE"


def test_collector_fails_safely_when_gatekeeper_unreachable() -> None:
    dead_client = GatekeeperClient(base_url="http://127.0.0.1:9", timeout=0.05)
    bridge = LifecycleBridge(client=dead_client, provenance="LIVE")
    _send(
        bridge,
        "dead-gk-sess",
        "198.51.100.77",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T10:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-OpenSSH_9.0", "timestamp": "2026-12-10T10:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T10:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T10:00:03Z"},
            {"eventid": "cowrie.command.input", "seq": 5, "input": "id", "timestamp": "2026-12-10T10:00:04Z"},
            {"eventid": "cowrie.session.closed", "seq": 6, "timestamp": "2026-12-10T10:00:05Z"},
        ],
    )
    assert "dead-gk-sess" not in bridge.sessions


def test_sqlite_wal_backup_and_client_family_edge_classifications(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_live.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s16-backup-salt-123456")
    bridge = LifecycleBridge(client=engine, provenance="LIVE")
    _send(
        bridge,
        "bkp-1",
        "198.51.100.10",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T11:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-10T11:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T11:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T11:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-10T11:00:04Z"},
        ],
    )
    bkp = backup_sqlite_database(db_path, tmp_path / "backups", tag="unit")
    assert bkp["integrity_check"] == "ok"
    assert len(bkp["sha256"]) == 64
    reloaded = DecisionEngine(db_path=bkp["backup_path"], salt=b"s16-backup-salt-123456")
    assert reloaded.get_s3_snapshot("bkp-1", include_outcome=True)["outcome"]["outcome_status"] == "NEGATIVE"

    # Malformed / missing / legacy fingerprint safeguards
    assert _classify_snapshot_client_family({"s1_is_openssh": 1}) == "UNAVAILABLE_LEGACY"
    assert _classify_snapshot_client_family(
        {"s1_is_openssh": 1, "s1_is_libssh": 1, "s1_is_paramiko": 0, "s1_is_go": 0}
    ) == "AMBIGUOUS_OR_MALFORMED"
    assert _classify_snapshot_client_family(
        {"s1_is_openssh": 0, "s1_is_libssh": 0, "s1_is_paramiko": 0, "s1_is_go": 0, "s1_ver_len": 0}
    ) == "MISSING_VERSION"
    assert _classify_snapshot_client_family(
        {"s1_is_openssh": 0, "s1_is_libssh": 0, "s1_is_paramiko": 0, "s1_is_go": 0, "s1_ver_len": 18}
    ) == "Unknown"


def test_complete_outcomes_provenance_isolation_and_dashboard_telemetry(tmp_path: Path) -> None:
    """Verify all client families, outcome lifecycles, missing IP isolation, and LAB vs LIVE separation."""
    db_path = tmp_path / "lab_live_sep.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s16-sep-salt-123456")
    live_bridge = LifecycleBridge(client=engine, provenance="LIVE")
    lab_bridge = LifecycleBridge(client=engine, provenance="LAB")

    families_events = [
        ("live-openssh", "198.51.100.1", "SSH-2.0-OpenSSH_9.2", True, False),
        ("live-go", "198.51.100.2", "SSH-2.0-Go", False, False),
        ("live-libssh", "198.51.100.3", "SSH-2.0-libssh_0.10.4", False, True),
        ("live-paramiko", "198.51.100.4", "SSH-2.0-paramiko_3.1", False, False),
        ("live-unknown", "198.51.100.5", "SSH-2.0-CustomClient_1.0", False, False),
    ]
    for idx, (sid, ip, ver, fail_auth, use_transfer) in enumerate(families_events):
        evs = [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": f"2026-12-10T12:0{idx}:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": ver, "timestamp": f"2026-12-10T12:0{idx}:01Z"},
            {"eventid": "cowrie.client.kex", "seq": 3, "kexAlgs": ["k1", "k2"], "encCS": ["c1"], "macCS": ["m1"], "compCS": ["none"], "hassh": f"h{idx}", "timestamp": f"2026-12-10T12:0{idx}:02Z"},
        ]
        seq = 4
        if fail_auth:
            evs.append({"eventid": "cowrie.login.failed", "seq": seq, "username": "root", "timestamp": f"2026-12-10T12:0{idx}:03Z"})
            seq += 1
        evs.append({"eventid": "cowrie.login.success", "seq": seq, "username": "root", "timestamp": f"2026-12-10T12:0{idx}:04Z"})
        seq += 1
        evs.append({"eventid": "cowrie.session.params", "seq": seq, "channel": "session", "timestamp": f"2026-12-10T12:0{idx}:05Z"})
        seq += 1
        if use_transfer:
            evs.append({"eventid": "cowrie.session.file_upload", "seq": seq, "outfile": "/tmp/t.bin", "timestamp": f"2026-12-10T12:0{idx}:06Z"})
            seq += 1
        elif sid == "live-openssh":
            evs.append({"eventid": "cowrie.direct-tcpip.request", "seq": seq, "dst_ip": "127.0.0.1", "dst_port": 80, "timestamp": f"2026-12-10T12:0{idx}:06Z"})
            seq += 1
        evs.append({"eventid": "cowrie.session.closed", "seq": seq, "timestamp": f"2026-12-10T12:0{idx}:07Z"})
        _send(live_bridge, sid, ip, evs)

    # Idle timeout / interrupted close + missing boundary in LIVE, plus two unattributed missing-IP sessions.
    _send(
        live_bridge,
        "live-interrupted",
        "198.51.100.6",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-11T01:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-11T01:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-11T01:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-11T01:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "reason": "timeout", "timestamp": "2026-12-11T01:00:04Z"},
        ],
    )
    _send(
        live_bridge,
        "live-missing-s3",
        "198.51.100.7",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-11T02:00:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "username": "root", "timestamp": "2026-12-11T02:00:01Z"},
            {"eventid": "cowrie.command.input", "seq": 3, "input": "id", "timestamp": "2026-12-11T02:00:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-11T02:00:03Z"},
        ],
    )
    _send(
        live_bridge,
        "live-unattr-a",
        None,
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-11T03:00:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "username": "root", "timestamp": "2026-12-11T03:00:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "channel": "session", "timestamp": "2026-12-11T03:00:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-11T03:00:03Z"},
        ],
    )
    _send(
        live_bridge,
        "live-unattr-b",
        "",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-11T03:01:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "username": "root", "timestamp": "2026-12-11T03:01:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "channel": "session", "timestamp": "2026-12-11T03:01:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-11T03:01:03Z"},
        ],
    )

    # Distinct LAB session so LAB vs LIVE separation is verified cleanly.
    _send(
        lab_bridge,
        "lab-control-1",
        "203.0.113.99",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-11T04:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-11T04:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-11T04:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-11T04:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-11T04:00:04Z"},
        ],
    )

    snap_ua = engine.get_s3_snapshot("live-unattr-a")
    snap_ub = engine.get_s3_snapshot("live-unattr-b")
    assert snap_ua["visitor_id"] != snap_ub["visitor_id"]
    assert snap_ua["identity_status"] == "MISSING_SOURCE_IP"
    assert engine.get_s3_outcome("live-missing-s3")["outcome_provenance"] == "LIVE"

    # Export LIVE-only vs combined and verify exact provenance filtering.
    live_man = export_prospective_dataset(
        db_path, tmp_path / "live_only_export", allowed_provenances=("LIVE",), feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION
    )
    assert live_man["eligible_rows"] == 5
    assert live_man["provenance_distribution"] == {"LIVE": 5}
    assert live_man["label_distribution"] == {"positive": 2, "negative": 3}

    prep = prepare_prospective_s3_precmd_dataset(
        db_path, tmp_path / "live_prep", allowed_provenances=("LIVE",), min_evaluation_sessions=500, min_evaluation_positives=50
    )
    dp = prep["dataset_preparation"]
    assert dp["live_eligible_rows"] == 5
    assert dp["live_unique_visitors"] == 5
    assert dp["unique_client_families"] == 5
    assert dp["live_maturity_gate_met"] is False
    assert dp["statistically_adequate_claim_allowed"] is False

    rep = validate_prospective_collection(db_path, allowed_provenances=("LIVE", "LAB"), feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION)
    assert rep["passed"] is True
    assert rep["unique_client_families"] == 5
    assert rep["by_provenance"]["LIVE"]["captured_snapshots"] == 8
    assert rep["by_provenance"]["LIVE"]["eligible_v2"] == 5
    assert rep["by_provenance"]["LAB"]["captured_snapshots"] == 1
    assert rep["by_provenance"]["LAB"]["eligible_v2"] == 1

    dash = DashboardServer(db_path=db_path, port=0)
    code, body = api_response(dash, "/api/prospective/health")
    assert code == 200
    d = body["data"]
    assert d["unique_client_families"] == 5
    assert d["by_provenance"]["LIVE"]["eligible_records_v2"] == 5
    assert d["by_provenance"]["LIVE"]["missing_s3"] == 1
    assert d["by_provenance"]["LAB"]["eligible_records_v2"] == 1
    assert d["readiness"]["live_maturity_gate_met"] is False
    assert d["readiness"]["statistically_adequate_claim_allowed"] is False


def test_single_visitor_concentration_flagged_on_readiness(tmp_path: Path) -> None:
    """500 sessions from 1 visitor must show top_visitor_share=1.0 and keep statistical adequacy False."""
    db_path = tmp_path / "concentrated.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s16-conc-salt-123456")
    bridge = LifecycleBridge(client=engine, provenance="LIVE")
    for i in range(60):
        evs = [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T10:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-10T10:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T10:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T10:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-10T10:00:04Z"},
        ]
        _send(bridge, f"conc-{i}", "198.51.100.250", evs)

    dash = DashboardServer(db_path=db_path, port=0)
    _, body = api_response(dash, "/api/prospective/health")
    rd = body["data"]["readiness"]
    assert rd["live_eligible_v2"] == 60
    assert rd["live_unique_attributed_visitors"] == 1
    assert rd["live_top_visitor_share"] == 1.0
    assert rd["statistically_adequate_claim_allowed"] is False


def test_models_and_historical_outputs_preserved() -> None:
    assert hashlib.sha256((REPO_ROOT / "models/model_s3.json").read_bytes()).hexdigest() == EXPECTED_ORIGINAL_MODEL_SHA256
    assert hashlib.sha256((REPO_ROOT / "models/candidates/s3_precmd_v2/selected_candidate.json").read_bytes()).hexdigest() == EXPECTED_SELECTED_CANDIDATE_SHA256
