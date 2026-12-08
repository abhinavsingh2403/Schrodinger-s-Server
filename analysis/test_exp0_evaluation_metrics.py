"""Automated tests for genuine empirical Stage S3 evaluation pipeline."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import duckdb
import pytest

from analysis.exp0_evaluation_metrics import (
    DEFAULT_MODEL_PATH,
    S3_FEATURES,
    compute_precision_recall_curve,
    evaluate_s3_from_records,
    evaluate_s3_pipeline,
    evaluate_scorer_over_budgets,
    load_records_from_path,
    load_s3_model_artifact,
    main as eval_main,
    plot_precision_recall_curves,
    validate_and_prepare_s3_records,
)
from gatekeeper.features import stage_vector


def _make_record(
    *,
    idx: int,
    label: int,
    cnt_client_version: int = 1,
    cnt_client_kex: int = 1,
    cnt_client_fingerprint: int = 0,
    cnt_login_failed: int = 0,
    cnt_login_success: int = 1,
    cnt_client_size: int = 0,
    cnt_client_var: int = 0,
    cnt_session_params: int = 1,
    src_ip: str | None = None,
    session: str | None = None,
    day: str | None = None,
) -> dict:
    rec = {
        "session": session or f"sess_{idx}",
        "sensor": "sensor-1",
        "src_ip": src_ip or f"198.51.100.{(idx % 200) + 1}",
        "cnt_session_connect": 1,
        "cnt_client_version": cnt_client_version,
        "cnt_client_kex": cnt_client_kex,
        "cnt_client_fingerprint": cnt_client_fingerprint,
        "cnt_login_failed": cnt_login_failed,
        "cnt_login_success": cnt_login_success,
        "cnt_client_size": cnt_client_size,
        "cnt_client_var": cnt_client_var,
        "cnt_session_params": cnt_session_params,
        "has_pty": cnt_client_size > 0,
        "cnt_command_input": 0,
        "cnt_file_download": 0,
        "cnt_file_upload": 0,
        "cnt_direct_tcpip_request": 0,
        "v_full": label,
    }
    if day is not None:
        rec["day"] = day
    return rec


def _controlled_fixture_splits() -> tuple[list[dict], list[dict]]:
    """Build deterministic disjoint train and held-out test fixtures (100 test rows, 20 positives)."""
    train: list[dict] = []
    for i in range(60):
        is_pos = 1 if i < 12 else 0
        train.append(
            _make_record(
                idx=i,
                label=is_pos,
                src_ip=f"192.0.2.{i + 1}",
                session=f"tr_{i}",
                day="2025-07-07",
                cnt_client_version=0 if is_pos else 1,
                cnt_login_failed=5 if is_pos else 0,
                cnt_client_size=1 if is_pos else 0,
                cnt_session_params=4 if is_pos else 1,
            )
        )

    test: list[dict] = []
    for i in range(100):
        is_pos = 1 if i < 20 else 0
        # Vary feature distributions across positives and negatives so score bins differ realistically.
        if is_pos and i < 10:
            rec = _make_record(
                idx=1000 + i,
                label=1,
                src_ip=f"203.0.113.{i + 1}",
                session=f"te_{i}",
                day="2025-08-09",
                cnt_client_version=0,
                cnt_login_failed=6,
                cnt_client_size=1,
                cnt_session_params=5,
            )
        elif is_pos:
            rec = _make_record(
                idx=1000 + i,
                label=1,
                src_ip=f"203.0.113.{i + 1}",
                session=f"te_{i}",
                day="2025-08-15",
                cnt_client_version=1,
                cnt_login_failed=3,
                cnt_client_size=0,
                cnt_session_params=0,
            )
        else:
            rec = _make_record(
                idx=1000 + i,
                label=0,
                src_ip=f"203.0.113.{i + 1}",
                session=f"te_{i}",
                day="2025-08-09" if i % 2 == 0 else "2025-08-15",
                cnt_client_version=1,
                cnt_login_failed=1 if i % 5 == 0 else 0,
                cnt_client_size=0,
                cnt_session_params=1,
            )
        test.append(rec)
    return train, test


def test_model_artifact_loading_and_schema_validation(tmp_path: Path) -> None:
    """Verify saved model_s3.json loads intact without retraining and rejects corrupt schemas."""
    model, meta, sha = load_s3_model_artifact(DEFAULT_MODEL_PATH)
    assert meta["stage"] == "S3"
    assert tuple(meta["features"]) == S3_FEATURES
    assert len(model.weights) == 9
    assert len(sha) == 64

    bad_model = json.loads(DEFAULT_MODEL_PATH.read_text(encoding="utf-8"))
    bad_model["features"] = ["cnt_session_connect"]  # wrong schema
    bad_path = tmp_path / "bad_model.json"
    bad_path.write_text(json.dumps(bad_model), encoding="utf-8")
    with pytest.raises(ValueError, match="feature schema mismatch"):
        load_s3_model_artifact(bad_path)

    with pytest.raises(FileNotFoundError):
        load_s3_model_artifact(tmp_path / "missing_model.json")


def test_real_metric_and_pr_curve_calculations() -> None:
    """Verify precision, recall, F1, FPR, confusion matrix, budget cap, and PR-AUC math."""
    # Exact hand-verifiable ranking: scores [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.0]
    # Labels:                        [1,   1,   0,   1,   0,   0,   0,   1,   0,   0] (4 pos, 6 neg)
    scores = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.0]
    labels = [1, 1, 0, 1, 0, 0, 0, 1, 0, 0]

    res = evaluate_scorer_over_budgets(scores, labels, budgets=[0.10, 0.20, 0.50])

    # Step precisions at positive arrivals:
    # idx 0 (TP=1/1 -> P=1.0), idx 1 (TP=2/2 -> P=1.0), idx 3 (TP=3/4 -> P=0.75), idx 7 (TP=4/8 -> P=0.50)
    # AP = (1.0 + 1.0 + 0.75 + 0.50) / 4 = 3.25 / 4 = 0.8125
    assert res["pr_auc"] == pytest.approx(0.8125, abs=1e-6)
    assert res["pr_curve"]["pr_auc_step"] == pytest.approx(0.8125, abs=1e-6)
    assert res["pr_curve"]["recalls"][0] == 0.0
    assert res["pr_curve"]["recalls"][-1] == 1.0

    b10 = res["budgets"]["10%"]
    assert b10["selected_sessions"] == 1
    assert b10["budget_respected"] is True
    assert b10["tp"] == 1.0 and b10["fp"] == 0.0 and b10["fn"] == 3.0 and b10["tn"] == 6.0
    assert b10["precision"] == 1.0
    assert b10["recall"] == 0.25

    b50 = res["budgets"]["50%"]
    assert b50["selected_sessions"] == 5
    assert b50["tp"] == 3.0 and b50["fp"] == 2.0 and b50["fn"] == 1.0 and b50["tn"] == 4.0
    assert b50["precision"] == pytest.approx(0.6, abs=1e-6)
    assert b50["recall"] == pytest.approx(0.75, abs=1e-6)
    expected_f1 = 2 * 0.6 * 0.75 / (0.6 + 0.75)
    assert b50["f1_score"] == pytest.approx(expected_f1, abs=1e-5)
    assert b50["fpr"] == pytest.approx(2.0 / 6.0, abs=1e-5)


def test_pr_curve_generation_and_no_synthetic_arrays(tmp_path: Path) -> None:
    """Ensure PR curve PNG renders strictly from computed empirical points."""
    train, test = _controlled_fixture_splits()
    out = evaluate_s3_from_records(test, train_records=train)

    curve_path = tmp_path / "curves.png"
    plot_precision_recall_curves(out, curve_path)
    assert curve_path.is_file() and curve_path.stat().st_size > 1000

    # Tamper by removing real pr_curve to prove plotter refuses to fall back to synthetic points.
    broken = json.loads(json.dumps(out))
    del broken["methods"]["LogisticRegression(C=0.01)"]["pr_curve"]
    with pytest.raises(ValueError, match="missing real computed pr_curve"):
        plot_precision_recall_curves(broken, tmp_path / "should_fail.png")


def test_input_validation_rejects_missing_features_invalid_labels_and_misalignment() -> None:
    """Verify strict rejection of missing features, NaNs, bad labels, duplicates, and misalignment."""
    valid = _make_record(idx=1, label=1)

    # Missing feature column
    bad_missing_feat = dict(valid)
    del bad_missing_feat["cnt_session_params"]
    with pytest.raises(ValueError, match="Missing required S3 feature"):
        validate_and_prepare_s3_records([bad_missing_feat])

    # None / NaN / Inf / bool feature
    for bad_val in (None, float("nan"), float("inf"), "bad", True):
        bad_row = dict(valid)
        bad_row["cnt_client_kex"] = bad_val
        with pytest.raises(ValueError, match="invalid or missing value"):
            validate_and_prepare_s3_records([bad_row])

    # Invalid labels
    for bad_lbl in (None, 2, -1, 0.5, "1"):
        bad_row = dict(valid)
        bad_row["v_full"] = bad_lbl
        with pytest.raises(ValueError, match="label"):
            validate_and_prepare_s3_records([bad_row])

    # Duplicate session within split
    with pytest.raises(ValueError, match="duplicate session"):
        validate_and_prepare_s3_records([valid, dict(valid)])

    # Score/label length mismatch
    with pytest.raises(ValueError, match="length mismatch"):
        evaluate_scorer_over_budgets([0.5, 0.2], [1], budgets=[0.10])

    # Empty input
    with pytest.raises(ValueError, match="empty"):
        validate_and_prepare_s3_records([])


def test_split_isolation_and_no_train_val_substitution(tmp_path: Path) -> None:
    """Enforce split IP/session/temporal isolation and reject train/val files as held-out test."""
    train, test = _controlled_fixture_splits()

    # Source IP leakage across train and test
    leaky_test = [dict(r) for r in test]
    leaky_test[0]["src_ip"] = train[0]["src_ip"]
    with pytest.raises(ValueError, match="IP leakage detected"):
        evaluate_s3_from_records(leaky_test, train_records=train)

    # Session ID overlap
    leaky_sess_test = [dict(r) for r in test]
    leaky_sess_test[0]["session"] = train[0]["session"]
    with pytest.raises(ValueError, match="Session ID leakage"):
        evaluate_s3_from_records(leaky_sess_test, train_records=train)

    # Test record carrying a training day must fail
    bad_day_test = [dict(r) for r in test]
    bad_day_test[0]["day"] = "2025-07-07"
    with pytest.raises(ValueError, match="train/validation calendar days"):
        evaluate_s3_from_records(bad_day_test, train_records=train)

    # Refusing train.parquet / val.parquet as --test-data
    for forbidden in ("train.parquet", "val.parquet"):
        p = tmp_path / forbidden
        p.write_text("placeholder", encoding="utf-8")
        with pytest.raises(ValueError, match="Refusing to evaluate held-out test metrics"):
            load_records_from_path(p, expected_split="test")


def test_no_synthetic_fallback_and_missing_event_prefix_fail_closed(tmp_path: Path) -> None:
    """Verify pipeline fails closed when held-out test or required event-prefix data is missing."""
    missing_test = tmp_path / "does_not_exist_test.parquet"
    with pytest.raises(FileNotFoundError, match="Missing required test dataset"):
        evaluate_s3_pipeline(test_path=missing_test)

    # CLI exits non-zero and writes zero artifacts when test dataset does not exist.
    out_dir = tmp_path / "out_none"
    rc = eval_main(["--test-data", str(missing_test), "--output-dir", str(out_dir)])
    assert rc == 1
    assert not (out_dir / "evaluation_metrics.json").exists()
    assert not (out_dir / "curves.png").exists()

    # Missing event-prefix dataset: skipped explicitly by default, raises when required.
    train, test = _controlled_fixture_splits()
    missing_prefix = tmp_path / "missing_prefix_dir"
    res = evaluate_s3_from_records(
        test, train_records=train, event_prefix_path=missing_prefix, require_event_prefix=False
    )
    assert res["controls"]["event_prefix_check"]["status"] == "SKIPPED_MISSING_DATASET"
    assert "event_prefix_s3_evaluation" in res["controls"]["skipped_evaluations"]

    with pytest.raises(FileNotFoundError, match="Strict event-prefix S3 dataset is unavailable"):
        evaluate_s3_from_records(
            test, train_records=train, event_prefix_path=missing_prefix, require_event_prefix=True
        )


def test_end_to_end_parquet_pipeline_determinism_baselines_and_controls(tmp_path: Path) -> None:
    """Run full CLI pipeline twice on Parquet fixture and verify determinism, controls, and model immutability."""
    before_sha = hashlib.sha256(DEFAULT_MODEL_PATH.read_bytes()).hexdigest()
    train, test = _controlled_fixture_splits()

    train_pq = tmp_path / "exp0_train.parquet"
    test_pq = tmp_path / "exp0_test.parquet"

    train_jsonl = tmp_path / "train.jsonl"
    test_jsonl = tmp_path / "test.jsonl"
    train_jsonl.write_text("\n".join(json.dumps(r) for r in train) + "\n", encoding="utf-8")
    test_jsonl.write_text("\n".join(json.dumps(r) for r in test) + "\n", encoding="utf-8")

    conn = duckdb.connect()
    try:
        conn.execute(f"COPY (SELECT * FROM read_json_auto('{train_jsonl.as_posix()}')) TO '{train_pq.as_posix()}' (FORMAT PARQUET)")
        conn.execute(f"COPY (SELECT * FROM read_json_auto('{test_jsonl.as_posix()}')) TO '{test_pq.as_posix()}' (FORMAT PARQUET)")
    finally:
        conn.close()

    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    for out_dir in (out1, out2):
        rc = eval_main(
            [
                "--test-data",
                str(test_pq),
                "--train-data",
                str(train_pq),
                "--output-dir",
                str(out_dir),
            ]
        )
        assert rc == 0

    data1 = json.loads((out1 / "evaluation_metrics.json").read_text(encoding="utf-8"))
    data2 = json.loads((out2 / "evaluation_metrics.json").read_text(encoding="utf-8"))

    # Deterministic outputs (excluding wall-clock timestamp)
    assert data1["methods"] == data2["methods"]
    assert data1["controls"] == data2["controls"]
    assert data1["metadata"]["synthetic_data_used"] is False
    assert data1["metadata"]["evaluated_sessions"] == 100
    assert data1["metadata"]["total_positives"] == 20

    # Verify exact baselines & leakage controls computed on identical held-out sessions
    for required_method in (
        "LogisticRegression(C=0.01)",
        "LogisticRegression_ablate_session_params",
        "LogisticRegression_ablate_volume_counters",
        "NegativeActivity_label_free",
        "NegativeActivity_no_volume",
        "R6_failed_logins",
        "R2_pty_requested",
        "R1_login_success",
        "R5_rarity",
        "R7_decision_tree",
        "R0_random",
        "TrainShuffleControl_LR",
    ):
        assert required_method in data1["methods"]
        entry = data1["methods"][required_method]
        assert entry["pr_auc"] == entry["pr_curve"]["pr_auc_step"]
        for b_key, b_pct in (("1%", 0.01), ("5%", 0.05), ("10%", 0.10), ("20%", 0.20)):
            b = entry["budgets"][b_key]
            assert b["budget_respected"] is True
            assert b["selected_sessions"] == math.ceil(b_pct * 100)
            cm = b["confusion_matrix"]
            assert cm["TP"] + cm["FP"] == pytest.approx(b["selected_sessions"], abs=1e-3)
            assert cm["TP"] + cm["FN"] == 20.0
            assert cm["FP"] + cm["TN"] == 80.0

    # Verify stage_vector order matches saved model features directly
    model, _, _ = load_s3_model_artifact(DEFAULT_MODEL_PATH)
    expected_ml_scores = model.predict_proba([stage_vector("S3", r) for r in test])
    direct_eval = evaluate_scorer_over_budgets(expected_ml_scores, [r["v_full"] for r in test])
    assert data1["methods"]["LogisticRegression(C=0.01)"]["pr_auc"] == direct_eval["pr_auc"]
    assert (
        data1["methods"]["LogisticRegression(C=0.01)"]["budgets"]["10%"]["recall"]
        == direct_eval["budgets"]["10%"]["recall"]
    )

    assert (out1 / "curves.png").is_file()
    assert hashlib.sha256(DEFAULT_MODEL_PATH.read_bytes()).hexdigest() == before_sha
