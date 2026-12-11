"""Privacy-preserving projections of recorded engine decisions."""
from __future__ import annotations

from collections import Counter
from typing import Any
from datetime import datetime
from hashlib import sha256
import hmac
import json
import math
import os
from pathlib import Path
import re
from statistics import median

from dashboard.evidence import labels

try:
    from gatekeeper.features import (
        S3_PRECMD_FEATURES as _GK_S3_PRECMD_FEATURES,
        S3_PRECMD_V3_FEATURES as _GK_S3_PRECMD_V3_FEATURES,
        S3_PRECMD_V4_FEATURES as _GK_S3_PRECMD_V4_FEATURES,
        STAGE_ALLOWED_FEATURES as _GK_STAGE_FEATURES,
    )
    _CANONICAL_S3_COUNTERS = tuple(_GK_STAGE_FEATURES["S3"])
    _CANONICAL_S3_PRECMD = tuple(_GK_S3_PRECMD_FEATURES)
    _CANONICAL_S3_PRECMD_V3 = tuple(_GK_S3_PRECMD_V3_FEATURES)
    _CANONICAL_S3_PRECMD_V4 = tuple(_GK_S3_PRECMD_V4_FEATURES)
except ImportError:
    _CANONICAL_S3_COUNTERS = (
        "cnt_session_connect",
        "cnt_client_version",
        "cnt_client_kex",
        "cnt_client_fingerprint",
        "cnt_login_failed",
        "cnt_login_success",
        "cnt_client_size",
        "cnt_client_var",
        "cnt_session_params",
    )
    _CANONICAL_S3_PRECMD = (
        "s1_ver_len",
        "s1_has_hassh",
        "s1_is_openssh",
        "s1_is_libssh",
        "s1_is_paramiko",
        "s1_is_go",
        "s1_kex_count",
        "s1_cipher_count",
        "s1_mac_count",
        "s1_comp_count",
        "s2_failed_logins",
        "pre_pty",
    )
    _CANONICAL_S3_PRECMD_V3 = (
        "s1_kex_count",
        "s1_cipher_count",
        "s1_mac_count",
        "s1_comp_count",
        "s1_algo_sum",
        "s1_key_alg_count",
        "s1_has_aead",
        "s1_has_legacy_cipher",
        "s1_has_curve25519",
        "s1_has_etm_mac",
        "s1_has_zlib",
        "s2_failed_logins",
        "s2_empty_password",
        "s2_pw_len",
        "pre_pty",
        "s3_has_client_var",
    )
    _CANONICAL_S3_PRECMD_V4 = (
        *_CANONICAL_S3_PRECMD_V3,
        "s1_has_ext_info",
        "s1_has_kex_strict",
        "s1_has_rsa_sha2",
        "s1_prefers_curve25519",
        "s1_prefers_ctr",
        "s1_prefers_gcm",
        "s1_prefers_chacha",
        "s1_aead_ratio_pct",
        "s1_etm_ratio_pct",
        "s1_modern_key_ratio_pct",
        "s2_has_failed",
        "s2_pw_classes",
        "s2_pw_digits_only",
        "s2_pw_alpha_lower_only",
        "s2_pw_has_upper",
        "s2_pw_has_digit",
        "s2_pw_has_sym",
        "s2_pw_len_bin",
        "s2_pw_ge_12",
    )

_PRIMARY_BOUNDARIES = frozenset({"cowrie.session.params"})
_FALLBACK_BOUNDARIES = frozenset({"cowrie.client.size", "cowrie.client.var"})
_EXPECTED_SNAPSHOT_VERSION = "s3_snapshot_v1"
_ALLOWED_PROSPECTIVE_PROVENANCES = frozenset({"LAB", "LIVE"})
_CANONICAL_S3_ALLOWLIST = frozenset({
    "s2_auth_attempts", "s2_has_success",
    "s3_has_pty", "s3_term_width", "s3_term_height", "s3_is_exec", "has_pty",
    *_CANONICAL_S3_PRECMD,
    *_CANONICAL_S3_PRECMD_V3,
    *_CANONICAL_S3_PRECMD_V4,
    *_CANONICAL_S3_COUNTERS,
})
_POST_DECISION_KEYS = frozenset({
    "cnt_command_input", "cnt_command_failed", "cnt_command_success",
    "cnt_file_download", "cnt_file_download_failed", "cnt_file_upload",
    "cnt_direct_tcpip_request", "cnt_direct_tcpip_data", "commands",
    "session_command_count", "chaining_ops_count", "cmd_length", "token_count",
    "distinct_cmd_ratio", "cmd_count", "distinct_cmd_count", "post_s3_event_count",
    "has_transfer", "has_tcpip", "value_label", "label", "outcome_status",
})

