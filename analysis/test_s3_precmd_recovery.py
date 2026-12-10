"""Sprint 17 regression tests for `s3_precmd_v3` schema, cutoff parity, calibration, and recovery pipeline."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from analysis.s3_precmd_dataset import _write_rows_parquet
from analysis.s3_precmd_recovery import (
    HybridBlendModel,
    SchemaGradientBoostingModel,
    SchemaLogisticModel,
    SchemaRandomForestModel,
    V3_SAFE_DISCRETE_FEATURES,
    load_recovery_model,
    run_recovery_pipeline,
    save_recovery_model,
    score_recovery_model_rows,
)
from analysis.s3_precmd_validation import EXPECTED_ORIGINAL_MODEL_SHA256
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import SessionFeatureExtractor, extract_precmd_s3_session
from gatekeeper.features import (
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    S3_PRECMD_V3_FEATURE_SPECS,
    S3_PRECMD_V3_FEATURES,
    S3_PRECMD_V3_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    s3_precmd_dict,
    s3_precmd_vector,
    validate_s3_precmd_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_v3_events(
    sid: str = "rec-sess-1",
    *,
    password: str | None = "secret99",
    include_var_before: bool = True,
    include_pty_before: bool = True,
    include_post_cutoff_mutations: bool = True,
) -> list[dict]:
    login_ev: dict = {
        "eventid": "cowrie.login.success",
        "session": sid,
        "sensor": "senA",
        "username": "root",
        "ts": "2025-08-03 10:00:01.000000",
    }
    if password is not None:
        login_ev["password"] = password

    events: list[dict] = [
        {"eventid": "cowrie.session.connect", "session": sid, "sensor": "senA", "src_ip": "198.51.100.42", "ts": "2025-08-03 10:00:00.000000"},
        {"eventid": "cowrie.client.version", "session": sid, "sensor": "senA", "version": "SSH-2.0-libssh2_1.11.0", "ts": "2025-08-03 10:00:00.010000"},
        {
            "eventid": "cowrie.client.kex",
            "session": sid,
            "sensor": "senA",
            "hassh": "abcd1234",
            "kexAlgs": '["curve25519-sha256", "diffie-hellman-group14-sha256"]',
            "keyAlgs": "ssh-ed25519,rsa-sha2-512,rsa-sha2-256",
            "encCS": "aes128-gcm@openssh.com,aes128-cbc",
            "macCS": "hmac-sha2-256-etm@openssh.com",
            "compCS": "none,zlib@openssh.com",
            "ts": "2025-08-03 10:00:00.020000",
        },
        {"eventid": "cowrie.login.failed", "session": sid, "sensor": "senA", "username": "root", "password": "bad", "ts": "2025-08-03 10:00:00.500000"},
        login_ev,
    ]
    if include_pty_before:
        events.append({"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 80, "height": 24, "ts": "2025-08-03 10:00:01.100000"})
    if include_var_before:
        events.append({"eventid": "cowrie.client.var", "session": sid, "sensor": "senA", "name": "LANG", "value": "C.UTF-8", "ts": "2025-08-03 10:00:01.200000"})
    events.append({"eventid": "cowrie.session.params", "session": sid, "sensor": "senA", "arch": "linux-x64-lsb", "ts": "2025-08-03 10:00:01.300000"})

    events.append({"eventid": "cowrie.command.input", "session": sid, "sensor": "senA", "input": "uname -a", "ts": "2025-08-03 10:00:02.000000"})
    if include_post_cutoff_mutations:
        events.extend([
            {"eventid": "cowrie.client.kex", "session": sid, "sensor": "senA", "kexAlgs": "['k1']", "keyAlgs": "['ssh-rsa']", "encCS": "['aes128-ctr']", "macCS": "['hmac-sha1']", "compCS": "['none']", "ts": "2025-08-03 10:00:02.100000"},
            {"eventid": "cowrie.login.failed", "session": sid, "sensor": "senA", "username": "admin", "ts": "2025-08-03 10:00:02.200000"},
            {"eventid": "cowrie.login.success", "session": sid, "sensor": "senA", "username": "root", "password": "", "ts": "2025-08-03 10:00:02.300000"},
            {"eventid": "cowrie.client.size", "session": sid, "sensor": "senA", "width": 100, "height": 40, "ts": "2025-08-03 10:00:02.400000"},
            {"eventid": "cowrie.client.var", "session": sid, "sensor": "senA", "name": "TERM", "value": "xterm", "ts": "2025-08-03 10:00:02.500000"},
        ])
    events.append({"eventid": "cowrie.session.closed", "session": sid, "sensor": "senA", "ts": "2025-08-03 10:00:05.000000"})
    return events


def test_s3_precmd_v3_schema_excludes_banner_shortcuts_and_legacy_keys() -> None:
    assert S3_PRECMD_V3_SCHEMA_VERSION == "s3_precmd_v3"
    validate_s3_precmd_schema("s3_precmd_v3")
    validate_s3_precmd_schema("s3_precmd_v2")
    assert len(S3_PRECMD_V3_FEATURES) == 16
    assert set(S3_PRECMD_V3_FEATURE_SPECS.keys()) == set(S3_PRECMD_V3_FEATURES)
    for banner_key in ("s1_ver_len", "s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go"):
        assert banner_key not in S3_PRECMD_V3_FEATURES
    assert not (set(S3_PRECMD_V3_FEATURES) & set(STAGE_ALLOWED_FEATURES["S3"]))
    for feat, spec in S3_PRECMD_V3_FEATURE_SPECS.items():
        assert spec["prospective_safe"] is True
        assert spec["dtype"] == "int"


def test_s3_precmd_v3_cutoff_and_capability_extraction() -> None:
    res = extract_precmd_s3_session(
        _make_v3_events(password="secret99", include_var_before=False, include_pty_before=False, include_post_cutoff_mutations=True),
        schema_version=S3_PRECMD_V3_SCHEMA_VERSION,
    )
    assert res["eligible"] is True
    f = res["features"]
    assert list(f.keys()) == list(S3_PRECMD_V3_FEATURES)
    assert f["s1_kex_count"] == 2
    assert f["s1_cipher_count"] == 2
    assert f["s1_mac_count"] == 1
    assert f["s1_comp_count"] == 2
    assert f["s1_algo_sum"] == 7
    assert f["s1_key_alg_count"] == 3
    assert f["s1_has_aead"] == 1
    assert f["s1_has_legacy_cipher"] == 1
    assert f["s1_has_curve25519"] == 1
    assert f["s1_has_etm_mac"] == 1
    assert f["s1_has_zlib"] == 1
    assert f["s2_failed_logins"] == 1
    assert f["s2_empty_password"] == 0
    assert f["s2_pw_len"] == len("secret99")
    # Post-cutoff size/var/empty-pw/kex must be ignored
    assert f["pre_pty"] == 0
    assert f["s3_has_client_var"] == 0

    # Empty password pre-cutoff and missing password key (e.g. pubkey auth)
    res_empty = extract_precmd_s3_session(_make_v3_events(password="", include_post_cutoff_mutations=False), schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    assert res_empty["features"]["s2_empty_password"] == 1
    assert res_empty["features"]["s2_pw_len"] == 0

    res_none = extract_precmd_s3_session(_make_v3_events(password=None, include_post_cutoff_mutations=False), schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    assert res_none["features"]["s2_empty_password"] == 0
    assert res_none["features"]["s2_pw_len"] == 0


def test_offline_runtime_and_snapshot_feature_parity(tmp_path: Path) -> None:
    events = _make_v3_events(password="hunter222", include_var_before=True, include_pty_before=True, include_post_cutoff_mutations=True)
    offline = extract_precmd_s3_session(events, schema_version=S3_PRECMD_V3_SCHEMA_VERSION)["features"]

    ext = SessionFeatureExtractor()
    for ev in events[:-1]:  # stop just before session.closed
        ext.ingest_event(ev)
        if ev["eventid"] == "cowrie.session.params":
            snap = ext.capture_s3_snapshot(boundary_event="cowrie.session.params")
            break
    runtime_v3 = ext.extract_s3_precmd_features(schema_version=S3_PRECMD_V3_SCHEMA_VERSION)
    assert runtime_v3 == offline

    # Gatekeeper snapshot persistence preserves all v3 features & never stores plaintext password
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt="test-salt")
    engine.decide(
        session_id="rec-sess-1",
        source_ip="198.51.100.42",
        stage="S3",
        features=snap["features"],
        event_seq=snap["event_seq"],
        boundary_event=snap["boundary_event"],
        ordering_guarantee=snap["ordering_guarantee"],
    )
    stored = engine.get_s3_snapshot("rec-sess-1")
    assert stored is not None
    assert s3_precmd_dict(stored["features"], schema_version=S3_PRECMD_V3_SCHEMA_VERSION) == offline
    assert "hunter222" not in json.dumps(stored)


def test_recovery_models_serialization_and_determinism(tmp_path: Path) -> None:
    rng = np.random.default_rng(123)
    n = 160
    X = np.zeros((n, len(S3_PRECMD_V3_FEATURES)), dtype=np.float64)
    X[:, 0] = rng.integers(2, 10, size=n)  # s1_kex_count
    X[:, 4] = X[:, 0] + rng.integers(4, 15, size=n)  # s1_algo_sum
    X[:, 5] = rng.integers(1, 12, size=n)  # s1_key_alg_count
    X[:, 13] = rng.integers(3, 15, size=n)  # s2_pw_len
    y = ((X[:, 4] >= 15) & (X[:, 13] != 13)).astype(np.int64)

    models = [
        SchemaLogisticModel(active_features=S3_PRECMD_V3_FEATURES, c_reg=0.2, class_weight="balanced").fit(X, y),
        SchemaRandomForestModel(active_features=S3_PRECMD_V3_FEATURES, n_estimators=8, max_depth=3, min_samples_leaf=5, max_features=4).fit(X, y),
        SchemaGradientBoostingModel(active_features=V3_SAFE_DISCRETE_FEATURES, n_estimators=8, learning_rate=0.1, max_depth=2, min_samples_leaf=5, l2_regularization=10.0).fit(X, y),
        HybridBlendModel(
            gbdt=SchemaGradientBoostingModel(active_features=S3_PRECMD_V3_FEATURES, n_estimators=8, max_depth=2, min_samples_leaf=5),
            rf=SchemaRandomForestModel(active_features=S3_PRECMD_V3_FEATURES, n_estimators=8, max_depth=3, min_samples_leaf=5),
            alpha_gbdt=0.6,
        ).fit(X, y),
    ]
    for idx, m in enumerate(models):
        m.platt_calibrator = {"intercept": -0.35, "slope": 1.1}
        p = tmp_path / f"cand_{idx}.json"
        save_recovery_model(m, p)
        loaded = load_recovery_model(p)
        assert loaded.predict_raw_proba(X[:20]) == pytest.approx(m.predict_raw_proba(X[:20]), abs=1e-7)
        assert loaded.predict_proba(X[:20]) == pytest.approx(m.predict_proba(X[:20]), abs=1e-7)
        dicts = [s3_precmd_dict(dict(zip(S3_PRECMD_V3_FEATURES, row)), schema_version=S3_PRECMD_V3_SCHEMA_VERSION) for row in X[:5]]
        assert score_recovery_model_rows(loaded, dicts) == pytest.approx(loaded.predict_proba(X[:5]), abs=1e-7)


def test_recovery_pipeline_calibration_does_not_touch_test_labels(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    v2_dir = tmp_path / "v2"
    v3_dir = tmp_path / "v3"
    v2_cand_path = tmp_path / "v2_selected.json"

    # Build a minimal valid Sprint 13 v2 candidate file
    from analysis.s3_precmd_candidates import NumpyGradientBoostingClassifier, save_candidate_model
    X_init = np.tile(np.array([[10, 1, 0, 1, 0, 0, 4, 6, 4, 1, 0, 0], [10, 1, 0, 0, 0, 1, 3, 4, 3, 1, 0, 0]], dtype=np.float64), (30, 1))
    y_init = np.tile(np.array([1, 0], dtype=np.int64), 30)
    v2_m = NumpyGradientBoostingClassifier(n_estimators=4, max_depth=2, min_samples_leaf=5).fit(X_init, y_init)
    save_candidate_model(v2_m, v2_cand_path)

    def _make_split_pair(split_name: str, day: str, n_rows: int, flip_test_labels: bool = False) -> None:
        r2, r3 = [], []
        for i in range(n_rows):
            pos = int((i % 3 == 0) if not flip_test_labels else (i % 3 != 0))
            skey = f"{split_name}_sess_{i}"
            vid = f"vis_{split_name}_{i // 2}"
            is_lib = 1 if i % 2 == 0 else 0
            f2 = {
                "session_key": skey, "visitor_id": vid, "identity_status": "ATTRIBUTED",
                "day": day, "schema_version": S3_PRECMD_SCHEMA_VERSION,
                "s1_ver_len": 12 if is_lib else 10, "s1_has_hassh": 1,
                "s1_is_openssh": 0, "s1_is_libssh": is_lib, "s1_is_paramiko": 0, "s1_is_go": 1 - is_lib,
                "s1_kex_count": 6 if pos else 3, "s1_cipher_count": 6, "s1_mac_count": 4, "s1_comp_count": 1,
                "s2_failed_logins": 0, "pre_pty": 0,
                "v_full": pos, "distinct_cmd_count": 6 if pos else 1, "has_transfer": 0, "has_tcpip": 0, "cutoff_event": "cowrie.command.input",
            }
            f3 = {
                "session_key": skey, "visitor_id": vid, "identity_status": "ATTRIBUTED",
                "day": day, "schema_version": S3_PRECMD_V3_SCHEMA_VERSION,
                "s1_kex_count": 6 if pos else 3, "s1_cipher_count": 6, "s1_mac_count": 4, "s1_comp_count": 1,
                "s1_algo_sum": 17 if pos else 14, "s1_key_alg_count": 8 if pos else 3,
                "s1_has_aead": 1, "s1_has_legacy_cipher": 0, "s1_has_curve25519": 1, "s1_has_etm_mac": 1, "s1_has_zlib": 0,
                "s2_failed_logins": int(rng.integers(0, 2)), "s2_empty_password": 0, "s2_pw_len": 8 if pos else 13,
                "pre_pty": 0, "s3_has_client_var": 0,
                "v_full": pos, "distinct_cmd_count": 6 if pos else 1, "has_transfer": 0, "has_tcpip": 0, "cutoff_event": "cowrie.command.input",
            }
            r2.append(f2)
            r3.append(f3)
        _write_rows_parquet(r2, v2_dir / f"{split_name}_{S3_PRECMD_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_SCHEMA_VERSION)
        _write_rows_parquet(r3, v3_dir / f"{split_name}_{S3_PRECMD_V3_SCHEMA_VERSION}.parquet", schema_version=S3_PRECMD_V3_SCHEMA_VERSION)

    _make_split_pair("train", "2025-07-07", 90, False)
    _make_split_pair("validation", "2025-08-03", 60, False)
    _make_split_pair("test", "2025-08-09", 60, False)

    rep1 = run_recovery_pipeline(
        v3_dataset_dir=v3_dir, v2_dataset_dir=v2_dir, v2_candidate_path=v2_cand_path,
        v3_models_dir=tmp_path / "m1", results_dir=tmp_path / "r1", n_boot=20, verify_repo_frozen=False,
    )
    # Flip test labels and rerun: model + validation calibrator must be byte-identical
    _make_split_pair("test", "2025-08-09", 60, True)
    rep2 = run_recovery_pipeline(
        v3_dataset_dir=v3_dir, v2_dataset_dir=v2_dir, v2_candidate_path=v2_cand_path,
        v3_models_dir=tmp_path / "m2", results_dir=tmp_path / "r2", n_boot=20, verify_repo_frozen=False,
    )
    m1 = load_recovery_model(tmp_path / "m1" / "selected_candidate.json")
    m2 = load_recovery_model(tmp_path / "m2" / "selected_candidate.json")
    assert rep1["selection"]["selected_candidate"] == rep2["selection"]["selected_candidate"]
    assert m1.platt_calibrator == m2.platt_calibrator
    assert m1.to_dict()["components"] == m2.to_dict()["components"] if "components" in m1.to_dict() else m1.to_dict() == m2.to_dict()


def test_sprint18_audit_brier_decomposition_and_budget_audit() -> None:
    from analysis.exp0_evaluation_metrics import compute_calibration_metrics
    from analysis.exp0_rules import pr_auc_score
    from analysis.s3_precmd_v3_audit import audit_evaluation_correctness, audit_operational_budgets

    y_tr = np.array([1, 1, 0, 0, 0, 0], dtype=np.int64)  # prev = 1/3
    y_va = np.array([1, 0, 0, 0], dtype=np.int64)
    y_te = np.array([1, 0, 0, 0, 0, 0, 0, 0, 0, 0], dtype=np.int64)  # prev = 0.1
    p_train = float(np.mean(y_tr))
    p_test = float(np.mean(y_te))
    const_brier = compute_calibration_metrics([p_train] * len(y_te), y_te.tolist())["brier_score"]
    v2_sc = [0.9, 0.2, 0.2, 0.2, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]
    v3_cal = [0.95, 0.3, 0.05, 0.05, 0.02, 0.02, 0.01, 0.01, 0.01, 0.01]
    fake_eval = {
        "heldout_test_baselines": {"Baseline_constant_prevalence": {"calibration": {"brier_score": const_brier}}},
        "heldout_test_models": {
            "Frozen_Sprint13_V2_GBDT": {"pr_auc": pr_auc_score(v2_sc, y_te.tolist())},
            "V3_Full_Blend_0.6G_0.4R": {"pr_auc": pr_auc_score(v3_cal, y_te.tolist())},
        },
    }
    res = audit_evaluation_correctness(
        y_tr=y_tr, y_va=y_va, y_te=y_te,
        v2_te_scores=v2_sc, v3_te_raw=v3_cal, v3_te_cal=v3_cal, v3_va_raw=v3_cal[:4],
        rec_eval=fake_eval,
    )
    assert res["constant_train_prev_brier"]["matches_exact"] is True
    assert abs(res["constant_train_prev_brier"]["irreducible_test_variance_p_1minusp"] - p_test * (1.0 - p_test)) <= 1e-6
    assert res["pr_auc_independent_verification"]["v2_matches_reported"] is True
    assert res["pr_auc_independent_verification"]["v3_matches_reported"] is True

    rows_te = [{"session_key": f"s-{i}"} for i in range(len(y_te))]
    b_res = audit_operational_budgets(
        y_te=y_te, rows_te3=rows_te, v2_scores=v2_sc, v3_cal_scores=v3_cal, v3_safe_cal_scores=v2_sc
    )
    assert b_res["Selected_V3_Calibrated"]["budgets"]["10%"]["selected_sessions"] == 1
    assert b_res["Selected_V3_Calibrated"]["budgets"]["10%"]["tp"] == 1.0


def test_frozen_historical_artifacts_unchanged() -> None:
    orig_path = PROJECT_ROOT / "models" / "model_s3.json"
    v2_path = PROJECT_ROOT / "models" / "candidates" / "s3_precmd_v2" / "selected_candidate.json"
    if orig_path.is_file():
        assert hashlib.sha256(orig_path.read_bytes()).hexdigest() == EXPECTED_ORIGINAL_MODEL_SHA256
    if v2_path.is_file():
        assert hashlib.sha256(v2_path.read_bytes()).hexdigest() == "0e31cb2e9122783996f27b3ee6ccaabd5cd9ca60de5ad726492d8bcfe70905c1"
