"""Sprint 12 regression tests for versioned `s3_precmd_v2` schema, strict cutoff, parity, and dataset builder."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import duckdb
import pytest

from analysis.s3_precmd_dataset import build_precmd_dataset, validate_precmd_dataset_rows
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import (
    SessionFeatureExtractor,
    extract_precmd_s3_session,
)
from gatekeeper.features import (
    S3_PRECMD_FEATURE_SPECS,
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    classify_ssh_client_family,
    s3_precmd_dict,
    s3_precmd_vector,
    validate_s3_precmd_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = PROJECT_ROOT / "models" / "model_s3.json"


def _base_ts_events(
    sid: str = "sess-1",
    *,
    version: str = "SSH-2.0-Go",
    hassh: str = "01ca35584ad5a1b66cf6a9846b5b2821",
    kex_algs: object = '["curve25519-sha256", "ecdh-sha2-nistp256"]',
    enc_cs: object = '["aes128-gcm@openssh.com", "aes256-ctr"]',
    mac_cs: object = '["hmac-sha2-256"]',
    comp_cs: object = '["none"]',
    failed_count: int = 2,
    pty_before_cmd: bool = True,
    pty_after_cmd: bool = False,
    cutoff_event: dict | None = None,
) -> list[dict]:
    events: list[dict] = [
        {"eventid": "cowrie.session.connect", "session": sid, "sensor": "senA", "src_ip": "198.51.100.10", "ts": "2025-08-09 10:00:00.000000"},
        {"eventid": "cowrie.client.version", "session": sid, "sensor": "senA", "version": version, "ts": "2025-08-09 10:00:00.010000"},
        {
            "eventid": "cowrie.client.kex",
            "session": sid,
            "sensor": "senA",
            "hassh": hassh,
            "kexAlgs": kex_algs,
            "encCS": enc_cs,
            "macCS": mac_cs,
            "compCS": comp_cs,
            "ts": "2025-08-09 10:00:00.020000",
        },
    ]
    for i in range(failed_count):
        events.append({
            "eventid": "cowrie.login.failed",
            "session": sid,
            "sensor": "senA",
            "username": "root",
            "password": f"pw{i}",
            "ts": f"2025-08-09 10:00:00.{100000 + i * 1000:06d}",
        })
    events.append({"eventid": "cowrie.login.success", "session": sid, "sensor": "senA", "username": "root", "ts": "2025-08-09 10:00:01.000000"})
    if pty_before_cmd:
        events.append({"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 80, "height": 24, "ts": "2025-08-09 10:00:01.100000"})
    if cutoff_event is not None:
        ev = dict(cutoff_event)
        ev.setdefault("session", sid)
        ev.setdefault("sensor", "senA")
        ev.setdefault("ts", "2025-08-09 10:00:02.000000")
        events.append(ev)
    if pty_after_cmd:
        events.append({"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 120, "height": 40, "ts": "2025-08-09 10:00:03.000000"})
    events.append({"eventid": "cowrie.session.closed", "session": sid, "sensor": "senA", "ts": "2025-08-09 10:00:04.000000"})
    return events


def test_schema_definition_versioning_and_no_legacy_aggregate_keys() -> None:
    """Validate s3_precmd_v2 specs, ordering, types, and absence of old 9 aggregate keys."""
    assert S3_PRECMD_SCHEMA_VERSION == "s3_precmd_v2"
    validate_s3_precmd_schema("s3_precmd_v2")
    with pytest.raises(ValueError, match="Unsupported S3 pre-command schema version"):
        validate_s3_precmd_schema("s3_snapshot_v1")
    with pytest.raises(ValueError, match="Unsupported S3 pre-command schema version"):
        s3_precmd_vector({}, schema_version="legacy")

    assert len(S3_PRECMD_FEATURES) == 12
    assert set(S3_PRECMD_FEATURE_SPECS.keys()) == set(S3_PRECMD_FEATURES)
    for feat, spec in S3_PRECMD_FEATURE_SPECS.items():
        for req_key in ("source_event", "extraction_rule", "dtype", "missing_behavior", "availability_boundary", "prospective_safe"):
            assert req_key in spec, f"{feat} missing metadata {req_key}"
        assert spec["prospective_safe"] is True
        assert spec["dtype"] == "int"

    # Zero overlap with legacy S3 aggregate counters
    assert not (set(S3_PRECMD_FEATURES) & set(STAGE_ALLOWED_FEATURES["S3"]))
    assert "cnt_session_params" not in S3_PRECMD_FEATURES
    assert "cnt_client_size" not in S3_PRECMD_FEATURES


def test_extract_all_s1_client_families_json_arrays_and_s2_failed_logins() -> None:
    """Verify extraction of all candidate S1 features, JSON-string KEX arrays, Go matching, and S2 failures."""
    # Empty JSON list string '[]' must yield length 0, not 1!
    res_go = extract_precmd_s3_session(
        _base_ts_events(
            version="SSH-2.0-Go",
            hassh="abc123",
            kex_algs='["curve25519-sha256", "ecdh-sha2-nistp256", "diffie-hellman-group14-sha1"]',
            enc_cs='["aes128-ctr", "aes256-ctr"]',
            mac_cs='["hmac-sha2-256"]',
            comp_cs="[]",
            failed_count=3,
            pty_before_cmd=True,
            cutoff_event={"eventid": "cowrie.command.input", "input": "uname -a"},
        )
    )
    assert res_go["eligible"] is True
    f = res_go["features"]
    assert list(f.keys()) == list(S3_PRECMD_FEATURES)
    assert f["s1_ver_len"] == len("SSH-2.0-Go")
    assert f["s1_has_hassh"] == 1
    assert f["s1_is_go"] == 1
    assert f["s1_is_openssh"] == 0
    assert f["s1_is_libssh"] == 0
    assert f["s1_is_paramiko"] == 0
    assert f["s1_kex_count"] == 3
    assert f["s1_cipher_count"] == 2
    assert f["s1_mac_count"] == 1
    assert f["s1_comp_count"] == 0
    assert f["s2_failed_logins"] == 3
    assert f["pre_pty"] == 1
    assert all(isinstance(v, int) and not isinstance(v, bool) for v in f.values())

    # Substring false-positive guard for s1_is_go and checks for OpenSSH/libssh/Paramiko
    assert classify_ssh_client_family("SSH-2.0-OpenSSH_8.9p1 google")["s1_is_openssh"] == 1
    assert classify_ssh_client_family("SSH-2.0-OpenSSH_8.9p1 google")["s1_is_go"] == 0
    assert classify_ssh_client_family("SSH-2.0-Go_1.22")["s1_is_go"] == 1
    assert classify_ssh_client_family("SSH-2.0-libssh_0.11.1")["s1_is_libssh"] == 1
    assert classify_ssh_client_family("SSH-2.0-paramiko_3.4.0")["s1_is_paramiko"] == 1


@pytest.mark.parametrize(
    "cutoff_ev",
    [
        {"eventid": "cowrie.command.input", "input": "ls"},
        {"eventid": "cowrie.session.file_download", "url": "http://example.invalid/bin"},
        {"eventid": "cowrie.session.file_upload", "outfile": "up.bin"},
        {"eventid": "cowrie.direct-tcpip.request", "dst_ip": "127.0.0.1", "dst_port": 80},
    ],
)
def test_cutoff_excludes_post_cutoff_pty_and_post_cutoff_events(cutoff_ev: dict) -> None:
    """PTY and handshake/auth events at or after any cutoff event never affect pre-command features."""
    events = _base_ts_events(
        version="SSH-2.0-libssh2_1.11.1",
        hassh="",
        failed_count=1,
        pty_before_cmd=False,
        pty_after_cmd=True,
        cutoff_event=cutoff_ev,
    )
    # Also inject adversarial late S1/S2 mutation attempts after cutoff
    events.insert(-1, {"eventid": "cowrie.client.version", "session": "sess-1", "sensor": "senA", "version": "SSH-2.0-Go", "ts": "2025-08-09 10:00:03.200000"})
    events.insert(-1, {"eventid": "cowrie.client.fingerprint", "session": "sess-1", "sensor": "senA", "hassh": "forged", "ts": "2025-08-09 10:00:03.300000"})
    events.insert(-1, {"eventid": "cowrie.login.failed", "session": "sess-1", "sensor": "senA", "username": "admin", "ts": "2025-08-09 10:00:03.400000"})

    res = extract_precmd_s3_session(events)
    assert res["eligible"] is True
    f = res["features"]
    assert f["pre_pty"] == 0
    assert f["s1_is_libssh"] == 1
    assert f["s1_is_go"] == 0
    assert f["s1_has_hassh"] == 0
    assert f["s2_failed_logins"] == 1
    assert res["boundary"]["cutoff_reached"] is True
    assert res["boundary"]["cutoff_event"] == cutoff_ev["eventid"]


def test_duplicate_events_and_missing_or_malformed_handling() -> None:
    """Duplicate replay events do not inflate counts; missing events default cleanly to zero without fabrication."""
    events = [
        {"eventid": "cowrie.session.connect", "session": "dup-sess", "seq": 1, "ts": "2025-08-09 10:00:00.000000"},
        {"eventid": "cowrie.login.failed", "session": "dup-sess", "seq": 2, "username": "root", "ts": "2025-08-09 10:00:00.100000"},
        # Exact duplicate delivery by (eventid, seq)
        {"eventid": "cowrie.login.failed", "session": "dup-sess", "seq": 2, "username": "root", "ts": "2025-08-09 10:00:00.100000"},
        # Duplicate delivery by event_uid
        {"eventid": "cowrie.login.failed", "session": "dup-sess", "seq": 3, "event_uid": "u-3", "username": "root", "ts": "2025-08-09 10:00:00.200000"},
        {"eventid": "cowrie.login.failed", "session": "dup-sess", "seq": 4, "event_uid": "u-3", "username": "root", "ts": "2025-08-09 10:00:00.200000"},
        {"eventid": "cowrie.login.success", "session": "dup-sess", "seq": 5, "username": "root", "ts": "2025-08-09 10:00:01.000000"},
        {"eventid": "cowrie.session.closed", "session": "dup-sess", "seq": 6, "ts": "2025-08-09 10:00:02.000000"},
    ]
    res = extract_precmd_s3_session(events)
    assert res["eligible"] is True
    # Only seq=2 and seq=3 should be counted; duplicates dropped
    assert res["features"]["s2_failed_logins"] == 2
    # Missing version, kex, hassh, and PTY remain zero (never fabricated)
    assert res["features"]["s1_ver_len"] == 0
    assert res["features"]["s1_has_hassh"] == 0
    assert res["features"]["s1_kex_count"] == 0
    assert res["features"]["pre_pty"] == 0

    # Timestamp-based duplicate without seq vs genuinely distinct timestamp login failures
    no_seq = [
        {"eventid": "cowrie.session.connect", "session": "dup-ts", "ts": "2025-08-09 10:00:00.000000"},
        {"eventid": "cowrie.login.failed", "session": "dup-ts", "username": "root", "password": "a", "ts": "2025-08-09 10:00:00.100000"},
        {"eventid": "cowrie.login.failed", "session": "dup-ts", "username": "root", "password": "a", "ts": "2025-08-09 10:00:00.100000"},
        {"eventid": "cowrie.login.failed", "session": "dup-ts", "username": "root", "password": "a", "ts": "2025-08-09 10:00:00.300000"},
        {"eventid": "cowrie.login.success", "session": "dup-ts", "username": "root", "ts": "2025-08-09 10:00:01.000000"},
        {"eventid": "cowrie.session.closed", "session": "dup-ts", "ts": "2025-08-09 10:00:02.000000"},
    ]
    assert extract_precmd_s3_session(no_seq)["features"]["s2_failed_logins"] == 2

    # Malformed events rejected cleanly
    assert extract_precmd_s3_session([])["exclusion_reason"] == "empty_events"
    assert extract_precmd_s3_session([{"bad": 1}])["exclusion_reason"] == "malformed_events"


def test_incomplete_ambiguous_ordering_and_s3_ineligibility() -> None:
    """Incomplete sessions, bad timestamps, regressive sequences, ambiguous cutoff ties, and non-S3 sessions are excluded."""
    # Missing closed
    no_close = _base_ts_events()[:-1]
    assert extract_precmd_s3_session(no_close)["exclusion_reason"] == "incomplete_session_missing_connect_or_closed"

    # Missing timestamp
    bad_ts = _base_ts_events()
    bad_ts[2]["ts"] = ""
    assert extract_precmd_s3_session(bad_ts)["exclusion_reason"] == "missing_or_invalid_timestamp"

    # Closed before connect
    reversed_close = _base_ts_events()
    reversed_close[-1]["ts"] = "2025-08-09 09:59:00.000000"
    assert extract_precmd_s3_session(reversed_close)["exclusion_reason"] == "closed_before_connect"

    # Regressive external sequence
    bad_seq = [
        {"eventid": "cowrie.session.connect", "session": "s", "seq": 1},
        {"eventid": "cowrie.login.success", "session": "s", "seq": 4},
        {"eventid": "cowrie.command.input", "session": "s", "input": "id", "seq": 2},
        {"eventid": "cowrie.session.closed", "session": "s", "seq": 5},
    ]
    assert extract_precmd_s3_session(bad_seq)["exclusion_reason"] == "regressive_event_sequence"

    # Ambiguous equal timestamp at cutoff between client.size and command.input
    ambig = _base_ts_events(
        pty_before_cmd=True,
        cutoff_event={"eventid": "cowrie.command.input", "input": "id", "ts": "2025-08-09 10:00:01.100000"},
    )
    assert extract_precmd_s3_session(ambig)["exclusion_reason"] == "ambiguous_cutoff_timestamp"

    # Pre-auth only (never reached S3)
    preauth = [
        {"eventid": "cowrie.session.connect", "session": "pre", "ts": "2025-08-09 10:00:00.000000"},
        {"eventid": "cowrie.login.failed", "session": "pre", "ts": "2025-08-09 10:00:00.500000"},
        {"eventid": "cowrie.session.closed", "session": "pre", "ts": "2025-08-09 10:00:01.000000"},
    ]
    assert extract_precmd_s3_session(preauth)["exclusion_reason"] == "not_s3_reached"


def test_offline_runtime_parity_and_existing_model_unchanged(tmp_path: Path) -> None:
    """Live SessionFeatureExtractor, Gatekeeper snapshot storage, and offline batch extraction match identically; model_s3 untouched."""
    before_sha = hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest()

    events = _base_ts_events(
        sid="parity-1",
        version="SSH-2.0-Go",
        failed_count=2,
        pty_before_cmd=True,
        pty_after_cmd=True,
        cutoff_event={"eventid": "cowrie.command.input", "input": "whoami"},
    )

    # 1. Offline extraction
    offline_res = extract_precmd_s3_session(events)
    assert offline_res["eligible"] is True
    offline_feats = offline_res["features"]

    # 2. Live streaming extractor + Gatekeeper snapshot freeze (with model_s3 unchanged)
    engine = DecisionEngine(db_path=tmp_path / "parity.db", salt=b"parity-salt")
    live_ext = SessionFeatureExtractor()
    snapshot_feats = None
    for idx, ev in enumerate(events, start=1):
        live_ev = {**ev, "seq": idx}
        live_ext.ingest_event(live_ev)
        if ev["eventid"] == "cowrie.client.size" and snapshot_feats is None:
            # Capture runtime Gatekeeper S3 decision snapshot strictly pre-command
            dec = engine.decide(
                session_id="parity-1",
                source_ip="198.51.100.10",
                stage="S3",
                features=live_ext.extract_stage_features("S3"),
                event_seq=live_ext.event_seq,
                boundary_event="cowrie.client.size",
                ordering_guarantee="INTERNAL_MONOTONIC_SEQ",
            )
            snapshot_feats = dec["s3_snapshot"]["features"]

    live_precmd = live_ext.extract_s3_precmd_features()
    assert live_precmd == offline_feats
    assert snapshot_feats is not None
    assert s3_precmd_dict(snapshot_feats) == offline_feats
    assert s3_precmd_vector(snapshot_feats) == s3_precmd_vector(offline_feats)

    # Original model SHA-256 remains byte-identical
    assert hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest() == before_sha


def test_precmd_dataset_builder_splits_privacy_and_validation(tmp_path: Path) -> None:
    """Verify end-to-end daily archive dataset generation, IP-disjoint purging, Parquet output, and privacy."""
    day_tr = tmp_path / "2025-07-07.json.gz"
    day_va = tmp_path / "2025-08-03.json.gz"
    day_te = tmp_path / "2025-08-09.json.gz"

    def write_gz(path: Path, evs: list[dict]) -> None:
        with gzip.open(path, "wt", encoding="utf-8") as f:
            for e in evs:
                f.write(json.dumps(e) + "\n")

    # Train: 1 positive (transfer), 1 negative, 1 preauth excluded
    tr_evs = (
        _base_ts_events("tr-pos", version="SSH-2.0-libssh2_1.11.1", pty_before_cmd=True, cutoff_event={"eventid": "cowrie.session.file_download", "url": "http://x/y"})
        + _base_ts_events("tr-neg", version="SSH-2.0-Go", pty_before_cmd=False, cutoff_event={"eventid": "cowrie.command.input", "input": "ls"})
        + [
            {"eventid": "cowrie.session.connect", "session": "tr-pre", "sensor": "senA", "src_ip": "198.51.100.55", "ts": "2025-07-07 10:00:00.000000"},
            {"eventid": "cowrie.login.failed", "session": "tr-pre", "sensor": "senA", "ts": "2025-07-07 10:00:01.000000"},
            {"eventid": "cowrie.session.closed", "session": "tr-pre", "sensor": "senA", "ts": "2025-07-07 10:00:02.000000"},
        ]
    )
    # Give tr-neg a distinct IP & day timestamp
    for e in tr_evs:
        if e["session"] == "tr-neg":
            e["src_ip"] = "198.51.100.20"
            e["ts"] = e["ts"].replace("2025-08-09", "2025-07-07")
        elif e["session"] == "tr-pos":
            e["src_ip"] = "198.51.100.10"
            e["ts"] = e["ts"].replace("2025-08-09", "2025-07-07")

    # Val: 1 valid fresh IP, 1 overlapping train IP purged
    va_evs = _base_ts_events("va-ok", version="SSH-2.0-OpenSSH_9.0", pty_before_cmd=True, cutoff_event={"eventid": "cowrie.direct-tcpip.request", "dst_ip": "127.0.0.1", "dst_port": 80})
    va_overlap = _base_ts_events("va-dup-ip", version="SSH-2.0-Go")
    for e in va_evs:
        e["src_ip"] = "203.0.113.30"
        e["ts"] = e["ts"].replace("2025-08-09", "2025-08-03")
    for e in va_overlap:
        e["src_ip"] = "198.51.100.10"  # overlaps train
        e["ts"] = e["ts"].replace("2025-08-09", "2025-08-03")

    # Test: 1 valid fresh IP
    te_evs = _base_ts_events("te-ok", version="SSH-2.0-Go", failed_count=0, pty_before_cmd=False, cutoff_event={"eventid": "cowrie.command.input", "input": "id"})
    for e in te_evs:
        e["src_ip"] = "203.0.113.99"

    write_gz(day_tr, tr_evs)
    write_gz(day_va, va_evs + va_overlap)
    write_gz(day_te, te_evs)

    out_dir = tmp_path / "ds_out"
    manifest = build_precmd_dataset(
        {
            "train": [("2025-07-07", day_tr)],
            "validation": [("2025-08-03", day_va)],
            "test": [("2025-08-09", day_te)],
        },
        output_dir=out_dir,
    )
    assert manifest["schema_version"] == "s3_precmd_v2"
    assert manifest["validation"]["passed"] is True
    assert manifest["validation"]["privacy_violations"] == 0
    assert manifest["validation"]["cross_split_session_overlap"] == 0
    assert manifest["validation"]["cross_split_visitor_overlap"] == 0
    assert manifest["validation"]["splits"]["train"]["rows"] == 2
    assert manifest["validation"]["splits"]["validation"]["rows"] == 1
    assert manifest["validation"]["splits"]["test"]["rows"] == 1
    assert manifest["day_statistics"]["validation"][0]["exclusions"]["ip_overlap_purged"] == 1
    assert manifest["day_statistics"]["train"][0]["exclusions"]["not_s3_reached"] == 1

    # Verify generated Parquet readable and contains no raw IPs or legacy columns
    conn = duckdb.connect()
    cols = {r[0] for r in conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{(out_dir / 'test_s3_precmd_v2.parquet').as_posix()}')").fetchall()}
    assert set(S3_PRECMD_FEATURES).issubset(cols)
    assert "v_full" in cols
    assert "src_ip" not in cols
    assert "cnt_session_params" not in cols