SOURCES = set("rule_r0_random rule_r1_login_success rule_r6_failed_logins rule_r7_decision_tree rule_r2_pty_requested heuristic_command_chain heuristic_command_base heuristic_file_transfer ml_model_s3 lab_pty_mechanism LAB_DEMO_NOT_ML_s5_command_count fail_cheap_fallback".split())

DEFAULT_MASKING_SALT = os.environ.get("DASHBOARD_MASKING_SALT", "").encode("utf-8")


def masked(value, prefix, salt: bytes = DEFAULT_MASKING_SALT):
    """Generate a privacy-safe pseudonym.
    
    If DASHBOARD_MASKING_SALT is configured, computes keyed HMAC-SHA256.
    Otherwise defaults to deterministic SHA-256 for backward compatibility
    with static fixtures and test invariants.
    """
    if salt:
        return prefix + hmac.new(salt, str(value).encode("utf-8"), sha256).hexdigest()[:24]
    return prefix + sha256(str(value).encode("utf-8")).hexdigest()[:24]


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def public_row(row):
    row = dict(row)
    for key, allowed in (("stage", {"S1","S2","S3","S4","S5"}), ("tier", {"T1","T2","T3"}),
                         ("score_source", SOURCES)):
        if row[key] not in allowed:
            row[key] = "UNKNOWN"
    try:
        datetime.fromisoformat(row["timestamp"])
    except (ValueError, TypeError):
        row["timestamp"] = None
    row["session_id"] = masked(row["session_id"], "ses_")
    row["visitor_id"] = masked(row["visitor_id"], "vis_")
    return row


def common(rows, field):
    values = {r[field] for r in rows}
    return next(iter(values)) if len(values) == 1 else "UNKNOWN"


def decision_response(provider, path):
    summary = path == "/api/decisions/summary"
    requested = path.rsplit("/", 1)[-1]
    rows = []
    if summary or re.fullmatch(r"ses_[0-9a-f]{24}", requested):
        rows = list(reversed(provider.get_decisions_data(limit=-1, public=True)["decisions"]))
        if not summary:
            rows = [r for r in rows if r["session_id"] == requested]
    meta = labels("decision_log", common(rows, "provenance"), "done" if rows else "NOT RUN",
                  common(rows, "policy_profile"))
    if not rows:
        return (200 if summary else 404), {**meta, "data": None, "empty": "NO DATA"}
    if not summary:
        decisions = []
        for row in rows:
            item = {k:v for k,v in row.items() if k not in ("session_id","visitor_id","tier")}
            decisions.append({**item, "tier_decided": row["tier"],
                              "demo_label": "LAB_DEMO_NOT_ML" if row["policy_profile"] == "LAB_DEMO" else None})
        return 200, {**meta, "data": {"session_id": requested, "decisions": decisions}}
    counts = {k: dict(Counter(r[k] for r in rows)) for k in
              ("tier","stage","provenance","policy_profile","score_source")}
    times = sorted(r["latency_ms"] for r in rows if r["latency_ms"] is not None)
    latency = None if not times else dict(min=times[0], median=median(times),
                                          p95=times[math.ceil(.95*len(times))-1], max=times[-1])
    return 200, {**meta, "data": {"counts": counts, "total_sessions": len({r["session_id"] for r in rows}),
                 "latency_ms": latency, "latency_label": "engine compute time, not end-to-end"}}


