"""Prospective Stage S3 dataset export and executable collection validation.

Reads captured Stage S3 decision snapshots and independently persisted post-S3
session outcomes from the Gatekeeper SQLite database, validates integrity and
privacy invariants, and exports a deterministic evaluation dataset without
exposing raw attacker IPs or mixing post-S3 outcomes into S3 features.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any

from gatekeeper.decision_api import (
    CANONICAL_S3_FEATURE_KEYS,
    S3_SNAPSHOT_SCHEMA_VERSION,
    VALID_OUTCOME_STATUSES,
    VALID_PROVENANCES,
)
from gatekeeper.features import STAGE_ALLOWED_FEATURES

PROSPECTIVE_DATASET_SCHEMA_VERSION = "prospective_s3_dataset_v1"
DEFAULT_ALLOWED_PROVENANCES = ("LAB", "LIVE")
PRIMARY_BOUNDARY_EVENTS = frozenset({"cowrie.session.params"})
FALLBACK_BOUNDARY_EVENTS = frozenset({"cowrie.client.size", "cowrie.client.var"})
REQUIRED_S3_FEATURE_NAMES = tuple(STAGE_ALLOWED_FEATURES["S3"])

FORBIDDEN_S3_FEATURE_KEYS = frozenset({
    "cnt_command_input",
    "cnt_command_failed",
    "cnt_command_success",
    "cnt_file_download",
    "cnt_file_download_failed",
    "cnt_file_upload",
    "cnt_direct_tcpip_request",
    "cnt_direct_tcpip_data",
    "commands",
    "session_command_count",
    "chaining_ops_count",
    "cmd_length",
    "token_count",
    "distinct_cmd_ratio",
    "cmd_count",
    "distinct_cmd_count",
    "post_s3_event_count",
    "has_transfer",
    "has_tcpip",
    "value_label",
    "label",
    "outcome_status",
})

BANNED_PRIVACY_FIELDS = frozenset({
    "src_ip",
    "source_ip",
    "visitor_ip",
    "raw_session_id",
    "raw_ip",
    "commands",
})

_IPV4_RE = re.compile(
    r"(?<![0-9.])(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?![0-9.])"
)

REQUIRED_SNAPSHOT_COLUMNS = frozenset({
    "snapshot_id",
    "session_key",
    "visitor_id",
    "stage",
    "snapshot_version",
    "event_seq",
    "boundary_event",
    "ordering_guarantee",
    "decision_timestamp",
    "selected_tier",
    "score",
    "score_source",
    "threshold_applied",
    "decision_reason",
    "policy_profile",
    "provenance",
    "identity_status",
    "features_json",
    "created_at_utc",
})

REQUIRED_OUTCOME_COLUMNS = frozenset({
    "session_key",
    "visitor_id",
    "value_label",
    "tier_served",
    "cmd_count",
    "has_transfer",
    "has_tcpip",
    "outcome_source",
    "s3_snapshot_status",
    "missing_reason",
    "outcome_status",
    "distinct_cmd_count",
    "post_s3_event_count",
    "observation_complete",
    "interrupted",
    "outcome_provenance",
    "outcome_event_seq",
    "duplicate_events_ignored",
    "identity_status",
    "closed_at_utc",
    "recorded_at_utc",
})


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    resolved = Path(db_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _has_forbidden_s3_keys(features: dict[str, Any]) -> list[str]:
    bad: list[str] = []
    for key in features:
        if (
            key in FORBIDDEN_S3_FEATURE_KEYS
            or key.startswith(("s4_", "s5_"))
            or key not in CANONICAL_S3_FEATURE_KEYS
        ):
            bad.append(key)
    return sorted(bad)


def _validate_feature_values(features: dict[str, Any]) -> tuple[bool, bool, list[str]]:
    """Return (has_all_required, all_finite_numeric, invalid_keys)."""
    invalid_keys: list[str] = []
    all_required = all(k in features for k in REQUIRED_S3_FEATURE_NAMES)
    for k, v in features.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
            invalid_keys.append(k)
    return all_required, len(invalid_keys) == 0, sorted(invalid_keys)


def _contains_privacy_leak(obj: Any) -> list[str]:
    """Detect banned raw-identity field names or raw IPv4 strings anywhere in record."""
    issues: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in BANNED_PRIVACY_FIELDS:
                issues.append(f"banned_key:{k}")
            issues.extend(_contains_privacy_leak(v))
    elif isinstance(obj, list):
        for item in obj:
            issues.extend(_contains_privacy_leak(item))
    elif isinstance(obj, str):
        if _IPV4_RE.search(obj):
            issues.append("raw_ipv4_string")
    return issues


def _classify_boundary(boundary_event: str) -> str:
    if boundary_event in PRIMARY_BOUNDARY_EVENTS:
        return "PRIMARY"
    if boundary_event in FALLBACK_BOUNDARY_EVENTS:
        return "FALLBACK"
    return "OTHER"


def _validate_allowed_provenances(allowed_provenances: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    provs = tuple(allowed_provenances)
    if not provs:
        raise ValueError("allowed_provenances must not be empty")
    for p in provs:
        if p not in VALID_PROVENANCES:
            raise ValueError(f"Unknown provenance {p!r}; valid options: {sorted(VALID_PROVENANCES)}")
        if p in ("SYNTHETIC", "UNKNOWN"):
            raise ValueError(f"Refusing to treat {p!r} records as genuine prospective evaluation data")
    return provs


def _safe_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _is_valid_session_key_or_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not _IPV4_RE.search(value)


def _evaluate_record_eligibility(
    snap: dict[str, Any],
    outcome: dict[str, Any] | None,
    allowed_provenances: tuple[str, ...],
) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Check whether a snapshot+outcome pair is eligible for prospective evaluation."""
    reasons: list[str] = []
    parsed_features: dict[str, Any] | None = None

    if snap["provenance"] not in allowed_provenances:
        reasons.append(f"ineligible_provenance:{snap['provenance']}")
    if snap.get("identity_status", "ATTRIBUTED") != "ATTRIBUTED":
        reasons.append(f"unattributed_identity:{snap.get('identity_status')}")
    if snap["snapshot_version"] != S3_SNAPSHOT_SCHEMA_VERSION:
        reasons.append(f"incompatible_snapshot_version:{snap['snapshot_version']}")
    if snap["ordering_guarantee"] != "INTERNAL_MONOTONIC_SEQ":
        reasons.append("ordering_unverified")
    seq = snap["event_seq"]
    if seq is None or isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        reasons.append("invalid_event_seq")
    dec_ts = _parse_iso_timestamp(snap["decision_timestamp"])
    if dec_ts is None:
        reasons.append("invalid_decision_timestamp")

    try:
        raw_feats = json.loads(snap["features_json"])
        if not isinstance(raw_feats, dict):
            reasons.append("invalid_features_type")
        else:
            parsed_features = raw_feats
            forbidden = _has_forbidden_s3_keys(raw_feats)
            if forbidden:
                reasons.append(f"post_decision_keys_in_snapshot:{','.join(forbidden)}")
            has_req, all_finite, invalid_keys = _validate_feature_values(raw_feats)
            if not has_req:
                reasons.append("missing_required_s3_features")
            if not all_finite:
                reasons.append(f"invalid_feature_values:{','.join(invalid_keys)}")
    except Exception:
        reasons.append("corrupt_features_json")

    if outcome is None:
        reasons.append("missing_outcome")
    else:
        if outcome["s3_snapshot_status"] != "CAPTURED":
            reasons.append(f"outcome_snapshot_status:{outcome['s3_snapshot_status']}")
        if int(outcome.get("interrupted") or 0) == 1:
            reasons.append("interrupted_session")
        if int(outcome.get("observation_complete") or 0) != 1:
            reasons.append("incomplete_observation")
        status = outcome.get("outcome_status")
        if status not in ("POSITIVE", "NEGATIVE"):
            reasons.append(f"non_terminal_outcome_status:{status}")
        label = outcome.get("value_label")
        if label not in (0, 1):
            reasons.append("missing_or_nonbinary_label")
        closed_raw = outcome.get("closed_at_utc")
        if closed_raw is not None:
            closed_ts = _parse_iso_timestamp(closed_raw)
            if closed_ts is None:
                reasons.append("invalid_closed_timestamp")
            elif dec_ts is not None and closed_ts < dec_ts:
                reasons.append("closed_before_decision_timestamp")

    return len(reasons) == 0, reasons, parsed_features


