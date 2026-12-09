"""Sprint 13 tests for `s3_precmd_v2` candidate models, selection isolation, artifacts, and metrics."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pytest

from analysis.s3_precmd_candidates import (
    CandidateLogisticModel,
    NumpyGradientBoostingClassifier,
    NumpyRandomForestClassifier,
    evaluate_baselines_s3_precmd,
    load_candidate_model,
    load_precmd_parquet_split,
    records_to_matrix,
    run_candidate_experiment,
    save_candidate_model,
)
from gatekeeper.features import S3_PRECMD_FEATURES, S3_PRECMD_SCHEMA_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ORIG_MODEL_PATH = PROJECT_ROOT / "models" / "model_s3.json"


def _make_split_rows(
    prefix: str,
    n: int,
    *,
    day: str,
    seed: int,
    pos_prob_high: float = 0.85,
) -> list[dict]:
    rng = np.random.default_rng(seed)
    rows: list[dict] = []
    for i in range(n):
        is_libssh = int(rng.random() < 0.30)
        is_go = 0 if is_libssh else 1
        kex = 11 if is_libssh else int(rng.integers(4, 7))
        cip = 8 if is_libssh else 12
        mac = 6 if is_libssh else 4
        comp = 2 if is_libssh else 1
        ver_len = 22 if is_libssh else 10
        failed = int(rng.integers(0, 3)) if (is_libssh and rng.random() < 0.3) else 0
        pre_pty = 1 if (is_libssh and rng.random() < 0.2) else 0
        p = pos_prob_high if is_libssh else 0.08
        lbl = int(rng.random() < p)
        rows.append({
            "session_key": f"{prefix}_sess_{i}",
            "visitor_id": f"vis_{prefix}_{i}",
            "identity_status": "ATTRIBUTED",
            "day": day,
            "schema_version": S3_PRECMD_SCHEMA_VERSION,
            "s1_ver_len": ver_len,
            "s1_has_hassh": 1,
            "s1_is_openssh": 0,
            "s1_is_libssh": is_libssh,
            "s1_is_paramiko": 0,
            "s1_is_go": is_go,
            "s1_kex_count": kex,
            "s1_cipher_count": cip,
            "s1_mac_count": mac,
            "s1_comp_count": comp,
            "s2_failed_logins": failed,
            "pre_pty": pre_pty,
            "v_full": lbl,
            "distinct_cmd_count": 6 if lbl else 1,
            "has_transfer": 0,
            "has_tcpip": 0,
            "cutoff_event": "cowrie.command.input",
        })
    return rows


def _write_parquet(rows: list[dict], pq_path: Path) -> None:
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = pq_path.with_suffix(".tmp.jsonl")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT * FROM read_ndjson_auto('{tmp.as_posix()}')) TO '{pq_path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
        if tmp.exists():
            tmp.unlink()


def test_only_12_features_no_labels_and_rejects_legacy_columns(tmp_path: Path) -> None:
    """Feature matrix uses only the 12 s3_precmd_v2 features; legacy aggregate keys or mismatched schemas fail."""
    rows = _make_split_rows("tr", 20, day="2025-07-07", seed=1)
    X, y = records_to_matrix(rows)
    assert X.shape == (20, 12)
    assert len(S3_PRECMD_FEATURES) == 12
    assert set(y.tolist()).issubset({0, 1})

    # Even if an adversarial high-magnitude 'v_full' or 'cnt_session_params' existed, X relies strictly on S3_PRECMD_FEATURES.
    bad_pq = tmp_path / "bad_legacy.parquet"
    rows_legacy = [{**r, "cnt_session_params": 99} for r in rows]
    _write_parquet(rows_legacy, bad_pq)
    with pytest.raises(ValueError, match="legacy aggregate columns"):
        load_precmd_parquet_split(bad_pq)

    bad_ver = [{**rows[0], "schema_version": "s3_snapshot_v1"}]
    with pytest.raises(ValueError, match="schema_version mismatch"):
        records_to_matrix(bad_ver)


def test_preprocessing_fitted_on_train_only_and_class_imbalance_handling() -> None:
    """StandardScaler parameters match X_train only; class_weight='balanced' shifts intercept upward on rare positives."""
    tr_rows = _make_split_rows("tr", 200, day="2025-07-07", seed=10, pos_prob_high=0.35)
    X_tr, y_tr = records_to_matrix(tr_rows)

    unbal = CandidateLogisticModel(C=1.0, class_weight=None, scaler="standard").fit(X_tr, y_tr)
    bal = CandidateLogisticModel(C=1.0, class_weight="balanced", scaler="standard").fit(X_tr, y_tr)

    expected_mean = np.mean(X_tr, axis=0)
    assert np.allclose(unbal.center, expected_mean, atol=1e-5)
    assert float(bal.bias) > float(unbal.bias)
    assert float(np.mean(bal.predict_proba(X_tr))) > float(np.mean(unbal.predict_proba(X_tr)))


def test_candidate_artifact_save_load_determinism_and_schema_validation(tmp_path: Path) -> None:
    """LR, RF, and GBDT save/load deterministically and reject incompatible schema versions."""
    tr_rows = _make_split_rows("tr", 180, day="2025-07-07", seed=42)
    te_rows = _make_split_rows("te", 60, day="2025-08-09", seed=43)
    X_tr, y_tr = records_to_matrix(tr_rows)
    X_te, _ = records_to_matrix(te_rows)

    models = [
        CandidateLogisticModel(C=1.0, class_weight=None).fit(X_tr, y_tr),
        NumpyRandomForestClassifier(n_estimators=10, max_depth=4, min_samples_leaf=5, max_features=4, seed=7).fit(X_tr, y_tr),
        NumpyGradientBoostingClassifier(n_estimators=15, learning_rate=0.1, max_depth=3, min_samples_leaf=5, seed=7).fit(X_tr, y_tr),
    ]

    for idx, model in enumerate(models):
        p_before = model.predict_proba(X_te)
        out_path = tmp_path / f"cand_{idx}.json"
        save_candidate_model(model, out_path, metadata={"idx": idx})
        loaded, payload = load_candidate_model(out_path)
        p_after = loaded.predict_proba(X_te)
        assert payload["schema_version"] == S3_PRECMD_SCHEMA_VERSION
        assert payload["features"] == list(S3_PRECMD_FEATURES)
        assert p_before == pytest.approx(p_after, abs=1e-10)

        # Mutate schema_version -> must fail explicitly
        bad_path = tmp_path / f"bad_{idx}.json"
        payload["schema_version"] = "wrong_v1"
        bad_path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported S3 pre-command schema version"):
            load_candidate_model(bad_path)


def test_validation_only_selection_isolation_budgets_and_original_model_integrity(tmp_path: Path) -> None:
    """Model selection ignores test data; validation/test are never used for fitting; original model_s3 stays unchanged."""
    before_sha = hashlib.sha256(ORIG_MODEL_PATH.read_bytes()).hexdigest()

    ds_dir = tmp_path / "ds"
    tr_rows = _make_split_rows("tr", 300, day="2025-07-07", seed=101)
    val_rows = _make_split_rows("va", 200, day="2025-08-03", seed=102)
    te_rows = _make_split_rows("te", 200, day="2025-08-09", seed=103, pos_prob_high=0.35)

    _write_parquet(tr_rows, ds_dir / f"train_{S3_PRECMD_SCHEMA_VERSION}.parquet")
    _write_parquet(val_rows, ds_dir / f"validation_{S3_PRECMD_SCHEMA_VERSION}.parquet")
    _write_parquet(te_rows, ds_dir / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet")

    res1 = run_candidate_experiment(
        dataset_dir=ds_dir,
        models_dir=tmp_path / "models_1",
        results_dir=tmp_path / "res_1",
        budgets=(0.10, 0.20),
        seed=20261111,
    )

    # Flip ALL test labels! Model selection & saved weights must remain 100% IDENTICAL.
    te_flipped = [{**r, "v_full": 1 - int(r["v_full"])} for r in te_rows]
    _write_parquet(te_flipped, ds_dir / f"test_{S3_PRECMD_SCHEMA_VERSION}.parquet")

    res2 = run_candidate_experiment(
        dataset_dir=ds_dir,
        models_dir=tmp_path / "models_2",
        results_dir=tmp_path / "res_2",
        budgets=(0.10, 0.20),
        seed=20261111,
    )

    assert res1["metadata"]["selected_candidate"] == res2["metadata"]["selected_candidate"]
    assert res1["metadata"]["best_per_family"] == res2["metadata"]["best_per_family"]
    assert res1["validation"]["candidates"] == res2["validation"]["candidates"]
    m1, _ = load_candidate_model(Path(res1["metadata"]["saved_candidate_artifacts"]["selected_candidate"]["path"]))
    m2, _ = load_candidate_model(Path(res2["metadata"]["saved_candidate_artifacts"]["selected_candidate"]["path"]))
    assert m1.to_dict() == m2.to_dict()

    # Verify budget constraint & baseline consistency
    sel = res1["metadata"]["selected_candidate"]
    b10 = res1["test_held_out"]["candidates"][sel]["budgets"]["10%"]
    assert b10["budget_respected"] is True
    assert b10["selected_sessions"] == 20  # ceil(0.10 * 200)
    assert "Baseline_R0_random" in res1["test_held_out"]["baselines"]
    assert "Baseline_constant_prevalence" in res1["test_held_out"]["baselines"]
    assert "Rule_S1_kex_count" in res1["test_held_out"]["baselines"]
    assert "Rule_S2_failed_logins" in res1["test_held_out"]["baselines"]

    assert hashlib.sha256(ORIG_MODEL_PATH.read_bytes()).hexdigest() == before_sha
