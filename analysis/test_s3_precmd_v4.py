"""Sprint 19 regression tests for `s3_precmd_v4` schema, cutoff parity, campaign/client features, and pipeline."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from analysis.s3_precmd_candidates import NumpyGradientBoostingClassifier, save_candidate_model
from analysis.s3_precmd_dataset import _write_rows_parquet
from analysis.s3_precmd_recovery import SchemaGradientBoostingModel, save_recovery_model
from analysis.s3_precmd_v4_pipeline import (
    V4_BEHAVIOR_FEATURES,
    V4_CAMPAIGN_ROBUST_FEATURES,
    V4_CLIENT_ROBUST_FEATURES,
    V4_HYBRID_FEATURES,
    V4_PROTOCOL_FEATURES,
    load_v4_model,
    run_v4_experiment,
    score_v4_model_rows,
)
from analysis.s3_precmd_validation import EXPECTED_ORIGINAL_MODEL_SHA256
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import SessionFeatureExtractor, extract_precmd_s3_session
from gatekeeper.features import (
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    S3_PRECMD_V3_FEATURES,
    S3_PRECMD_V3_SCHEMA_VERSION,
    S3_PRECMD_V4_FEATURE_SPECS,
    S3_PRECMD_V4_FEATURES,
    S3_PRECMD_V4_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    s3_precmd_dict,
    validate_s3_precmd_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_v4_events(
    sid: str = "v4-sess-1",
    *,
    password: str | None = "Admin123!",
    include_pty_before: bool = True,
    include_post_cutoff_mutations: bool = True,
) -> list[dict]:
    login_ev: dict = {
        "eventid": "cowrie.login.success",
        "session": sid,
        "sensor": "senA",
        "username": "admin",
        "ts": "2025-08-03 12:00:01.000000",
    }
    if password is not None:
        login_ev["password"] = password

    events: list[dict] = [
        {"eventid": "cowrie.session.connect", "session": sid, "sensor": "senA", "src_ip": "198.51.100.77", "ts": "2025-08-03 12:00:00.000000"},
        {"eventid": "cowrie.client.version", "session": sid, "sensor": "senA", "version": "SSH-2.0-Go", "ts": "2025-08-03 12:00:00.010000"},
        {
            "eventid": "cowrie.client.kex",
            "session": sid,
            "sensor": "senA",
            "hassh": "feedbeef",
            "kexAlgs": '["curve25519-sha256", "ext-info-c", "kex-strict-c-v00@openssh.com"]',
            "keyAlgs": "ssh-ed25519,rsa-sha2-512,ecdsa-sha2-nistp256",
            "encCS": "chacha20-poly1305@openssh.com,aes128-gcm@openssh.com,aes128-cbc",
            "macCS": "hmac-sha2-256-etm@openssh.com,hmac-sha1",
            "compCS": "none,zlib@openssh.com",
            "ts": "2025-08-03 12:00:00.020000",
        },
        {"eventid": "cowrie.login.failed", "session": sid, "sensor": "senA", "username": "root", "password": "wrong", "ts": "2025-08-03 12:00:00.500000"},
        login_ev,
    ]
    if include_pty_before:
        events.append({"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 80, "height": 24, "ts": "2025-08-03 12:00:01.100000"})
    events.append({"eventid": "cowrie.client.var", "session": sid, "sensor": "senA", "name": "LANG", "value": "en_US", "ts": "2025-08-03 12:00:01.200000"})
    events.append({"eventid": "cowrie.session.params", "session": sid, "sensor": "senA", "arch": "linux-x64-lsb", "ts": "2025-08-03 12:00:01.300000"})
    events.append({"eventid": "cowrie.command.input", "session": sid, "sensor": "senA", "input": "id", "ts": "2025-08-03 12:00:02.000000"})
    if include_post_cutoff_mutations:
        events.extend([
            {"eventid": "cowrie.client.kex", "session": sid, "sensor": "senA", "kexAlgs": '["diffie-hellman-group1-sha1"]', "keyAlgs": '["ssh-rsa"]', "encCS": '["aes128-ctr"]', "macCS": '["hmac-sha1"]', "compCS": '["none"]', "ts": "2025-08-03 12:00:02.100000"},
            {"eventid": "cowrie.login.success", "session": sid, "sensor": "senA", "username": "root", "password": "12345", "ts": "2025-08-03 12:00:02.200000"},
            {"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 120, "height": 40, "ts": "2025-08-03 12:00:02.300000"},
        ])
    events.append({"eventid": "cowrie.session.closed", "session": sid, "sensor": "senA", "ts": "2025-08-03 12:00:05.000000"})
    return events


def test_s3_precmd_v4_schema_and_feature_subsets() -> None:
    assert S3_PRECMD_V4_SCHEMA_VERSION == "s3_precmd_v4"
    validate_s3_precmd_schema("s3_precmd_v4")
    assert len(S3_PRECMD_V4_FEATURES) == 34
    assert set(S3_PRECMD_V4_FEATURE_SPECS) == set(S3_PRECMD_V4_FEATURES)
    for excluded in ("s1_ver_len", "s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go", "s2_pw_len"):
        assert excluded not in S3_PRECMD_V4_FEATURES
    assert not (set(S3_PRECMD_V4_FEATURES) & set(STAGE_ALLOWED_FEATURES["S3"]))
    assert set(V4_PROTOCOL_FEATURES) | set(V4_BEHAVIOR_FEATURES) == set(V4_HYBRID_FEATURES)
    assert "s1_kex_count" not in V4_CLIENT_ROBUST_FEATURES
    assert "s1_algo_sum" not in V4_CLIENT_ROBUST_FEATURES
    assert "s2_pw_len_bin" not in V4_CAMPAIGN_ROBUST_FEATURES
    assert "s2_pw_ge_12" not in V4_CAMPAIGN_ROBUST_FEATURES


def test_v4_extraction_cutoff_and_missing_password_handling() -> None:
    res = extract_precmd_s3_session(_make_v4_events(password="Admin123!", include_pty_before=False), schema_version="s3_precmd_v4")
    assert res["eligible"] is True
    f = res["features"]
    assert list(f.keys()) == list(S3_PRECMD_V4_FEATURES)
    assert f["s1_has_ext_info"] == 1
    assert f["s1_has_kex_strict"] == 1
    assert f["s1_has_rsa_sha2"] == 1
    assert f["s1_prefers_curve25519"] == 1
    assert f["s1_prefers_chacha"] == 1
    assert f["s1_prefers_ctr"] == 0
    assert f["s1_aead_ratio_pct"] == 66
    assert f["s1_etm_ratio_pct"] == 50
    assert f["s1_modern_key_ratio_pct"] == 66
    assert f["s2_has_failed"] == 1
    assert f["s2_failed_logins"] == 1
    assert f["s2_pw_classes"] == 4  # upper, lower, digit, symbol ('!')
    assert f["s2_pw_digits_only"] == 0
    assert f["s2_pw_alpha_lower_only"] == 0
    assert f["s2_pw_has_upper"] == 1
    assert f["s2_pw_has_digit"] == 1
    assert f["s2_pw_has_sym"] == 1
    assert f["s2_pw_len_bin"] == 2  # len=9 -> bin 2 (7..9)
    assert f["s2_pw_ge_12"] == 0
    assert f["pre_pty"] == 0
    assert f["s3_has_client_var"] == 1

    # Digits-only & missing-password cases
    res_dig = extract_precmd_s3_session(_make_v4_events(password="1234567890123", include_post_cutoff_mutations=False), schema_version="s3_precmd_v4")
    assert res_dig["features"]["s2_pw_digits_only"] == 1
    assert res_dig["features"]["s2_pw_classes"] == 1
    assert res_dig["features"]["s2_pw_len_bin"] == 4
    assert res_dig["features"]["s2_pw_ge_12"] == 1

    res_none = extract_precmd_s3_session(_make_v4_events(password=None, include_post_cutoff_mutations=False), schema_version="s3_precmd_v4")
    assert res_none["features"]["s2_pw_classes"] == 0
    assert res_none["features"]["s2_pw_len_bin"] == 0
    assert res_none["features"]["s2_empty_password"] == 0


def test_v4_runtime_offline_and_sqlite_snapshot_parity(tmp_path: Path) -> None:
    events = _make_v4_events(password="Sup3r$ecret13", include_pty_before=True, include_post_cutoff_mutations=True)
    offline = extract_precmd_s3_session(events, schema_version="s3_precmd_v4")["features"]

    ext = SessionFeatureExtractor()
    snap = None
    for ev in events[:-1]:
        ext.ingest_event(ev)
        if ev["eventid"] == "cowrie.session.params":
            snap = ext.capture_s3_snapshot(boundary_event="cowrie.session.params")
            break
    assert snap is not None
    runtime_v4 = ext.extract_s3_precmd_features(schema_version="s3_precmd_v4")
    assert runtime_v4 == offline

    eng = DecisionEngine(db_path=tmp_path / "gk_v4.db", salt="v4-salt")
    eng.decide(
        session_id="v4-sess-1",
        source_ip="198.51.100.77",
        stage="S3",
        features=snap["features"],
        event_seq=snap["event_seq"],
        boundary_event=snap["boundary_event"],
        ordering_guarantee=snap["ordering_guarantee"],
    )
    stored = eng.get_s3_snapshot("v4-sess-1")
    assert stored is not None
    assert s3_precmd_dict(stored["features"], schema_version="s3_precmd_v4") == offline
    assert "Sup3r$ecret13" not in json.dumps(stored)


def test_v4_pipeline_reproducibility_and_no_test_leakage(tmp_path: Path) -> None:
    v2_dir, v3_dir, v4_dir = tmp_path / "v2", tmp_path / "v3", tmp_path / "v4"
    v2_path, v3_path = tmp_path / "v2.json", tmp_path / "v3.json"

    X2_init = np.tile(np.array([[10, 1, 0, 1, 0, 0, 4, 6, 4, 1, 0, 0], [10, 1, 0, 0, 0, 1, 3, 4, 3, 1, 0, 0]], dtype=np.float64), (30, 1))
    y_init = np.tile(np.array([1, 0], dtype=np.int64), 30)
    save_candidate_model(NumpyGradientBoostingClassifier(n_estimators=4, max_depth=2, min_samples_leaf=5).fit(X2_init, y_init), v2_path)

    X3_init = np.tile(np.array([[4, 6, 4, 1, 15, 6, 1, 0, 1, 1, 0, 0, 0, 8, 0, 0], [3, 4, 3, 1, 11, 3, 1, 0, 1, 1, 0, 0, 0, 13, 0, 0]], dtype=np.float64), (30, 1))
    save_recovery_model(SchemaGradientBoostingModel(n_estimators=4, max_depth=2, min_samples_leaf=5).fit(X3_init, y_init), v3_path)

    def _build_split(sp: str, day: str, n: int, flip: bool = False) -> None:
        r2, r3, r4 = [], [], []
        for i in range(n):
            pos = int((i % 3 == 0) if not flip else (i % 3 != 0))
            skey = f"{sp}_{i}"
            vid = f"vis_{sp}_{i // 2}"
            fam_flag = 1 if i % 2 == 0 else 0
            r2.append({
                "session_key": skey, "visitor_id": vid, "identity_status": "ATTRIBUTED",
                "day": day, "schema_version": S3_PRECMD_SCHEMA_VERSION,
                "s1_ver_len": 12 if fam_flag else 10, "s1_has_hassh": 1,
                "s1_is_openssh": 0, "s1_is_libssh": fam_flag, "s1_is_paramiko": 0, "s1_is_go": 1 - fam_flag,
                "s1_kex_count": 7 if pos else 4, "s1_cipher_count": 6, "s1_mac_count": 4, "s1_comp_count": 1,
                "s2_failed_logins": 0, "pre_pty": 0,
                "v_full": pos, "distinct_cmd_count": 6 if pos else 1, "has_transfer": 0, "has_tcpip": 0, "cutoff_event": "cowrie.command.input",
            })
            r3.append({
                "session_key": skey, "visitor_id": vid, "identity_status": "ATTRIBUTED",
                "day": day, "schema_version": S3_PRECMD_V3_SCHEMA_VERSION,
                "s1_kex_count": 7 if pos else 4, "s1_cipher_count": 6, "s1_mac_count": 4, "s1_comp_count": 1,
                "s1_algo_sum": 18 if pos else 15, "s1_key_alg_count": 8 if pos else 4,
                "s1_has_aead": 1, "s1_has_legacy_cipher": 0, "s1_has_curve25519": 1, "s1_has_etm_mac": 1, "s1_has_zlib": 0,
                "s2_failed_logins": 0, "s2_empty_password": 0, "s2_pw_len": 8 if pos else 13,
                "pre_pty": 0, "s3_has_client_var": 0,
                "v_full": pos, "distinct_cmd_count": 6 if pos else 1, "has_transfer": 0, "has_tcpip": 0, "cutoff_event": "cowrie.command.input",
            })
            r4.append({
                "session_key": skey, "visitor_id": vid, "identity_status": "ATTRIBUTED",
                "day": day, "schema_version": S3_PRECMD_V4_SCHEMA_VERSION,
                "s1_kex_count": 7 if pos else 4, "s1_cipher_count": 6, "s1_mac_count": 4, "s1_comp_count": 1,
                "s1_algo_sum": 18 if pos else 15, "s1_key_alg_count": 8 if pos else 4,
                "s1_has_aead": 1, "s1_has_legacy_cipher": 1 - pos, "s1_has_curve25519": 1, "s1_has_etm_mac": 1, "s1_has_zlib": 0,
                "s1_has_ext_info": pos, "s1_has_kex_strict": pos, "s1_has_rsa_sha2": 1, "s1_prefers_curve25519": 1 - pos,
                "s1_prefers_ctr": 0, "s1_prefers_gcm": 1, "s1_prefers_chacha": 0,
                "s1_aead_ratio_pct": 66 if pos else 33, "s1_etm_ratio_pct": 100 if pos else 50, "s1_modern_key_ratio_pct": 80 if pos else 40,
                "s2_failed_logins": 0, "s2_has_failed": 0, "s2_empty_password": 0,
                "s2_pw_classes": 3 if pos else 1, "s2_pw_digits_only": 0, "s2_pw_alpha_lower_only": pos,
                "s2_pw_has_upper": pos, "s2_pw_has_digit": 1 - pos, "s2_pw_has_sym": 0,
                "s2_pw_len_bin": 2 if pos else 4, "s2_pw_ge_12": 1 - pos,
                "pre_pty": 0, "s3_has_client_var": 0,
                "v_full": pos, "distinct_cmd_count": 6 if pos else 1, "has_transfer": 0, "has_tcpip": 0, "cutoff_event": "cowrie.command.input",
            })
        _write_rows_parquet(r2, v2_dir / f"{sp}_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
        _write_rows_parquet(r3, v3_dir / f"{sp}_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
        _write_rows_parquet(r4, v4_dir / f"{sp}_{S3_PRECMD_V4_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V4_SCHEMA_VERSION)

    _build_split("train", "2025-07-07", 90, False)
    _build_split("validation", "2025-08-03", 60, False)
    _build_split("test", "2025-08-09", 60, False)

    rep1 = run_v4_experiment(
        v4_dataset_dir=v4_dir, v2_dataset_dir=v2_dir, v3_dataset_dir=v3_dir,
        v2_candidate_path=v2_path, v3_candidate_path=v3_path,
        v4_models_dir=tmp_path / "m1", results_dir=tmp_path / "res1", n_boot=20, verify_repo_frozen=False,
    )
    _build_split("test", "2025-08-09", 60, True)
    rep2 = run_v4_experiment(
        v4_dataset_dir=v4_dir, v2_dataset_dir=v2_dir, v3_dataset_dir=v3_dir,
        v2_candidate_path=v2_path, v3_candidate_path=v3_path,
        v4_models_dir=tmp_path / "m2", results_dir=tmp_path / "res2", n_boot=20, verify_repo_frozen=False,
    )
    m1 = load_v4_model(tmp_path / "m1" / "selected_candidate.json")
    m2 = load_v4_model(tmp_path / "m2" / "selected_candidate.json")
    assert rep1["selection"]["selected_candidate"] == rep2["selection"]["selected_candidate"]
    assert m1.platt_calibrator == m2.platt_calibrator
    assert m1.to_dict() == m2.to_dict()
    rows_probe = [s3_precmd_dict(dict(zip(S3_PRECMD_V4_FEATURES, [5] * 34)), schema_version="s3_precmd_v4")]
    assert score_v4_model_rows(m1, rows_probe) == pytest.approx(score_v4_model_rows(m2, rows_probe), abs=1e-7)


def test_frozen_v1_v2_v3_artifacts_untouched() -> None:
    expected = {
        PROJECT_ROOT / "models" / "model_s3.json": EXPECTED_ORIGINAL_MODEL_SHA256,
        PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2" / "selected_candidate.json": "0e31cb2e9122783996f27b3ee6ccaabd5cd9ca60de5ad726492d8bcfe70905c1",
        PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v3" / "selected_candidate.json": "6eeeedf813cf59e82328bea55c130eda243cf15b00f99bd900eade2296c43e83",
    }
    for p, h in expected.items():
        if p.is_file():
            assert hashlib.sha256(p.read_bytes()).hexdigest() == h
