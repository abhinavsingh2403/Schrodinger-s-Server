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
from gatekeeper.features import (
    S3_PRECMD_FEATURES,
    S3_PRECMD_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    validate_s3_precmd_schema,
)

PROSPECTIVE_DATASET_SCHEMA_VERSION = "prospective_s3_dataset_v1"
PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION = S3_PRECMD_SCHEMA_VERSION
SUPPORTED_EXPORT_SCHEMAS = (
    PROSPECTIVE_DATASET_SCHEMA_VERSION,
    PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION,
)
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


def validate_export_schema(feature_schema: str) -> str:
    """Validate requested prospective export schema version explicitly."""
    if feature_schema not in SUPPORTED_EXPORT_SCHEMAS:
        raise ValueError(
            f"Unsupported prospective export schema {feature_schema!r}; "
            f"expected one of {SUPPORTED_EXPORT_SCHEMAS}"
        )
    if feature_schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
        validate_s3_precmd_schema(feature_schema)
    return feature_schema


def _validate_feature_values(
    features: dict[str, Any],
    *,
    feature_schema: str = PROSPECTIVE_DATASET_SCHEMA_VERSION,
) -> tuple[bool, bool, list[str]]:
    """Return (has_all_required, all_valid_values, invalid_keys) for the requested schema."""
    validate_export_schema(feature_schema)
    invalid_keys: list[str] = []
    if feature_schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
        all_required = all(k in features for k in S3_PRECMD_FEATURES)
        v2_set = set(S3_PRECMD_FEATURES)
        for k, v in features.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                invalid_keys.append(k)
            elif k in v2_set and (float(v) < 0 or not float(v).is_integer()):
                invalid_keys.append(k)
        return all_required, len(invalid_keys) == 0, sorted(invalid_keys)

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