def _parse_iso(ts_val):
    if not isinstance(ts_val, str) or not ts_val.strip():
        return None
    text = ts_val.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _classify_snapshot_client_family(feats: dict[str, Any]) -> str:
    """Classify client family from v2 indicators without mislabeling missing legacy fingerprints."""
    if not isinstance(feats, dict):
        return "AMBIGUOUS_OR_MALFORMED"
    req_flags = ("s1_is_openssh", "s1_is_libssh", "s1_is_paramiko", "s1_is_go")
    if not all(k in feats for k in req_flags):
        return "UNAVAILABLE_LEGACY"
    active: list[str] = []
    for label, key in (
        ("OpenSSH", "s1_is_openssh"),
        ("libssh", "s1_is_libssh"),
        ("Paramiko", "s1_is_paramiko"),
        ("Go", "s1_is_go"),
    ):
        val = feats.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or val not in (0, 1):
            return "AMBIGUOUS_OR_MALFORMED"
        if int(val) == 1:
            active.append(label)
    if len(active) > 1:
        return "AMBIGUOUS_OR_MALFORMED"
    if len(active) == 1:
        return active[0]
    ver_len = feats.get("s1_ver_len", 0)
    if isinstance(ver_len, bool) or not isinstance(ver_len, (int, float)) or float(ver_len) <= 0:
        return "MISSING_VERSION"
    return "Unknown"


def _empty_prospective_health():
    return {
        "captured_snapshots": 0,
        "completed_observations": 0,
        "eligible_records": 0,
        "exported_records": None,
        "export_manifest": None,
        "identity": {"attributed": 0, "unattributed": 0},
        "visitor_diversity": {"unique_attributed_visitors": 0, "top_visitor_share": 0.0},
        "boundaries": {"primary": 0, "fallback": 0, "other": 0, "missing_s3": 0, "missing_reasons": {}},
        "ordering": {"verified": 0, "unverified": 0},
        "outcomes": {
            "positive": 0,
            "negative": 0,
            "incomplete": 0,
            "unknown": 0,
            "interrupted": 0,
            "awaiting_outcome": 0,
        },
        "duplicates": {
            "repeated_s3_sessions": 0,
            "rejected_duplicate_s3_attempts": 0,
            "rejected_outcome_and_stale_events": 0,
        },
        "feature_integrity": {
            "complete": 0,
            "incomplete": 0,
            "s3_precmd_v2_complete": 0,
            "s3_precmd_v2_incomplete": 0,
            "invalid_values": 0,
            "post_decision_leakage": 0,
        },
        "schema_integrity": {
            "snapshot_schema_expected": _EXPECTED_SNAPSHOT_VERSION,
            "snapshot_versions": {},
            "prospective_v2_compatible": 0,
            "legacy_only_snapshots": 0,
            "schema_mismatches": 0,
        },
        "client_families": {},
        "unique_client_families": 0,
        "daily_volume": {},
        "collection_period": {"min_decision_timestamp": None, "max_decision_timestamp": None, "active_days": 0},
        "sensor_distribution": {"sensor_column_available": False, "distinct_sensors": 0, "sensors": {}},
        "by_provenance": {},
        "readiness": {
            "min_required_sessions": 500,
            "min_required_positives": 50,
            "live_eligible_v2": 0,
            "live_positives_v2": 0,
            "live_unique_attributed_visitors": 0,
            "live_unique_client_families": 0,
            "live_top_visitor_share": 0.0,
            "live_active_days": 0,
            "live_maturity_gate_met": False,
            "combined_eligible_v2": 0,
            "combined_positives_v2": 0,
            "statistically_adequate_claim_allowed": False,
        },
        "eligible_records_v2": 0,
        "provenance_counts": {},
        "policy_profile_counts": {},
    }