def export_prospective_dataset(
    db_path: str | Path,
    output_dir: str | Path,
    *,
    allowed_provenances: tuple[str, ...] = DEFAULT_ALLOWED_PROVENANCES,
) -> dict[str, Any]:
    """Export eligible prospective S3 snapshots joined with future outcomes to JSONL."""
    provs = _validate_allowed_provenances(allowed_provenances)
    out_path = Path(output_dir).resolve()
    historical_exp0 = (Path(__file__).resolve().parent.parent / "results" / "exp0").resolve()
    if out_path == historical_exp0 or historical_exp0 in out_path.parents:
        raise ValueError(f"Refusing to write prospective export inside historical directory: {out_path}")

    out_path.mkdir(parents=True, exist_ok=True)
    dataset_file = out_path / "prospective_s3_dataset.jsonl"
    manifest_file = out_path / "prospective_s3_manifest.json"

    eligible_rows: list[dict[str, Any]] = []
    excluded_reasons: Counter[str] = Counter()
    excluded_total = 0

    with _open_readonly_sqlite(Path(db_path)) as conn:
        snap_cols = _safe_table_columns(conn, "s3_decision_snapshots")
        out_cols = _safe_table_columns(conn, "s3_session_outcomes")
        if not REQUIRED_SNAPSHOT_COLUMNS.issubset(snap_cols):
            missing = sorted(REQUIRED_SNAPSHOT_COLUMNS - snap_cols)
            raise ValueError(f"s3_decision_snapshots missing required columns: {missing}")
        if not REQUIRED_OUTCOME_COLUMNS.issubset(out_cols):
            missing = sorted(REQUIRED_OUTCOME_COLUMNS - out_cols)
            raise ValueError(f"s3_session_outcomes missing required columns: {missing}")

        snapshots = [
            dict(r)
            for r in conn.execute("SELECT * FROM s3_decision_snapshots").fetchall()
        ]
        outcomes_by_key = {
            r["session_key"]: dict(r)
            for r in conn.execute("SELECT * FROM s3_session_outcomes").fetchall()
        }

    # Sort before inspection to guarantee deterministic ordering.
    snapshots.sort(key=lambda r: (str(r["decision_timestamp"]), str(r["session_key"])))

    for snap in snapshots:
        outcome = outcomes_by_key.get(snap["session_key"])
        ok, reasons, parsed_feats = _evaluate_record_eligibility(snap, outcome, provs)
        if not ok or parsed_feats is None or outcome is None:
            excluded_total += 1
            for reason in reasons:
                excluded_reasons[reason] += 1
            continue

        canonical_features = {
            fname: float(parsed_feats[fname]) for fname in REQUIRED_S3_FEATURE_NAMES
        }
        canonical_features["s3_has_pty"] = int(
            bool(parsed_feats.get("s3_has_pty", parsed_feats.get("has_pty", 0)))
        )

        record = {
            "schema_version": PROSPECTIVE_DATASET_SCHEMA_VERSION,
            "session_key": snap["session_key"],
            "visitor_id": snap["visitor_id"],
            "provenance": snap["provenance"],
            "snapshot_version": snap["snapshot_version"],
            "boundary_event": snap["boundary_event"],
            "boundary_kind": _classify_boundary(snap["boundary_event"]),
            "event_seq": int(snap["event_seq"]),
            "ordering_guarantee": snap["ordering_guarantee"],
            "decision_timestamp": snap["decision_timestamp"],
            "selected_tier": snap["selected_tier"],
            "score": float(snap["score"]),
            "score_source": snap["score_source"],
            "policy_profile": snap["policy_profile"],
            "features": canonical_features,
            "label": int(outcome["value_label"]),
            "outcome": {
                "outcome_status": outcome["outcome_status"],
                "outcome_source": outcome["outcome_source"],
                "outcome_provenance": outcome["outcome_provenance"],
                "observation_complete": int(outcome["observation_complete"]),
                "interrupted": int(outcome["interrupted"]),
                "distinct_cmd_count": outcome["distinct_cmd_count"],
                "cmd_count": outcome["cmd_count"],
                "has_transfer": outcome["has_transfer"],
                "has_tcpip": outcome["has_tcpip"],
                "outcome_event_seq": outcome["outcome_event_seq"],
                "closed_at_utc": outcome["closed_at_utc"],
            },
        }
        privacy_issues = _contains_privacy_leak(record)
        if privacy_issues:
            raise ValueError(f"Privacy check failed on exported session {snap['session_key']}: {privacy_issues}")
        eligible_rows.append(record)

    with dataset_file.open("w", encoding="utf-8", newline="\n") as fh:
        for row in eligible_rows:
            fh.write(json.dumps(row, sort_keys=True, allow_nan=False) + "\n")

    dataset_sha256 = hashlib.sha256(dataset_file.read_bytes()).hexdigest()
    validation = validate_prospective_collection(
        db_path=db_path,
        dataset_path=dataset_file,
        allowed_provenances=provs,
    )
    if not validation["passed"]:
        raise ValueError(f"Export validation failed: {validation['errors']}")

    manifest = {
        "schema_version": PROSPECTIVE_DATASET_SCHEMA_VERSION,
        "dataset_path": str(dataset_file),
        "dataset_sha256": dataset_sha256,
        "allowed_provenances": list(provs),
        "eligible_rows": len(eligible_rows),
        "excluded_snapshot_rows": excluded_total,
        "excluded_reasons": dict(sorted(excluded_reasons.items())),
        "label_distribution": {
            "positive": sum(1 for r in eligible_rows if r["label"] == 1),
            "negative": sum(1 for r in eligible_rows if r["label"] == 0),
        },
        "boundary_kind_distribution": dict(
            sorted(Counter(r["boundary_kind"] for r in eligible_rows).items())
        ),
        "validation": validation,
    }
    with manifest_file.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n")
    return manifest


