"""Sprint 15 regression tests for prospective s3_precmd_v2 pipeline, parity, and dashboard."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from analysis.prospective_s3_pipeline import (
    PROSPECTIVE_DATASET_SCHEMA_VERSION,
    PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION,
    export_prospective_dataset,
    main as pipeline_main,
    prepare_prospective_s3_precmd_dataset,
    validate_export_schema,
    validate_prospective_collection,
)
from dashboard.app import DashboardServer, api_response
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import extract_precmd_s3_session
from gatekeeper.features import S3_PRECMD_FEATURES, s3_precmd_dict, s3_precmd_vector
from sensor.run_sensor import LifecycleBridge

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_ORIGINAL_MODEL_SHA256 = "7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd"
EXPECTED_SELECTED_CANDIDATE_SHA256 = "0e31cb2e9122783996f27b3ee6ccaabd5cd9ca60de5ad726492d8bcfe70905c1"


def _replay(bridge: LifecycleBridge, sid: str, src_ip: str | None, events: list[dict]) -> None:
    for ev in events:
        payload = {"session": sid, **ev}
        if src_ip is not None and "src_ip" not in payload:
            payload["src_ip"] = src_ip
        bridge.event(payload)


def test_twelve_feature_v2_export_structure_and_determinism(tmp_path: Path) -> None:
    db_path = tmp_path / "v2_export.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s15-v2-export")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    _replay(
        bridge,
        "s15-1",
        "203.0.113.10",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T01:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-OpenSSH_8.9", "timestamp": "2026-12-10T01:00:01Z"},
            {"eventid": "cowrie.client.kex", "seq": 3, "kexAlgs": ["k1", "k2"], "encCS": ["c1"], "macCS": ["m1", "m2", "m3"], "compCS": ["none"], "hassh": "abc123", "timestamp": "2026-12-10T01:00:02Z"},
            {"eventid": "cowrie.login.failed", "seq": 4, "username": "root", "timestamp": "2026-12-10T01:00:03Z"},
            {"eventid": "cowrie.login.success", "seq": 5, "username": "root", "timestamp": "2026-12-10T01:00:04Z"},
            {"eventid": "cowrie.client.size", "seq": 6, "width": 80, "height": 24, "timestamp": "2026-12-10T01:00:05Z"},
            {"eventid": "cowrie.session.params", "seq": 7, "channel": "session", "timestamp": "2026-12-10T01:00:06Z"},
            {"eventid": "cowrie.command.input", "seq": 8, "input": "id", "timestamp": "2026-12-10T01:00:07Z"},
            {"eventid": "cowrie.session.closed", "seq": 9, "timestamp": "2026-12-10T01:00:08Z"},
        ],
    )

    out_a = tmp_path / "exp_a"
    out_b = tmp_path / "exp_b"
    man_a = export_prospective_dataset(db_path, out_a, feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION)
    man_b = export_prospective_dataset(db_path, out_b, feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION)

    assert man_a["schema_version"] == "s3_precmd_v2"
    assert man_a["feature_names"] == list(S3_PRECMD_FEATURES)
    assert man_a["eligible_rows"] == 1
    assert man_a["dataset_sha256"] == man_b["dataset_sha256"]

    rec = json.loads(Path(man_a["dataset_path"]).read_text(encoding="utf-8").strip())
    assert rec["schema_version"] == "s3_precmd_v2"
    assert rec["feature_names"] == list(S3_PRECMD_FEATURES)
    assert list(rec["features"].keys()) == list(S3_PRECMD_FEATURES)
    assert all(isinstance(rec["features"][k], int) and not isinstance(rec["features"][k], bool) for k in S3_PRECMD_FEATURES)
    assert rec["feature_vector"] == [rec["features"][k] for k in S3_PRECMD_FEATURES]
    assert rec["features"]["s1_is_openssh"] == 1
    assert rec["features"]["s2_failed_logins"] == 1
    assert rec["features"]["pre_pty"] == 1
    assert rec["label"] == 0


def test_schema_version_validation_and_unknown_rejection(tmp_path: Path) -> None:
    assert validate_export_schema("prospective_s3_dataset_v1") == PROSPECTIVE_DATASET_SCHEMA_VERSION
    assert validate_export_schema("s3_precmd_v2") == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION
    with pytest.raises(ValueError, match="Unsupported prospective export schema"):
        validate_export_schema("s3_precmd_v99")

    db_path = tmp_path / "cli_schema.db"
    DecisionEngine(db_path=db_path, salt=b"s15-cli")
    assert pipeline_main(["export", "--db", str(db_path), "--output-dir", str(tmp_path / "cli_out"), "--schema", "s3_precmd_v2"]) == 0
    assert pipeline_main(["validate", "--db", str(db_path), "--dataset", str(tmp_path / "cli_out/prospective_s3_precmd_v2.jsonl"), "--schema", "s3_precmd_v2"]) == 0


def test_legacy_records_never_reinterpreted_as_s3_precmd_v2(tmp_path: Path) -> None:
    """Legacy 9-counter records stay exportable under v1, but are strictly rejected under s3_precmd_v2."""
    db_path = tmp_path / "mixed_legacy_v2.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s15-legacy")

    # Old Sprint 6-10 style snapshot lacking s1_is_go and pre_pty.
    legacy_feats = {
        "cnt_session_connect": 1, "cnt_client_version": 1, "cnt_client_kex": 1,
        "cnt_client_fingerprint": 0, "cnt_login_failed": 0, "cnt_login_success": 1,
        "cnt_client_size": 1, "cnt_client_var": 0, "cnt_session_params": 1,
        "s1_ver_len": 15, "s1_has_hassh": 0, "s1_is_openssh": 0,
        "s1_is_libssh": 1, "s1_is_paramiko": 0, "s1_kex_count": 5,
        "s1_cipher_count": 4, "s1_mac_count": 2, "s1_comp_count": 1,
        "s2_failed_logins": 0, "has_pty": 1,
    }
    engine.decide(
        session_id="legacy-sess-1",
        source_ip="203.0.113.20",
        stage="S3",
        features=legacy_feats,
        provenance="LAB",
        event_seq=5,
        boundary_event="cowrie.session.params",
        ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
    )
    engine.record_s3_outcome(
        session_id="legacy-sess-1",
        source_ip="203.0.113.20",
        value_label=1,
        cmd_count=6,
        distinct_cmd_count=6,
        outcome_source="session_closed",
        observation_complete=1,
        outcome_event_seq=11,
        provenance="LAB",
    )

    # Full s3_precmd_v2 snapshot via LifecycleBridge.
    bridge = LifecycleBridge(client=engine, provenance="LAB")
    _replay(
        bridge,
        "v2-sess-1",
        "203.0.113.21",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T02:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-10T02:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T02:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "exec", "timestamp": "2026-12-10T02:00:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-10T02:00:04Z"},
        ],
    )

    man_v1 = export_prospective_dataset(db_path, tmp_path / "out_v1", feature_schema=PROSPECTIVE_DATASET_SCHEMA_VERSION)
    assert man_v1["eligible_rows"] == 2

    man_v2 = export_prospective_dataset(db_path, tmp_path / "out_v2", feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION)
    assert man_v2["eligible_rows"] == 1
    assert man_v2["excluded_snapshot_rows"] == 1
    assert man_v2["excluded_reasons"]["missing_s3_precmd_v2_features"] == 1


def test_offline_runtime_and_export_feature_parity(tmp_path: Path) -> None:
    """Offline extractor, runtime DecisionEngine S3 snapshot, and v2 export yield identical 12 vectors."""
    db_path = tmp_path / "parity.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s15-parity")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    scenarios = [
        (
            "par-openssh-prepty",
            "198.51.100.1",
            [
                {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T03:00:00Z"},
                {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-OpenSSH_9.6", "timestamp": "2026-12-10T03:00:01Z"},
                {"eventid": "cowrie.client.kex", "seq": 3, "kexAlgs": ["k1", "k2", "k3"], "encCS": ["e1", "e2"], "macCS": ["m1"], "compCS": ["none", "zlib"], "hassh": "h99", "timestamp": "2026-12-10T03:00:02Z"},
                {"eventid": "cowrie.login.failed", "seq": 4, "username": "admin", "timestamp": "2026-12-10T03:00:03Z"},
                {"eventid": "cowrie.login.failed", "seq": 5, "username": "root", "timestamp": "2026-12-10T03:00:04Z"},
                {"eventid": "cowrie.login.success", "seq": 6, "username": "root", "timestamp": "2026-12-10T03:00:05Z"},
                {"eventid": "cowrie.client.size", "seq": 7, "width": 120, "height": 40, "timestamp": "2026-12-10T03:00:06Z"},
                {"eventid": "cowrie.session.params", "seq": 8, "channel": "session", "timestamp": "2026-12-10T03:00:07Z"},
                {"eventid": "cowrie.command.input", "seq": 9, "input": "whoami", "timestamp": "2026-12-10T03:00:08Z"},
                {"eventid": "cowrie.session.closed", "seq": 10, "timestamp": "2026-12-10T03:00:09Z"},
            ],
        ),
        (
            "par-go-nopty-fallback",
            "198.51.100.2",
            [
                {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T03:01:00Z"},
                {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-10T03:01:01Z"},
                {"eventid": "cowrie.client.kex", "seq": 3, "kexAlgs": ["k1"], "encCS": ["e1", "e2", "e3"], "macCS": ["m1", "m2"], "compCS": ["none"], "timestamp": "2026-12-10T03:01:02Z"},
                {"eventid": "cowrie.login.success", "seq": 4, "username": "root", "timestamp": "2026-12-10T03:01:03Z"},
                {"eventid": "cowrie.client.var", "seq": 5, "name": "LANG", "value": "C", "timestamp": "2026-12-10T03:01:04Z"},
                {"eventid": "cowrie.command.input", "seq": 6, "input": "uname -a", "timestamp": "2026-12-10T03:01:05Z"},
                {"eventid": "cowrie.client.size", "seq": 7, "width": 80, "height": 24, "timestamp": "2026-12-10T03:01:06Z"},
                {"eventid": "cowrie.session.closed", "seq": 8, "timestamp": "2026-12-10T03:01:07Z"},
            ],
        ),
        (
            "par-libssh-missing-kex",
            "198.51.100.3",
            [
                {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T03:02:00Z"},
                {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-libssh_0.10.6", "timestamp": "2026-12-10T03:02:01Z"},
                {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T03:02:02Z"},
                {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T03:02:03Z"},
                {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-10T03:02:04Z"},
            ],
        ),
    ]

    offline_by_idx = []
    runtime_by_idx = []
    for sid, ip, evs in scenarios:
        off = extract_precmd_s3_session(evs, schema_version="s3_precmd_v2")
        assert off["eligible"] is True
        offline_by_idx.append(off["features"])

        _replay(bridge, sid, ip, evs)
        snap = engine.get_s3_snapshot(sid, include_outcome=True)
        assert snap is not None
        rt_v2 = s3_precmd_dict(snap["features"], schema_version="s3_precmd_v2")
        runtime_by_idx.append(rt_v2)
        assert rt_v2 == off["features"]
        assert snap["outcome"]["value_label"] == off["outcome"]["value_label"]

    man = export_prospective_dataset(db_path, tmp_path / "parity_out", feature_schema="s3_precmd_v2")
    assert man["eligible_rows"] == 3
    exported = [json.loads(line) for line in Path(man["dataset_path"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    for i, rec in enumerate(exported):
        assert rec["features"] == offline_by_idx[i]
        assert rec["features"] == runtime_by_idx[i]
        assert rec["feature_vector"] == s3_precmd_vector(offline_by_idx[i], schema_version="s3_precmd_v2")


def test_strict_cutoff_transfer_and_tcpip_do_not_contaminate_v2_features(tmp_path: Path) -> None:
    db_path = tmp_path / "cutoff_transfer.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s15-cutoff")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    _replay(
        bridge,
        "s15-xfer",
        "198.51.100.30",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T04:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Paramiko_2.12.0", "timestamp": "2026-12-10T04:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T04:00:02Z"},
            {"eventid": "cowrie.client.var", "seq": 4, "name": "TERM", "value": "xterm", "timestamp": "2026-12-10T04:00:03Z"},
            # File upload promotes fallback BEFORE ingesting upload; must mark POSITIVE in outcome only!
            {"eventid": "cowrie.session.file_upload", "seq": 5, "outfile": "/tmp/a", "timestamp": "2026-12-10T04:00:04Z"},
            # Late PTY and failed login after cutoff must NEVER mutate frozen snapshot features!
            {"eventid": "cowrie.client.size", "seq": 6, "width": 80, "height": 24, "timestamp": "2026-12-10T04:00:05Z"},
            {"eventid": "cowrie.login.failed", "seq": 7, "username": "x", "timestamp": "2026-12-10T04:00:06Z"},
            {"eventid": "cowrie.session.closed", "seq": 8, "timestamp": "2026-12-10T04:00:07Z"},
        ],
    )
    man = export_prospective_dataset(db_path, tmp_path / "out_xfer", feature_schema="s3_precmd_v2")
    rec = json.loads(Path(man["dataset_path"]).read_text(encoding="utf-8").strip())
    assert rec["features"]["s1_is_paramiko"] == 1
    assert rec["features"]["pre_pty"] == 0
    assert rec["features"]["s2_failed_logins"] == 0
    assert rec["label"] == 1
    assert rec["outcome"]["has_transfer"] == 1


def test_exclusions_duplicates_restart_and_manifest_preparation(tmp_path: Path) -> None:
    """Tests outcomes, incomplete/interrupted/unattributed exclusions, duplicates, restart & prepare."""
    db_path = tmp_path / "full_ops.db"
    engine = DecisionEngine(db_path=db_path, salt=b"s15-ops")
    bridge = LifecycleBridge(client=engine, provenance="LAB")

    # 1. Attributed POSITIVE + duplicates
    _replay(
        bridge,
        "op-pos",
        "198.51.100.40",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T05:00:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-OpenSSH_8.9", "timestamp": "2026-12-10T05:00:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T05:00:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T05:00:03Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T05:00:03Z"},
            {"eventid": "cowrie.direct-tcpip.request", "seq": 5, "dst_ip": "10.0.0.2", "dst_port": 80, "timestamp": "2026-12-10T05:00:04Z"},
            {"eventid": "cowrie.direct-tcpip.request", "seq": 5, "dst_ip": "10.0.0.2", "dst_port": 80, "timestamp": "2026-12-10T05:00:04Z"},
            {"eventid": "cowrie.session.closed", "seq": 6, "timestamp": "2026-12-10T05:00:05Z"},
        ],
    )
    # 2. Attributed NEGATIVE
    _replay(
        bridge,
        "op-neg",
        "198.51.100.41",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T05:01:00Z"},
            {"eventid": "cowrie.client.version", "seq": 2, "version": "SSH-2.0-Go", "timestamp": "2026-12-10T05:01:01Z"},
            {"eventid": "cowrie.login.success", "seq": 3, "username": "root", "timestamp": "2026-12-10T05:01:02Z"},
            {"eventid": "cowrie.session.params", "seq": 4, "channel": "session", "timestamp": "2026-12-10T05:01:03Z"},
            {"eventid": "cowrie.session.closed", "seq": 5, "timestamp": "2026-12-10T05:01:04Z"},
        ],
    )
    # 3. Interrupted (must exclude)
    _replay(
        bridge,
        "op-int",
        "198.51.100.42",
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T05:02:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-10T05:02:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-10T05:02:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "reason": "timeout", "timestamp": "2026-12-10T05:02:03Z"},
        ],
    )
    # 4. Unattributed missing src_ip (must exclude)
    _replay(
        bridge,
        "op-unattr",
        None,
        [
            {"eventid": "cowrie.session.connect", "seq": 1, "timestamp": "2026-12-10T05:03:00Z"},
            {"eventid": "cowrie.login.success", "seq": 2, "timestamp": "2026-12-10T05:03:01Z"},
            {"eventid": "cowrie.session.params", "seq": 3, "timestamp": "2026-12-10T05:03:02Z"},
            {"eventid": "cowrie.session.closed", "seq": 4, "timestamp": "2026-12-10T05:03:03Z"},
        ],
    )

    # Simulate Gatekeeper restart over same SQLite file.
    restarted = DecisionEngine(db_path=db_path, salt=b"s15-ops")
    assert restarted.get_s3_snapshot("op-pos", include_outcome=True)["outcome"]["has_tcpip"] == 1

    prep = prepare_prospective_s3_precmd_dataset(
        db_path,
        tmp_path / "prepared",
        min_evaluation_sessions=500,
        min_evaluation_positives=50,
        write_chronological_splits=True,
    )
    assert prep["eligible_rows"] == 2
    assert prep["unique_visitors"] == 2
    assert prep["collection_period"]["chronological_sorted"] is True
    assert prep["label_distribution"] == {"positive": 1, "negative": 1}
    assert prep["dataset_preparation"]["mature_for_evaluation"] is False
    assert prep["dataset_preparation"]["session_overlap"] == 0
    assert prep["dataset_preparation"]["visitor_overlap"] == 0
    assert prep["validation"]["duplicate_handling"]["duplicate_outcome_events_ignored"] >= 1

    raw_text = Path(prep["dataset_path"]).read_text(encoding="utf-8")
    for sensitive in ("198.51.100.", "op-pos", "op-neg", "op-int", "op-unattr"):
        assert sensitive not in raw_text

    # Dashboard prospective health & HTML separation check.
    dash = DashboardServer(
        db_path=db_path,
        port=0,
        export_manifest_path=tmp_path / "prepared/prospective_s3_precmd_v2_manifest.json",
    )
    code, body = api_response(dash, "/api/prospective/health")
    assert code == 200
    d = body["data"]
    assert d["captured_snapshots"] == 4
    assert d["eligible_records_v2"] == 2
    assert d["feature_integrity"]["s3_precmd_v2_complete"] == 4
    assert d["schema_integrity"]["prospective_v2_compatible"] == 4
    assert d["schema_integrity"]["schema_mismatches"] == 0
    assert d["exported_records"] == 2

    live_html = dash.render_live_html()
    assert "historical offline candidate benchmarks" in live_html
    assert "no fabricated counts" in live_html


def test_original_model_and_frozen_sprint13_candidate_immutability() -> None:
    orig = REPO_ROOT / "models/model_s3.json"
    sel = REPO_ROOT / "models/candidates/s3_precmd_v2/selected_candidate.json"
    assert hashlib.sha256(orig.read_bytes()).hexdigest() == EXPECTED_ORIGINAL_MODEL_SHA256
    assert hashlib.sha256(sel.read_bytes()).hexdigest() == EXPECTED_SELECTED_CANDIDATE_SHA256
    engine = DecisionEngine()
    assert engine.model_metadata.get("schema_version") != "s3_precmd_v2"