def _read_export_manifest(manifest_path):
    if not manifest_path:
        return None, None
    p = Path(manifest_path)
    if not p.is_file():
        return None, None
    try:
        manifest = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return None, None
        eligible = manifest.get("eligible_rows")
        dataset_path = manifest.get("dataset_path")
        actual_rows = None
        if isinstance(dataset_path, str) and Path(dataset_path).is_file():
            with Path(dataset_path).open("r", encoding="utf-8") as fh:
                actual_rows = sum(1 for line in fh if line.strip())
        exported_count = actual_rows if actual_rows is not None else (int(eligible) if isinstance(eligible, int) else None)
        return exported_count, {
            "schema_version": manifest.get("schema_version"),
            "dataset_sha256": manifest.get("dataset_sha256"),
            "eligible_rows_manifest": eligible,
            "dataset_rows_verified": actual_rows,
        }
    except Exception:
        return None, None


def compute_prospective_health(conn, export_manifest_path=None):
    """Compute privacy-safe prospective S3 collection health metrics from read-only SQLite."""
    summary = _empty_prospective_health()
    exported_count, export_meta = _read_export_manifest(export_manifest_path)
    summary["exported_records"] = exported_count
    summary["export_manifest"] = export_meta

    if conn is None:
        return {**summary, "_provenances": [], "_profiles": [], "_has_data": False}

    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "s3_decision_snapshots" not in tables or "s3_session_outcomes" not in tables:
        return {**summary, "_provenances": [], "_profiles": [], "_has_data": False}

    snapshots = [dict(r) for r in conn.execute("SELECT * FROM s3_decision_snapshots").fetchall()]
    outcomes = [dict(r) for r in conn.execute("SELECT * FROM s3_session_outcomes").fetchall()]
    outcomes_by_key = {o["session_key"]: o for o in outcomes}

    if "decision_log" in tables:
        for row in conn.execute(
            "SELECT COUNT(*) AS n FROM decision_log WHERE stage = 'S3' GROUP BY session_id HAVING COUNT(*) > 1"
        ).fetchall():
            summary["duplicates"]["repeated_s3_sessions"] += 1
            summary["duplicates"]["rejected_duplicate_s3_attempts"] += int(row["n"]) - 1

    provenance_counts = Counter()
    profile_counts = Counter()
    snapshot_versions = Counter()
    missing_reasons = Counter()
    client_family_counts = Counter()
    daily_volume = Counter()
    sensor_counts = Counter()
    attributed_visitor_counts = Counter()
    prov_buckets = {}
    decision_ts_list = []
    raw_provenances = []
    raw_profiles = []
    snap_cols = {row[1] for row in conn.execute("PRAGMA table_info(s3_decision_snapshots)").fetchall()}
    has_sensor_col = "sensor" in snap_cols

    def _get_prov_bucket(p_key):
        if p_key not in prov_buckets:
            prov_buckets[p_key] = {
                "captured_snapshots": 0,
                "completed_observations": 0,
                "eligible_records": 0,
                "eligible_records_v2": 0,
                "positive_v2": 0,
                "negative_v2": 0,
                "incomplete": 0,
                "interrupted": 0,
                "unknown": 0,
                "awaiting_outcome": 0,
                "unattributed": 0,
                "missing_s3": 0,
                "schema_mismatches": 0,
                "_visitors": Counter(),
                "_families": Counter(),
                "_days": Counter(),
                "_ts": [],
            }
        return prov_buckets[p_key]

    for snap in snapshots:
        summary["captured_snapshots"] += 1
        snap_ver = str(snap.get("snapshot_version") or "UNKNOWN")
        snapshot_versions[snap_ver] += 1
        snap_ver_ok = snap_ver == _EXPECTED_SNAPSHOT_VERSION
        if not snap_ver_ok:
            summary["schema_integrity"]["schema_mismatches"] += 1
        prov = str(snap.get("provenance") or "UNKNOWN").upper()
        prof = str(snap.get("policy_profile") or "UNKNOWN")
        provenance_counts[prov] += 1
        profile_counts[prof] += 1
        raw_provenances.append(prov)
        raw_profiles.append(prof)
        pb = _get_prov_bucket(prov)
        pb["captured_snapshots"] += 1
        if not snap_ver_ok:
            pb["schema_mismatches"] += 1

        if has_sensor_col:
            sensor_val = str(snap.get("sensor") or "MISSING")
            sensor_counts[sensor_val] += 1

        id_status = str(snap.get("identity_status") or "ATTRIBUTED")
        if id_status == "ATTRIBUTED":
            summary["identity"]["attributed"] += 1
            vid = str(snap.get("visitor_id") or "")
            if vid:
                attributed_visitor_counts[vid] += 1
                pb["_visitors"][vid] += 1
        else:
            summary["identity"]["unattributed"] += 1
            pb["unattributed"] += 1

        boundary = str(snap.get("boundary_event") or "")
        if boundary in _PRIMARY_BOUNDARIES:
            summary["boundaries"]["primary"] += 1
        elif boundary in _FALLBACK_BOUNDARIES:
            summary["boundaries"]["fallback"] += 1
        else:
            summary["boundaries"]["other"] += 1

        seq = snap.get("event_seq")
        ordering_ok = (
            snap.get("ordering_guarantee") == "INTERNAL_MONOTONIC_SEQ"
            and seq is not None
            and not isinstance(seq, bool)
            and isinstance(seq, int)
            and seq >= 1
        )
        if ordering_ok:
            summary["ordering"]["verified"] += 1
        else:
            summary["ordering"]["unverified"] += 1

        # Parse and validate S3 feature integrity without mutating SQLite
        feat_complete = False
        feat_v2_complete = False
        feat_finite = True
        feat_leak_free = True
        fam_label = "AMBIGUOUS_OR_MALFORMED"
        try:
            feats = json.loads(snap["features_json"])
            if not isinstance(feats, dict):
                raise ValueError("features_json must be an object")
            fam_label = _classify_snapshot_client_family(feats)
            feat_complete = all(k in feats for k in _CANONICAL_S3_COUNTERS)
            feat_v2_complete = all(k in feats for k in _CANONICAL_S3_PRECMD)
            for k, v in feats.items():
                if (
                    k in _POST_DECISION_KEYS
                    or k.startswith(("s4_", "s5_"))
                    or k not in _CANONICAL_S3_ALLOWLIST
                ):
                    feat_leak_free = False
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                    feat_finite = False
                elif k in _CANONICAL_S3_PRECMD and (float(v) < 0 or not float(v).is_integer()):
                    feat_v2_complete = False
        except Exception:
            feat_complete = False
            feat_v2_complete = False
            feat_finite = False
        client_family_counts[fam_label] += 1
        pb["_families"][fam_label] += 1

        if feat_complete:
            summary["feature_integrity"]["complete"] += 1
        else:
            summary["feature_integrity"]["incomplete"] += 1
        if feat_v2_complete and feat_finite and feat_leak_free:
            summary["feature_integrity"]["s3_precmd_v2_complete"] += 1
            summary["schema_integrity"]["prospective_v2_compatible"] += 1
        else:
            summary["feature_integrity"]["s3_precmd_v2_incomplete"] += 1
            if feat_complete:
                summary["schema_integrity"]["legacy_only_snapshots"] += 1
            else:
                summary["schema_integrity"]["schema_mismatches"] += 1
        if not feat_finite:
            summary["feature_integrity"]["invalid_values"] += 1
        if not feat_leak_free:
            summary["feature_integrity"]["post_decision_leakage"] += 1

        out = outcomes_by_key.get(snap["session_key"])
        dec_ts = _parse_iso(snap.get("decision_timestamp"))
        if dec_ts is not None:
            iso_str = dec_ts.isoformat()
            day_str = dec_ts.date().isoformat()
            decision_ts_list.append(iso_str)
            daily_volume[day_str] += 1
            pb["_ts"].append(iso_str)
            pb["_days"][day_str] += 1
        if out is None:
            summary["outcomes"]["awaiting_outcome"] += 1
            pb["awaiting_outcome"] += 1
            continue

        obs_complete = int(out.get("observation_complete") or 0) == 1
        interrupted = int(out.get("interrupted") or 0) == 1
        status = str(out.get("outcome_status") or "UNKNOWN").upper()
        val_label = out.get("value_label")

        if status == "POSITIVE":
            summary["outcomes"]["positive"] += 1
        elif status == "NEGATIVE" and obs_complete and not interrupted and val_label == 0:
            summary["outcomes"]["negative"] += 1
        elif status == "INCOMPLETE":
            summary["outcomes"]["incomplete"] += 1
            pb["incomplete"] += 1
        else:
            summary["outcomes"]["unknown"] += 1
            pb["unknown"] += 1

        if interrupted:
            summary["outcomes"]["interrupted"] += 1
            pb["interrupted"] += 1

        closed_ts = _parse_iso(out.get("closed_at_utc"))
        ts_consistent = (
            dec_ts is not None
            and (out.get("closed_at_utc") is None or (closed_ts is not None and closed_ts >= dec_ts))
        )
        completed_valid = (
            out.get("s3_snapshot_status") == "CAPTURED"
            and obs_complete
            and not interrupted
            and status in ("POSITIVE", "NEGATIVE")
            and val_label in (0, 1)
            and ts_consistent
        )
        if completed_valid:
            summary["completed_observations"] += 1
            pb["completed_observations"] += 1
            if (
                prov in _ALLOWED_PROSPECTIVE_PROVENANCES
                and id_status == "ATTRIBUTED"
                and snap_ver_ok
                and ordering_ok
                and feat_complete
                and feat_finite
                and feat_leak_free
            ):
                summary["eligible_records"] += 1
                pb["eligible_records"] += 1
            if (
                prov in _ALLOWED_PROSPECTIVE_PROVENANCES
                and id_status == "ATTRIBUTED"
                and snap_ver_ok
                and ordering_ok
                and feat_v2_complete
                and feat_finite
                and feat_leak_free
            ):
                summary["eligible_records_v2"] += 1
                pb["eligible_records_v2"] += 1
                if val_label == 1:
                    pb["positive_v2"] += 1
                else:
                    pb["negative_v2"] += 1

    for out in outcomes:
        summary["duplicates"]["rejected_outcome_and_stale_events"] += int(out.get("duplicate_events_ignored") or 0)
        if out.get("s3_snapshot_status") == "MISSING_S3_BOUNDARY":
            summary["boundaries"]["missing_s3"] += 1
            missing_reasons[str(out.get("missing_reason") or "unspecified")] += 1
            out_prov = str(out.get("outcome_provenance") or "UNKNOWN").upper()
            _get_prov_bucket(out_prov)["missing_s3"] += 1

    summary["boundaries"]["missing_reasons"] = dict(sorted(missing_reasons.items()))
    summary["schema_integrity"]["snapshot_versions"] = dict(sorted(snapshot_versions.items()))
    summary["provenance_counts"] = dict(sorted(provenance_counts.items()))
    summary["policy_profile_counts"] = dict(sorted(profile_counts.items()))

    real_family_keys = {"OpenSSH", "Go", "libssh", "Paramiko", "Unknown"}
    summary["client_families"] = dict(sorted(client_family_counts.items()))
    summary["unique_client_families"] = sum(
        1 for fam, cnt in client_family_counts.items() if fam in real_family_keys and cnt > 0
    )
    summary["visitor_diversity"]["unique_attributed_visitors"] = len(attributed_visitor_counts)
    total_attr = summary["identity"]["attributed"]
    summary["visitor_diversity"]["top_visitor_share"] = (
        round(max(attributed_visitor_counts.values()) / total_attr, 6)
        if total_attr > 0 and attributed_visitor_counts
        else 0.0
    )
    summary["daily_volume"] = dict(sorted(daily_volume.items()))
    summary["collection_period"] = {
        "min_decision_timestamp": min(decision_ts_list) if decision_ts_list else None,
        "max_decision_timestamp": max(decision_ts_list) if decision_ts_list else None,
        "active_days": len(daily_volume),
    }
    if has_sensor_col:
        summary["sensor_distribution"] = {
            "sensor_column_available": True,
            "distinct_sensors": len(sensor_counts),
            "sensors": dict(sorted(sensor_counts.items())),
        }
    else:
        summary["sensor_distribution"] = {
            "sensor_column_available": False,
            "distinct_sensors": 1 if summary["captured_snapshots"] > 0 else 0,
            "sensors": {},
        }

    formatted_by_prov = {}
    for p_key, pb in sorted(prov_buckets.items()):
        v_counts = pb.pop("_visitors")
        f_counts = pb.pop("_families")
        d_counts = pb.pop("_days")
        ts_vals = pb.pop("_ts")
        attr_n = sum(v_counts.values())
        pb["unique_attributed_visitors"] = len(v_counts)
        pb["top_visitor_share"] = (
            round(max(v_counts.values()) / attr_n, 6) if attr_n > 0 and v_counts else 0.0
        )
        pb["client_families"] = dict(sorted(f_counts.items()))
        pb["unique_client_families"] = sum(
            1 for fam, cnt in f_counts.items() if fam in real_family_keys and cnt > 0
        )
        pb["daily_volume"] = dict(sorted(d_counts.items()))
        pb["collection_period"] = {
            "min_decision_timestamp": min(ts_vals) if ts_vals else None,
            "max_decision_timestamp": max(ts_vals) if ts_vals else None,
            "active_days": len(d_counts),
        }
        formatted_by_prov[p_key] = pb
    summary["by_provenance"] = formatted_by_prov

    live_b = formatted_by_prov.get("LIVE", {})
    live_el = int(live_b.get("eligible_records_v2", 0))
    live_pos = int(live_b.get("positive_v2", 0))
    comb_pos = sum(int(v.get("positive_v2", 0)) for v in formatted_by_prov.values())
    summary["readiness"] = {
        "min_required_sessions": 500,
        "min_required_positives": 50,
        "live_eligible_v2": live_el,
        "live_positives_v2": live_pos,
        "live_unique_attributed_visitors": int(live_b.get("unique_attributed_visitors", 0)),
        "live_unique_client_families": int(live_b.get("unique_client_families", 0)),
        "live_top_visitor_share": float(live_b.get("top_visitor_share", 0.0)),
        "live_active_days": int(live_b.get("collection_period", {}).get("active_days", 0)),
        "live_maturity_gate_met": bool(live_el >= 500 and live_pos >= 50),
        "combined_eligible_v2": summary["eligible_records_v2"],
        "combined_positives_v2": comb_pos,
        "statistically_adequate_claim_allowed": False,
    }
    has_data = bool(snapshots or outcomes)
    return {**summary, "_provenances": raw_provenances, "_profiles": raw_profiles, "_has_data": has_data}