def validate_prospective_collection(
    db_path: str | Path,
    *,
    dataset_path: str | Path | None = None,
    allowed_provenances: tuple[str, ...] = DEFAULT_ALLOWED_PROVENANCES,
) -> dict[str, Any]:
    """Run executable integrity, completeness, leakage, and schema checks on collected records."""
    provs = _validate_allowed_provenances(allowed_provenances)
    errors: list[str] = []
    warnings: list[str] = []

    with _open_readonly_sqlite(Path(db_path)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "s3_decision_snapshots" not in tables or "s3_session_outcomes" not in tables:
            raise ValueError("Database is missing s3_decision_snapshots or s3_session_outcomes table")

        snap_cols = _safe_table_columns(conn, "s3_decision_snapshots")
        out_cols = _safe_table_columns(conn, "s3_session_outcomes")
        missing_snap_cols = sorted(REQUIRED_SNAPSHOT_COLUMNS - snap_cols)
        missing_out_cols = sorted(REQUIRED_OUTCOME_COLUMNS - out_cols)
        if missing_snap_cols:
            errors.append(f"s3_decision_snapshots missing columns: {missing_snap_cols}")
        if missing_out_cols:
            errors.append(f"s3_session_outcomes missing columns: {missing_out_cols}")

        snapshots = [
            dict(r)
            for r in conn.execute("SELECT * FROM s3_decision_snapshots ORDER BY snapshot_id ASC").fetchall()
        ]
        outcomes = [
            dict(r)
            for r in conn.execute("SELECT * FROM s3_session_outcomes ORDER BY recorded_at_utc ASC").fetchall()
        ]

        # Count S3 decision attempts in decision_log to measure duplicate boundary deliveries.
        dup_s3_sessions = 0
        dup_s3_extra_attempts = 0
        if "decision_log" in tables:
            for row in conn.execute(
                "SELECT session_id, COUNT(*) AS n FROM decision_log WHERE stage = 'S3' GROUP BY session_id"
            ).fetchall():
                n = int(row["n"])
                if n > 1:
                    dup_s3_sessions += 1
                    dup_s3_extra_attempts += n - 1

        observed_session_ids: set[str] = {s["session_key"] for s in snapshots} | {o["session_key"] for o in outcomes}

    snap_by_key = {s["session_key"]: s for s in snapshots}
    out_by_key = {o["session_key"]: o for o in outcomes}

    boundary_counts = Counter(_classify_boundary(s["boundary_event"]) for s in snapshots)
    ordering_counts = Counter(s["ordering_guarantee"] for s in snapshots)
    provenance_counts = Counter(s["provenance"] for s in snapshots)
    identity_status_counts = Counter(s.get("identity_status", "ATTRIBUTED") for s in snapshots)
    version_counts = Counter(s["snapshot_version"] for s in snapshots)

    feature_complete_count = 0
    feature_incomplete_count = 0
    invalid_feature_value_count = 0
    post_decision_leakage_count = 0
    privacy_violations = 0
    timestamp_or_seq_issues: list[str] = []
    eligible_count = 0

    for snap in snapshots:
        if snap["snapshot_version"] != S3_SNAPSHOT_SCHEMA_VERSION:
            errors.append(f"Unexpected snapshot_version {snap['snapshot_version']} in {snap['session_key']}")
        if not _is_valid_session_key_or_id(snap["session_key"]) or not _is_valid_session_key_or_id(snap["visitor_id"]):
            privacy_violations += 1
            errors.append(f"Invalid or raw identifier in snapshot {snap['session_key']}")

        seq = snap["event_seq"]
        if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or seq < 1):
            timestamp_or_seq_issues.append(f"invalid_snapshot_event_seq:{snap['session_key']}")
            errors.append(f"Invalid event_seq in snapshot {snap['session_key']}: {seq!r}")

        dec_ts = _parse_iso_timestamp(snap["decision_timestamp"])
        if dec_ts is None:
            timestamp_or_seq_issues.append(f"invalid_decision_timestamp:{snap['session_key']}")
            errors.append(f"Invalid decision_timestamp in snapshot {snap['session_key']}")

        try:
            feats = json.loads(snap["features_json"])
            if not isinstance(feats, dict):
                raise ValueError("features_json must decode to a dict")
        except Exception:
            feature_incomplete_count += 1
            invalid_feature_value_count += 1
            errors.append(f"Corrupt features_json in {snap['session_key']}")
            continue

        if _contains_privacy_leak(feats):
            privacy_violations += 1
            errors.append(f"Privacy leak inside snapshot features for {snap['session_key']}")

        forbidden = _has_forbidden_s3_keys(feats)
        if forbidden:
            post_decision_leakage_count += 1
            errors.append(f"Post-decision keys leaked into snapshot {snap['session_key']}: {forbidden}")

        has_req, all_finite, invalid_keys = _validate_feature_values(feats)
        if has_req:
            feature_complete_count += 1
        else:
            feature_incomplete_count += 1
            warnings.append(f"Missing canonical S3 feature(s) in {snap['session_key']}")
        if not all_finite:
            invalid_feature_value_count += 1
            errors.append(f"Invalid non-finite/non-numeric feature value in {snap['session_key']}: {invalid_keys}")

        out = out_by_key.get(snap["session_key"])
        ok, _, _ = _evaluate_record_eligibility(snap, out, provs)
        if ok:
            eligible_count += 1

    # Outcome & missing-boundary checks
    missing_boundary_reasons: Counter[str] = Counter()
    outcome_status_counts: Counter[str] = Counter()
    duplicate_outcome_events_ignored = 0
    interrupted_count = 0
    unclosed_with_snapshot_count = 0
    complete_outcome_count = 0
    outcomes_with_snapshot = 0
    outcomes_missing_boundary = 0
    outcomes_orphan_captured = 0
    outcomes_unset = 0

    for out in outcomes:
        duplicate_outcome_events_ignored += int(out.get("duplicate_events_ignored") or 0)
        if not _is_valid_session_key_or_id(out["session_key"]) or not _is_valid_session_key_or_id(out["visitor_id"]):
            privacy_violations += 1
            errors.append(f"Privacy leak in outcome row {out['session_key']}")

        if out.get("s3_snapshot_status") == "MISSING_S3_BOUNDARY":
            outcomes_missing_boundary += 1
            missing_boundary_reasons[str(out.get("missing_reason") or "unspecified")] += 1
        elif out.get("s3_snapshot_status") == "CAPTURED":
            if out["session_key"] not in snap_by_key:
                outcomes_orphan_captured += 1
                errors.append(f"Outcome marked CAPTURED without snapshot: {out['session_key']}")
        else:
            outcomes_unset += 1

        if out["session_key"] in snap_by_key:
            outcomes_with_snapshot += 1
            snap_ts = _parse_iso_timestamp(snap_by_key[out["session_key"]]["decision_timestamp"])
            closed_ts = _parse_iso_timestamp(out.get("closed_at_utc"))
            if out.get("closed_at_utc") is not None and closed_ts is None:
                timestamp_or_seq_issues.append(f"invalid_closed_timestamp:{out['session_key']}")
                errors.append(f"Invalid closed_at_utc in outcome {out['session_key']}")
            elif snap_ts is not None and closed_ts is not None and closed_ts < snap_ts:
                timestamp_or_seq_issues.append(f"closed_before_decision:{out['session_key']}")
                errors.append(f"closed_at_utc precedes decision_timestamp in {out['session_key']}")

            snap_seq = snap_by_key[out["session_key"]]["event_seq"]
            out_seq = out.get("outcome_event_seq")
            if out_seq is not None and (isinstance(out_seq, bool) or not isinstance(out_seq, int) or out_seq < 1):
                timestamp_or_seq_issues.append(f"invalid_outcome_seq:{out['session_key']}")
                errors.append(f"Invalid outcome_event_seq in {out['session_key']}: {out_seq!r}")
            elif snap_seq is not None and out_seq is not None and out_seq < snap_seq:
                timestamp_or_seq_issues.append(f"outcome_seq_before_snapshot:{out['session_key']}")
                errors.append(f"outcome_event_seq ({out_seq}) < snapshot event_seq ({snap_seq}) in {out['session_key']}")

        status = out.get("outcome_status") or "UNKNOWN"
        if status not in VALID_OUTCOME_STATUSES:
            errors.append(f"Unknown outcome_status {status!r} in {out['session_key']}")
        outcome_status_counts[status] += 1

        if int(out.get("interrupted") or 0) == 1:
            interrupted_count += 1
        if int(out.get("observation_complete") or 0) == 1 and int(out.get("interrupted") or 0) == 0:
            complete_outcome_count += 1
        elif out["session_key"] in snap_by_key:
            unclosed_with_snapshot_count += 1

        if int(out.get("observation_complete") or 0) == 0 and out.get("value_label") == 0:
            errors.append(f"Incomplete session labeled as negative (0): {out['session_key']}")

    missing_outcome_records = len(snap_by_key) - outcomes_with_snapshot

    if ordering_counts.get("ORDERING_UNVERIFIED", 0) > 0:
        warnings.append(f"unverified_ordering_snapshots:{ordering_counts['ORDERING_UNVERIFIED']}")
    if missing_outcome_records > 0:
        warnings.append(f"snapshots_missing_outcome:{missing_outcome_records}")
    if outcomes_missing_boundary > 0:
        warnings.append(f"missing_s3_boundaries:{outcomes_missing_boundary}")

    dataset_check: dict[str, Any] | None = None
    if dataset_path is not None:
        dpath = Path(dataset_path)
        if not dpath.is_file():
            errors.append(f"Exported dataset file not found: {dpath}")
        else:
            exported_keys: set[str] = set()
            exported_count = 0
            exported_schema_mismatch = 0
            exported_leak_count = 0
            exported_privacy_count = 0
            with dpath.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    exported_count += 1
                    rec = json.loads(line)
                    if rec.get("schema_version") != PROSPECTIVE_DATASET_SCHEMA_VERSION:
                        exported_schema_mismatch += 1
                    feats = rec.get("features") or {}
                    if _has_forbidden_s3_keys(feats):
                        exported_leak_count += 1
                    if _contains_privacy_leak(rec):
                        exported_privacy_count += 1
                    if rec.get("provenance") not in provs or rec.get("label") not in (0, 1):
                        errors.append(f"Ineligible row in exported dataset: {rec.get('session_key')}")
                    skey = str(rec.get("session_key", ""))
                    if skey in exported_keys:
                        errors.append(f"Duplicate session_key in exported dataset: {skey}")
                    exported_keys.add(skey)
            if exported_schema_mismatch:
                errors.append(f"Exported schema_version mismatch count: {exported_schema_mismatch}")
            if exported_leak_count:
                errors.append(f"Exported feature post-decision key leak count: {exported_leak_count}")
            if exported_privacy_count:
                errors.append(f"Exported privacy violation count: {exported_privacy_count}")
            if exported_count != eligible_count:
                errors.append(f"Exported row count ({exported_count}) != eligible DB row count ({eligible_count})")
            dataset_check = {
                "path": str(dpath),
                "rows": exported_count,
                "schema_mismatches": exported_schema_mismatch,
                "feature_leaks": exported_leak_count,
                "privacy_leaks": exported_privacy_count,
            }

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": sorted(set(warnings)),
        "schema_compatibility": {
            "snapshot_schema_expected": S3_SNAPSHOT_SCHEMA_VERSION,
            "snapshot_versions_observed": dict(sorted(version_counts.items())),
            "snapshot_missing_columns": missing_snap_cols,
            "outcome_missing_columns": missing_out_cols,
            "export_schema_expected": PROSPECTIVE_DATASET_SCHEMA_VERSION,
        },
        "total_sessions_observed": len(observed_session_ids),
        "snapshots_total": len(snapshots),
        "eligible_for_evaluation": eligible_count,
        "primary_snapshot_count": boundary_counts.get("PRIMARY", 0),
        "fallback_snapshot_count": boundary_counts.get("FALLBACK", 0),
        "other_boundary_snapshot_count": boundary_counts.get("OTHER", 0),
        "provenance_counts": dict(sorted(provenance_counts.items())),
        "identity_status_counts": dict(sorted(identity_status_counts.items())),
        "unattributed_identity_count": identity_status_counts.get("MISSING_SOURCE_IP", 0),
        "missing_boundary_count": outcomes_missing_boundary,
        "missing_boundary_reasons": dict(sorted(missing_boundary_reasons.items())),
        "ordering_verified_count": ordering_counts.get("INTERNAL_MONOTONIC_SEQ", 0),
        "ordering_unverified_count": ordering_counts.get("ORDERING_UNVERIFIED", 0),
        "feature_completeness": {
            "complete": feature_complete_count,
            "incomplete": feature_incomplete_count,
            "invalid_values": invalid_feature_value_count,
            "post_decision_leakage": post_decision_leakage_count,
        },
        "duplicate_handling": {
            "sessions_with_repeated_s3_decisions": dup_s3_sessions,
            "extra_s3_decision_attempts": dup_s3_extra_attempts,
            "duplicate_outcome_events_ignored": duplicate_outcome_events_ignored,
        },
        "outcomes": {
            "total_outcome_records": len(outcomes),
            "missing_outcome_records": missing_outcome_records,
            "complete_observations": complete_outcome_count,
            "unclosed_or_incomplete_snapshots": unclosed_with_snapshot_count,
            "interrupted_sessions": interrupted_count,
            "status_counts": dict(sorted(outcome_status_counts.items())),
        },
        "join_integrity": {
            "snapshots_with_outcome": outcomes_with_snapshot,
            "snapshots_without_outcome": missing_outcome_records,
            "outcomes_missing_boundary": outcomes_missing_boundary,
            "outcomes_orphan_captured": outcomes_orphan_captured,
            "outcomes_unset": outcomes_unset,
        },
        "timestamp_and_sequence_issues": timestamp_or_seq_issues,
        "privacy_violations": privacy_violations,
        "dataset_check": dataset_check,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export", help="Export eligible prospective S3 records to JSONL")
    p_exp.add_argument("--db", type=Path, required=True, help="Path to Gatekeeper SQLite DB")
    p_exp.add_argument("--output-dir", type=Path, required=True, help="Directory for JSONL and manifest outputs")
    p_exp.add_argument(
        "--provenance",
        nargs="+",
        default=list(DEFAULT_ALLOWED_PROVENANCES),
        choices=sorted(VALID_PROVENANCES),
        help="Allowed prospective provenances (default: LAB LIVE)",
    )

    p_val = sub.add_parser("validate", help="Validate collected SQLite DB and optional exported dataset")
    p_val.add_argument("--db", type=Path, required=True, help="Path to Gatekeeper SQLite DB")
    p_val.add_argument("--dataset", type=Path, default=None, help="Optional exported JSONL path to verify")
    p_val.add_argument("--output", type=Path, default=None, help="Optional JSON output report path")
    p_val.add_argument(
        "--provenance",
        nargs="+",
        default=list(DEFAULT_ALLOWED_PROVENANCES),
        choices=sorted(VALID_PROVENANCES),
    )

    args = parser.parse_args(argv)
    if args.command == "export":
        manifest = export_prospective_dataset(
            db_path=args.db,
            output_dir=args.output_dir,
            allowed_provenances=tuple(args.provenance),
        )
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0

    report = validate_prospective_collection(
        db_path=args.db,
        dataset_path=args.dataset,
        allowed_provenances=tuple(args.provenance),
    )
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