def _classify_snapshot_client_family(features: dict[str, Any]) -> str:
    """Classify SSH client family conservatively without masking missing legacy fields."""
    if not isinstance(features, dict):
        return "AMBIGUOUS_OR_MALFORMED"
    req_flags = ("s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go")
    if not all(k in features for k in req_flags):
        return "UNAVAILABLE_LEGACY"
    active: list[str] = []
    for fam, key in (
        ("OpenSSH", "s1_is_openssh"),
        ("libssh", "s1_is_libssh"),
        ("Paramiko", "s1_is_paramiko"),
        ("Go", "s1_is_go"),
    ):
        val = features.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or val not in (0, 1):
            return "AMBIGUOUS_OR_MALFORMED"
        if int(val) == 1:
            active.append(fam)
    if len(active) > 1:
        return "AMBIGUOUS_OR_MALFORMED"
    if len(active) == 1:
        return active[0]
    ver_len = features.get("s1_ver_len", 0)
    if isinstance(ver_len, bool) or not isinstance(ver_len, (int, float)) or float(ver_len) <= 0:
        return "MISSING_VERSION"
    return "Unknown"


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
    *,
    feature_schema: str = PROSPECTIVE_DATASET_SCHEMA_VERSION,
) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Check whether a snapshot+outcome pair is eligible for prospective evaluation."""
    validate_export_schema(feature_schema)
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
            has_req, all_finite, invalid_keys = _validate_feature_values(
                raw_feats, feature_schema=feature_schema
            )
            if not has_req:
                if feature_schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
                    reasons.append("missing_s3_precmd_v2_features")
                else:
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
    feature_schema: str = PROSPECTIVE_DATASET_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Export eligible prospective S3 snapshots joined with future outcomes to JSONL."""
    provs = _validate_allowed_provenances(allowed_provenances)
    schema = validate_export_schema(feature_schema)
    out_path = Path(output_dir).resolve()
    historical_exp0 = (Path(__file__).resolve().parent.parent / "results" / "exp0").resolve()
    if out_path == historical_exp0 or historical_exp0 in out_path.parents:
        raise ValueError(f"Refusing to write prospective export inside historical directory: {out_path}")

    out_path.mkdir(parents=True, exist_ok=True)
    if schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
        dataset_file = out_path / "prospective_s3_precmd_v2.jsonl"
        manifest_file = out_path / "prospective_s3_precmd_v2_manifest.json"
    else:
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
        ok, reasons, parsed_feats = _evaluate_record_eligibility(
            snap, outcome, provs, feature_schema=schema
        )
        if not ok or parsed_feats is None or outcome is None:
            excluded_total += 1
            for reason in reasons:
                excluded_reasons[reason] += 1
            continue

        if schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
            canonical_features: dict[str, Any] = {
                fname: int(float(parsed_feats[fname])) for fname in S3_PRECMD_FEATURES
            }
            feature_extras: dict[str, Any] = {
                "feature_schema": schema,
                "feature_names": list(S3_PRECMD_FEATURES),
                "feature_vector": [canonical_features[fname] for fname in S3_PRECMD_FEATURES],
            }
        else:
            canonical_features = {
                fname: float(parsed_feats[fname]) for fname in REQUIRED_S3_FEATURE_NAMES
            }
            canonical_features["s3_has_pty"] = int(
                bool(parsed_feats.get("s3_has_pty", parsed_feats.get("has_pty", 0)))
            )
            feature_extras = {}

        record = {
            "schema_version": schema,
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
            **feature_extras,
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

    use_sort_keys = schema != PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION
    with dataset_file.open("w", encoding="utf-8", newline="\n") as fh:
        for row in eligible_rows:
            fh.write(json.dumps(row, sort_keys=use_sort_keys, allow_nan=False) + "\n")

    dataset_sha256 = hashlib.sha256(dataset_file.read_bytes()).hexdigest()
    validation = validate_prospective_collection(
        db_path=db_path,
        dataset_path=dataset_file,
        allowed_provenances=provs,
        feature_schema=schema,
    )
    if not validation["passed"]:
        raise ValueError(f"Export validation failed: {validation['errors']}")

    decision_times = [r["decision_timestamp"] for r in eligible_rows]
    distinct_visitors = {r["visitor_id"] for r in eligible_rows}
    manifest = {
        "schema_version": schema,
        "feature_schema": schema,
        "feature_names": list(S3_PRECMD_FEATURES) if schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION else list(REQUIRED_S3_FEATURE_NAMES),
        "dataset_path": str(dataset_file),
        "dataset_sha256": dataset_sha256,
        "allowed_provenances": list(provs),
        "eligible_rows": len(eligible_rows),
        "unique_visitors": len(distinct_visitors),
        "excluded_snapshot_rows": excluded_total,
        "excluded_reasons": dict(sorted(excluded_reasons.items())),
        "collection_period": {
            "min_decision_timestamp": min(decision_times) if decision_times else None,
            "max_decision_timestamp": max(decision_times) if decision_times else None,
            "chronological_sorted": decision_times == sorted(decision_times),
        },
        "provenance_distribution": dict(
            sorted(Counter(r["provenance"] for r in eligible_rows).items())
        ),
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
    feature_schema: str = PROSPECTIVE_DATASET_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Run executable integrity, completeness, leakage, and schema checks on collected records."""
    provs = _validate_allowed_provenances(allowed_provenances)
    schema = validate_export_schema(feature_schema)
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
    v2_complete_count = 0
    v2_incomplete_count = 0
    v1_complete_count = 0
    invalid_feature_value_count = 0
    post_decision_leakage_count = 0
    privacy_violations = 0
    timestamp_or_seq_issues: list[str] = []
    eligible_count = 0
    eligible_v2_count = 0
    client_family_counts: Counter[str] = Counter()
    daily_volume: Counter[str] = Counter()
    decision_ts_list: list[str] = []
    attributed_visitor_counts: Counter[str] = Counter()
    by_prov: dict[str, dict[str, Any]] = {}

    def _prov_bucket(p_name: str) -> dict[str, Any]:
        if p_name not in by_prov:
            by_prov[p_name] = {
                "captured_snapshots": 0,
                "eligible_v2": 0,
                "v2_positives": 0,
                "v2_negatives": 0,
                "unattributed": 0,
                "_visitors": Counter(),
                "_families": Counter(),
                "_days": Counter(),
                "_ts": [],
            }
        return by_prov[p_name]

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
        prov_name = str(snap.get("provenance") or "UNKNOWN").upper()
        pb = _prov_bucket(prov_name)
        pb["captured_snapshots"] += 1
        if dec_ts is None:
            timestamp_or_seq_issues.append(f"invalid_decision_timestamp:{snap['session_key']}")
            errors.append(f"Invalid decision_timestamp in snapshot {snap['session_key']}")
        else:
            iso_s = dec_ts.isoformat()
            day_s = dec_ts.date().isoformat()
            decision_ts_list.append(iso_s)
            daily_volume[day_s] += 1
            pb["_ts"].append(iso_s)
            pb["_days"][day_s] += 1

        if snap.get("identity_status", "ATTRIBUTED") == "ATTRIBUTED":
            vid = str(snap["visitor_id"])
            attributed_visitor_counts[vid] += 1
            pb["_visitors"][vid] += 1
        else:
            pb["unattributed"] += 1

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

        has_v1_req, _, _ = _validate_feature_values(feats, feature_schema=PROSPECTIVE_DATASET_SCHEMA_VERSION)
        has_v2_req, all_v2_finite, invalid_v2_keys = _validate_feature_values(
            feats, feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION
        )
        if has_v1_req:
            v1_complete_count += 1
        if has_v2_req and all_v2_finite:
            v2_complete_count += 1
        else:
            v2_incomplete_count += 1

        has_req, all_finite, invalid_keys = _validate_feature_values(feats, feature_schema=schema)
        if has_req:
            feature_complete_count += 1
        else:
            feature_incomplete_count += 1
            if schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
                warnings.append(f"Missing s3_precmd_v2 feature(s) in {snap['session_key']}")
            else:
                warnings.append(f"Missing canonical S3 feature(s) in {snap['session_key']}")
        if not all_finite:
            invalid_feature_value_count += 1
            errors.append(f"Invalid non-finite/non-numeric feature value in {snap['session_key']}: {invalid_keys}")
        elif schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION and not all_v2_finite:
            invalid_feature_value_count += 1
            errors.append(f"Invalid s3_precmd_v2 value in {snap['session_key']}: {invalid_v2_keys}")

        client_family = _classify_snapshot_client_family(feats)
        client_family_counts[client_family] += 1
        pb["_families"][client_family] += 1

        out = out_by_key.get(snap["session_key"])
        ok, _, _ = _evaluate_record_eligibility(snap, out, provs, feature_schema=schema)
        if ok:
            eligible_count += 1
        ok_v2, _, _ = _evaluate_record_eligibility(
            snap, out, provs, feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION
        )
        if ok_v2:
            eligible_v2_count += 1
            pb["eligible_v2"] += 1
            if out is not None and int(out["value_label"]) == 1:
                pb["v2_positives"] += 1
            else:
                pb["v2_negatives"] += 1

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
                prev_ts: str | None = None
                for line in fh:
                    if not line.strip():
                        continue
                    exported_count += 1
                    rec = json.loads(line)
                    if rec.get("schema_version") != schema:
                        exported_schema_mismatch += 1
                    feats = rec.get("features") or {}
                    if not isinstance(feats, dict):
                        exported_schema_mismatch += 1
                    else:
                        if schema == PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION:
                            exp_names = list(S3_PRECMD_FEATURES)
                            if rec.get("feature_names") != exp_names or list(feats.keys()) != exp_names:
                                exported_schema_mismatch += 1
                            fvec = rec.get("feature_vector")
                            if not isinstance(fvec, list) or len(fvec) != len(exp_names):
                                exported_schema_mismatch += 1
                            else:
                                for idx_f, fname in enumerate(exp_names):
                                    val = feats.get(fname)
                                    if isinstance(val, bool) or not isinstance(val, int) or val < 0 or fvec[idx_f] != val:
                                        exported_schema_mismatch += 1
                                        break
                        else:
                            if not all(k in feats for k in REQUIRED_S3_FEATURE_NAMES):
                                exported_schema_mismatch += 1
                    cur_ts = str(rec.get("decision_timestamp") or "")
                    if prev_ts is not None and cur_ts < prev_ts:
                        errors.append(f"Exported dataset not chronologically sorted at {rec.get('session_key')}")
                    prev_ts = cur_ts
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

    real_family_keys = {"OpenSSH", "Go", "libssh", "Paramiko", "Unknown"}
    prov_summary: dict[str, Any] = {}
    for p_name, pb in sorted(by_prov.items()):
        v_cnt = pb.pop("_visitors")
        f_cnt = pb.pop("_families")
        d_cnt = pb.pop("_days")
        ts_vals = pb.pop("_ts")
        attr_tot = sum(v_cnt.values())
        prov_summary[p_name] = {
            **pb,
            "unique_attributed_visitors": len(v_cnt),
            "top_visitor_share": round(max(v_cnt.values()) / attr_tot, 6) if attr_tot > 0 and v_cnt else 0.0,
            "client_families": dict(sorted(f_cnt.items())),
            "unique_client_families": sum(1 for fam, cnt in f_cnt.items() if fam in real_family_keys and cnt > 0),
            "daily_volume": dict(sorted(d_cnt.items())),
            "active_days": len(d_cnt),
            "collection_period": {
                "min_decision_timestamp": min(ts_vals) if ts_vals else None,
                "max_decision_timestamp": max(ts_vals) if ts_vals else None,
            },
        }
    total_attr_snapshots = sum(attributed_visitor_counts.values())

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": sorted(set(warnings)),
        "schema_compatibility": {
            "snapshot_schema_expected": S3_SNAPSHOT_SCHEMA_VERSION,
            "snapshot_versions_observed": dict(sorted(version_counts.items())),
            "snapshot_missing_columns": missing_snap_cols,
            "outcome_missing_columns": missing_out_cols,
            "export_schema_expected": schema,
            "s3_precmd_v2_complete_snapshots": v2_complete_count,
            "s3_precmd_v2_incomplete_or_legacy_snapshots": v2_incomplete_count,
            "legacy_v1_complete_snapshots": v1_complete_count,
        },
        "total_sessions_observed": len(observed_session_ids),
        "snapshots_total": len(snapshots),
        "eligible_for_evaluation": eligible_count,
        "eligible_for_s3_precmd_v2": eligible_v2_count,
        "unique_attributed_visitors": len(attributed_visitor_counts),
        "top_visitor_share": (
            round(max(attributed_visitor_counts.values()) / total_attr_snapshots, 6)
            if total_attr_snapshots > 0 and attributed_visitor_counts
            else 0.0
        ),
        "client_family_distribution": dict(sorted(client_family_counts.items())),
        "unique_client_families": sum(
            1 for fam, cnt in client_family_counts.items() if fam in real_family_keys and cnt > 0
        ),
        "daily_volume": dict(sorted(daily_volume.items())),
        "collection_period": {
            "min_decision_timestamp": min(decision_ts_list) if decision_ts_list else None,
            "max_decision_timestamp": max(decision_ts_list) if decision_ts_list else None,
            "active_days": len(daily_volume),
        },
        "by_provenance": prov_summary,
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


def prepare_prospective_s3_precmd_dataset(
    db_path: str | Path,
    output_dir: str | Path,
    *,
    allowed_provenances: tuple[str, ...] = DEFAULT_ALLOWED_PROVENANCES,
    min_evaluation_sessions: int = 500,
    min_evaluation_positives: int = 50,
    write_chronological_splits: bool = False,
) -> dict[str, Any]:
    """Export genuine s3_precmd_v2 prospective dataset + leakage-safe chronological splits if mature."""
    manifest = export_prospective_dataset(
        db_path=db_path,
        output_dir=output_dir,
        allowed_provenances=allowed_provenances,
        feature_schema=PROSPECTIVE_S3_PRECMD_SCHEMA_VERSION,
    )
    out_path = Path(output_dir).resolve()
    dataset_file = Path(manifest["dataset_path"])
    rows: list[dict[str, Any]] = []
    if dataset_file.is_file():
        with dataset_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    rows.append(json.loads(line))

    # Chronological IP-disjoint split preview (only meaningful when sample size is mature).
    val_rep = manifest.get("validation") or {}
    row_visitors: Counter[str] = Counter(str(r["visitor_id"]) for r in rows)
    row_families = Counter(_classify_snapshot_client_family(r.get("features") or {}) for r in rows)
    row_days = Counter(str(r.get("decision_timestamp") or "")[:10] for r in rows if r.get("decision_timestamp"))
    live_rows = [r for r in rows if str(r.get("provenance") or "").upper() == "LIVE"]
    live_pos = sum(1 for r in live_rows if r["label"] == 1)
    live_vis = {r["visitor_id"] for r in live_rows}
    split_summary: dict[str, Any] = {
        "written": False,
        "eligible_rows": len(rows),
        "positive_rows": sum(1 for r in rows if r["label"] == 1),
        "unique_visitors": len(row_visitors),
        "top_visitor_share": round(max(row_visitors.values()) / len(rows), 6) if rows and row_visitors else 0.0,
        "client_family_distribution": dict(sorted(row_families.items())),
        "unique_client_families": sum(
            1 for fam, cnt in row_families.items() if fam in {"OpenSSH", "Go", "libssh", "Paramiko", "Unknown"} and cnt > 0
        ),
        "active_days": len(row_days),
        "provenance_distribution": manifest.get("provenance_distribution", {}),
        "live_eligible_rows": len(live_rows),
        "live_positive_rows": live_pos,
        "live_unique_visitors": len(live_vis),
        "live_maturity_gate_met": bool(len(live_rows) >= min_evaluation_sessions and live_pos >= min_evaluation_positives),
        "mature_for_evaluation": bool(
            len(rows) >= min_evaluation_sessions
            and sum(1 for r in rows if r["label"] == 1) >= min_evaluation_positives
        ),
        "statistically_adequate_claim_allowed": False,
        "min_required_sessions": min_evaluation_sessions,
        "min_required_positives": min_evaluation_positives,
        "schema_mismatches": val_rep.get("schema_compatibility", {}).get("s3_precmd_v2_incomplete_or_legacy_snapshots", 0),
    }
    if write_chronological_splits and rows:
        # Hold out chronologically newest visitors (~20% of unique visitors) cleanly with zero visitor overlap.
        sorted_rows = sorted(rows, key=lambda r: (r["decision_timestamp"], r["session_key"]))
        first_seen: dict[str, str] = {}
        for r in sorted_rows:
            vid = str(r["visitor_id"])
            if vid not in first_seen:
                first_seen[vid] = str(r["decision_timestamp"])
        ordered_visitors = sorted(first_seen, key=lambda v: (first_seen[v], v))
        if len(ordered_visitors) >= 2:
            n_eval_vis = max(1, round(0.20 * len(ordered_visitors)))
            eval_visitors = set(ordered_visitors[-n_eval_vis:])
            train_rows = [r for r in sorted_rows if r["visitor_id"] not in eval_visitors]
            eval_rows = [r for r in sorted_rows if r["visitor_id"] in eval_visitors]
        else:
            train_rows = []
            eval_rows = list(sorted_rows)

        train_file = out_path / "prospective_s3_precmd_v2_earlier.jsonl"
        eval_file = out_path / "prospective_s3_precmd_v2_later_holdout.jsonl"
        for fpath, subset in ((train_file, train_rows), (eval_file, eval_rows)):
            with fpath.open("w", encoding="utf-8", newline="\n") as fh:
                for item in subset:
                    fh.write(json.dumps(item, allow_nan=False) + "\n")
        overlap_sessions = len({r["session_key"] for r in train_rows} & {r["session_key"] for r in eval_rows})
        overlap_visitors = len({r["visitor_id"] for r in train_rows} & {r["visitor_id"] for r in eval_rows})
        split_summary.update({
            "written": True,
            "earlier_rows": len(train_rows),
            "later_holdout_rows": len(eval_rows),
            "session_overlap": overlap_sessions,
            "visitor_overlap": overlap_visitors,
            "earlier_path": str(train_file),
            "later_holdout_path": str(eval_file),
        })

    prep_manifest = {
        **manifest,
        "dataset_preparation": split_summary,
    }
    prep_path = out_path / "prospective_s3_precmd_v2_manifest.json"
    with prep_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(prep_manifest, indent=2, sort_keys=True, allow_nan=False) + "\n")
    return prep_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export", help="Export eligible prospective S3 records to JSONL")
    p_exp.add_argument("--db", type=Path, required=True, help="Path to Gatekeeper SQLite DB")
    p_exp.add_argument("--output-dir", type=Path, required=True, help="Directory for JSONL and manifest outputs")
    p_exp.add_argument(
        "--schema",
        default=PROSPECTIVE_DATASET_SCHEMA_VERSION,
        choices=list(SUPPORTED_EXPORT_SCHEMAS),
        help="Prospective feature schema version (default: prospective_s3_dataset_v1; use s3_precmd_v2 for 12-feature export)",
    )
    p_exp.add_argument(
        "--provenance",
        nargs="+",
        default=list(DEFAULT_ALLOWED_PROVENANCES),
        choices=sorted(VALID_PROVENANCES),
        help="Allowed prospective provenances (default: LAB LIVE)",
    )

    p_prep = sub.add_parser("prepare", help="Prepare mature s3_precmd_v2 prospective dataset + manifest")
    p_prep.add_argument("--db", type=Path, required=True, help="Path to Gatekeeper SQLite DB")
    p_prep.add_argument("--output-dir", type=Path, required=True, help="Directory for JSONL and manifest outputs")
    p_prep.add_argument("--min-sessions", type=int, default=500)
    p_prep.add_argument("--min-positives", type=int, default=50)
    p_prep.add_argument("--write-splits", action="store_true")
    p_prep.add_argument(
        "--provenance",
        nargs="+",
        default=list(DEFAULT_ALLOWED_PROVENANCES),
        choices=sorted(VALID_PROVENANCES),
    )

    p_val = sub.add_parser("validate", help="Validate collected SQLite DB and optional exported dataset")
    p_val.add_argument("--db", type=Path, required=True, help="Path to Gatekeeper SQLite DB")
    p_val.add_argument("--dataset", type=Path, default=None, help="Optional exported JSONL path to verify")
    p_val.add_argument("--output", type=Path, default=None, help="Optional JSON output report path")
    p_val.add_argument(
        "--schema",
        default=PROSPECTIVE_DATASET_SCHEMA_VERSION,
        choices=list(SUPPORTED_EXPORT_SCHEMAS),
        help="Expected feature schema version",
    )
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
            feature_schema=args.schema,
        )
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0

    if args.command == "prepare":
        manifest = prepare_prospective_s3_precmd_dataset(
            db_path=args.db,
            output_dir=args.output_dir,
            allowed_provenances=tuple(args.provenance),
            min_evaluation_sessions=args.min_sessions,
            min_evaluation_positives=args.min_positives,
            write_chronological_splits=args.write_splits,
        )
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0

    report = validate_prospective_collection(
        db_path=args.db,
        dataset_path=args.dataset,
        allowed_provenances=tuple(args.provenance),
        feature_schema=args.schema,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