def prospective_health_response(server):
    """Return standardized /api/prospective/health envelope without leaking raw IDs or IPs."""
    conn = server._get_db_connection()
    try:
        raw = compute_prospective_health(
            conn,
            export_manifest_path=getattr(server, "export_manifest_path", None),
        )
    finally:
        if conn is not None:
            conn.close()

    provs = raw.pop("_provenances", [])
    profs = raw.pop("_profiles", [])
    has_data = raw.pop("_has_data", False)

    unique_provs = set(provs)
    if not unique_provs:
        scope = "UNKNOWN"
    elif len(unique_provs) == 1:
        scope = next(iter(unique_provs))
    else:
        scope = "MIXED"

    unique_profs = {p if p in ("DEFAULT", "LAB_DEMO") else "UNKNOWN" for p in profs}
    profile = next(iter(unique_profs)) if len(unique_profs) == 1 else "UNKNOWN"
    status_label = "ok" if has_data else "NO DATA"
    meta = labels(
        "s3_decision_snapshots+s3_session_outcomes",
        scope if scope in ("SYNTHETIC", "LAB", "LIVE", "UNKNOWN") else "UNKNOWN",
        "done" if has_data else "NOT RUN",
        profile,
    )
    return 200, {
        **meta,
        "status": status_label,
        "source": scope,
        "policy_profile": profile,
        "data": raw if has_data else None,
        "summary": raw,
        "empty": None if has_data else "NO DATA",
    }
