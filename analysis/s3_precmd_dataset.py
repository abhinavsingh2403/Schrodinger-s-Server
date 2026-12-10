"""Pre-command Stage S3 (`s3_precmd_v2`) dataset builder and integrity validator.

Extracts strictly leakage-resistant S1/S2/pre-command-PTY features using the exact
same extractor rules (`extract_precmd_s3_session` / `SessionFeatureExtractor`) used
at live runtime, enforces chronological ordering and IP-disjoint split isolation,
pseudonymizes session and visitor identifiers, and writes gitignored Parquet splits
alongside an anonymized manifest.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence

import duckdb

from gatekeeper.feature_extractor import extract_precmd_s3_session, parse_event_timestamp
from gatekeeper.features import (
    S3_PRECMD_SCHEMA_SPECS,
    S3_PRECMD_SCHEMA_VERSION,
    STAGE_ALLOWED_FEATURES,
    get_s3_precmd_features,
    validate_s3_precmd_schema,
)
from gatekeeper.visitor_memory import derive_visitor_id

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENT_PREFIX_DIR = PROJECT_ROOT / "data" / "event_prefix_study"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "results" / "exp1_precmd_dataset_20261209"
DEFAULT_SPLITS_PATH = PROJECT_ROOT / "results" / "exp0" / "splits.json"
DEFAULT_DATASET_SALT = b"schrodinger-s3-precmd-v2-salt"

# Lightweight event projection keeping only fields inspected by S3 pre-command & outcome logic.
_PROJECTED_EVENT_KEYS = (
    "eventid",
    "ts",
    "timestamp",
    "time",
    "seq",
    "event_uid",
    "event_uuid",
    "sensor",
    "session",
    "src_ip",
    "version",
    "hassh",
    "kexAlgs",
    "keyAlgs",
    "encCS",
    "macCS",
    "compCS",
    "width",
    "height",
    "username",
    "password",
    "input",
    "command",
    "cmd",
    "exec",
    "is_exec",
    "url",
    "outfile",
    "filename",
    "shasum",
    "dst_ip",
    "dst_port",
)

_RAW_IPV4_RE = re.compile(
    r"(?<![0-9.])(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?![0-9.])"
)
_LEGACY_S3_FEATURE_KEYS = frozenset(STAGE_ALLOWED_FEATURES["S3"])
_BANNED_EXPORT_KEYS = frozenset({"src_ip", "source_ip", "visitor_ip", "raw_ip", "session", "commands"})


def _iter_json_lines(path: Path) -> Iterator[dict[str, Any]]:
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def _project_event(ev: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in _PROJECTED_EVENT_KEYS:
        if k in ev and ev[k] is not None:
            out[k] = ev[k]
    return out


def _process_day_file(
    day_name: str,
    day_path: Path,
    *,
    excluded_ips: set[str],
    seen_session_keys: set[str],
    salt: bytes,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> tuple[list[dict[str, Any]], set[str], dict[str, Any]]:
    """Stream one daily Cowrie event file in two passes without storing non-S3 sessions."""
    validate_s3_precmd_schema(schema_version)

    # Pass 1: track completeness, S3 candidate reachability, timestamps, and source IPs.
    sess_has_connect: set[tuple[str, str]] = set()
    sess_has_closed: set[tuple[str, str]] = set()
    sess_s3_cand: set[tuple[str, str]] = set()
    sess_bad_ts: set[tuple[str, str]] = set()
    sess_ips: dict[tuple[str, str], str] = {}
    all_sessions: set[tuple[str, str]] = set()
    day_all_ips: set[str] = set()
    invalid_records = 0

    for ev in _iter_json_lines(day_path):
        raw_sid = ev.get("session")
        if raw_sid is None or not str(raw_sid).strip():
            invalid_records += 1
            continue
        sid = str(raw_sid).strip()
        sensor = str(ev.get("sensor") or "").strip()
        skey = (sensor, sid)
        all_sessions.add(skey)

        raw_ip = ev.get("src_ip")
        if raw_ip is not None and str(raw_ip).strip():
            ip_str = str(raw_ip).strip()
            sess_ips.setdefault(skey, ip_str)
            day_all_ips.add(ip_str)

        eid = str(ev.get("eventid") or "").strip()
        if eid == "cowrie.session.connect":
            sess_has_connect.add(skey)
        elif eid == "cowrie.session.closed":
            sess_has_closed.add(skey)
        elif eid in ("cowrie.login.success", "cowrie.client.size", "cowrie.command.input"):
            sess_s3_cand.add(skey)

        raw_seq = ev.get("seq")
        has_valid_seq = isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq >= 1
        if not has_valid_seq and parse_event_timestamp(ev) is None:
            sess_bad_ts.add(skey)

    exclusions: Counter[str] = Counter()
    candidates: set[tuple[str, str]] = set()

    for skey in all_sessions:
        ip_str = sess_ips.get(skey, "")
        if ip_str and ip_str in excluded_ips:
            exclusions["ip_overlap_purged"] += 1
            continue
        if skey in sess_bad_ts:
            exclusions["missing_or_invalid_timestamp"] += 1
            continue
        if skey not in sess_has_connect or skey not in sess_has_closed:
            exclusions["incomplete_session_missing_connect_or_closed"] += 1
            continue
        if skey not in sess_s3_cand:
            exclusions["not_s3_reached"] += 1
            continue
        candidates.add(skey)

    # Pass 2: collect projected events strictly for surviving S3 candidate sessions.
    candidate_events: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for ev in _iter_json_lines(day_path):
        raw_sid = ev.get("session")
        if raw_sid is None or not str(raw_sid).strip():
            continue
        skey = (str(ev.get("sensor") or "").strip(), str(raw_sid).strip())
        if skey in candidates:
            candidate_events[skey].append(_project_event(ev))

    rows: list[dict[str, Any]] = []
    cutoff_counts: Counter[str] = Counter()
    positives = 0

    for skey in sorted(candidates):
        res = extract_precmd_s3_session(
            candidate_events[skey],
            schema_version=schema_version,
            require_complete=True,
            require_strict_order=True,
        )
        if not res["eligible"]:
            exclusions[str(res["exclusion_reason"] or "ineligible")] += 1
            continue

        sensor, sid = skey
        pseudo_session = derive_visitor_id(f"precmd_session:{sensor}:{sid}", salt)
        if pseudo_session in seen_session_keys:
            exclusions["session_overlap_purged"] += 1
            continue
        seen_session_keys.add(pseudo_session)

        raw_ip = sess_ips.get(skey, "")
        if raw_ip:
            visitor_id = f"vis_{derive_visitor_id(raw_ip, salt)[:12]}"
            identity_status = "ATTRIBUTED"
        else:
            visitor_id = f"unattr_{derive_visitor_id(f'{sensor}:{sid}', salt)[:12]}"
            identity_status = "MISSING_SOURCE_IP"

        feats = res["features"]
        outcome = res["outcome"]
        label = int(outcome["value_label"])
        positives += label
        cutoff_name = str(res["boundary"].get("cutoff_event") or "NO_POST_S3_CUTOFF")
        cutoff_counts[cutoff_name] += 1

        feature_names = get_s3_precmd_features(schema_version)
        row: dict[str, Any] = {
            "session_key": pseudo_session,
            "visitor_id": visitor_id,
            "identity_status": identity_status,
            "day": day_name,
            "schema_version": schema_version,
            **{name: int(feats[name]) for name in feature_names},
            "v_full": label,
            "distinct_cmd_count": int(outcome["distinct_cmd_count"]),
            "has_transfer": int(outcome["has_transfer"]),
            "has_tcpip": int(outcome["has_tcpip"]),
            "cutoff_event": cutoff_name,
        }
        rows.append(row)

    stats = {
        "day": day_name,
        "source_file": day_path.name,
        "total_sessions_scanned": len(all_sessions),
        "invalid_event_lines": invalid_records,
        "eligible_sessions": len(rows),
        "positives": positives,
        "negatives": len(rows) - positives,
        "base_rate": round(positives / max(1, len(rows)), 6) if rows else 0.0,
        "exclusions": dict(sorted(exclusions.items())),
        "cutoff_event_distribution": dict(sorted(cutoff_counts.items())),
    }
    return rows, day_all_ips, stats


def validate_precmd_dataset_rows(
    split_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Validate schema, feature completeness, privacy, binary labels, and split isolation."""
    validate_s3_precmd_schema(schema_version)
    feature_names = get_s3_precmd_features(schema_version)
    split_sessions: dict[str, set[str]] = {}
    split_visitors: dict[str, set[str]] = {}
    completeness: dict[str, dict[str, Any]] = {}
    privacy_violations = 0
    schema_errors: list[str] = []

    for split_name, rows in split_rows.items():
        sess_set: set[str] = set()
        vis_set: set[str] = set()
        nonnull_counts = {f: 0 for f in feature_names}
        nonzero_counts = {f: 0 for f in feature_names}
        pos_cnt = 0

        for idx, row in enumerate(rows):
            if row.get("schema_version") != schema_version:
                schema_errors.append(f"{split_name}[{idx}]: bad schema_version={row.get('schema_version')!r}")
            bad_legacy = [k for k in _LEGACY_S3_FEATURE_KEYS if k in row]
            if bad_legacy:
                schema_errors.append(f"{split_name}[{idx}]: contains legacy keys {bad_legacy}")
            for banned in _BANNED_EXPORT_KEYS:
                if banned in row:
                    privacy_violations += 1
            for k, v in row.items():
                if isinstance(v, str) and _RAW_IPV4_RE.search(v):
                    privacy_violations += 1

            skey = row.get("session_key")
            if not isinstance(skey, str) or not skey:
                schema_errors.append(f"{split_name}[{idx}]: missing session_key")
            else:
                if skey in sess_set:
                    schema_errors.append(f"{split_name}[{idx}]: duplicate session_key {skey}")
                sess_set.add(skey)
            vid = row.get("visitor_id")
            if isinstance(vid, str) and row.get("identity_status") == "ATTRIBUTED":
                vis_set.add(vid)

            lbl = row.get("v_full")
            if isinstance(lbl, bool) or lbl not in (0, 1):
                schema_errors.append(f"{split_name}[{idx}]: invalid binary label {lbl!r}")
            else:
                pos_cnt += int(lbl)

            for feat in feature_names:
                if feat not in row:
                    schema_errors.append(f"{split_name}[{idx}]: missing feature {feat!r}")
                    continue
                val = row[feat]
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    schema_errors.append(f"{split_name}[{idx}]: invalid int feature {feat}={val!r}")
                else:
                    nonnull_counts[feat] += 1
                    if val > 0:
                        nonzero_counts[feat] += 1

        split_sessions[split_name] = sess_set
        split_visitors[split_name] = vis_set
        n_rows = len(rows)
        completeness[split_name] = {
            "rows": n_rows,
            "positives": pos_cnt,
            "negatives": n_rows - pos_cnt,
            "base_rate": round(pos_cnt / max(1, n_rows), 6) if n_rows else 0.0,
            "complete_rows": min(nonnull_counts.values()) if n_rows else 0,
            "feature_completeness_fraction": {
                f: round(nonnull_counts[f] / max(1, n_rows), 6) if n_rows else 0.0
                for f in feature_names
            },
            "feature_nonzero_fraction": {
                f: round(nonzero_counts[f] / max(1, n_rows), 6) if n_rows else 0.0
                for f in feature_names
            },
        }

    # Check pairwise cross-split session and visitor isolation
    cross_session_overlap = 0
    cross_visitor_overlap = 0
    names = list(split_rows.keys())
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            cross_session_overlap += len(split_sessions[names[i]] & split_sessions[names[j]])
            cross_visitor_overlap += len(split_visitors[names[i]] & split_visitors[names[j]])

    passed = (
        privacy_violations == 0
        and len(schema_errors) == 0
        and cross_session_overlap == 0
        and cross_visitor_overlap == 0
    )
    return {
        "passed": passed,
        "schema_version": schema_version,
        "privacy_violations": privacy_violations,
        "schema_errors": schema_errors[:25],
        "schema_error_count": len(schema_errors),
        "cross_split_session_overlap": cross_session_overlap,
        "cross_split_visitor_overlap": cross_visitor_overlap,
        "splits": completeness,
    }


def _write_rows_parquet(
    rows: Sequence[Mapping[str, Any]],
    parquet_path: Path,
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> str:
    """Persist validated dataset rows to Parquet via DuckDB without committing raw logs."""
    feature_names = get_s3_precmd_features(schema_version)
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_jsonl = parquet_path.with_suffix(".tmp.jsonl")
    tmp_jsonl.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    conn = duckdb.connect()
    try:
        if rows:
            conn.execute(
                f"COPY (SELECT * FROM read_ndjson_auto('{tmp_jsonl.as_posix()}')) TO '{parquet_path.as_posix()}' (FORMAT PARQUET)"
            )
        else:
            cols_sql = ", ".join(
                [
                    "CAST(NULL AS VARCHAR) AS session_key",
                    "CAST(NULL AS VARCHAR) AS visitor_id",
                    "CAST(NULL AS VARCHAR) AS identity_status",
                    "CAST(NULL AS VARCHAR) AS day",
                    "CAST(NULL AS VARCHAR) AS schema_version",
                    *[f"CAST(0 AS INTEGER) AS {f}" for f in feature_names],
                    "CAST(0 AS INTEGER) AS v_full",
                    "CAST(0 AS INTEGER) AS distinct_cmd_count",
                    "CAST(0 AS INTEGER) AS has_transfer",
                    "CAST(0 AS INTEGER) AS has_tcpip",
                    "CAST(NULL AS VARCHAR) AS cutoff_event",
                ]
            )
            conn.execute(
                f"COPY (SELECT {cols_sql} WHERE FALSE) TO '{parquet_path.as_posix()}' (FORMAT PARQUET)"
            )
    finally:
        conn.close()
        if tmp_jsonl.exists():
            tmp_jsonl.unlink()
    return hashlib.sha256(parquet_path.read_bytes()).hexdigest()


def build_precmd_dataset(
    split_day_files: Mapping[str, Sequence[tuple[str, Path]]],
    *,
    output_dir: Path,
    salt: bytes = DEFAULT_DATASET_SALT,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Build IP-disjoint, pre-command S3 Parquet datasets and manifest from day archives."""
    validate_s3_precmd_schema(schema_version)
    feature_names = get_s3_precmd_features(schema_version)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    excluded_ips: set[str] = set()
    seen_session_keys: set[str] = set()
    split_rows: dict[str, list[dict[str, Any]]] = {}
    day_stats: dict[str, list[dict[str, Any]]] = {}
    parquet_artifacts: dict[str, dict[str, Any]] = {}

    for split_name, entries in split_day_files.items():
        rows_for_split: list[dict[str, Any]] = []
        split_seen_ips: set[str] = set()
        stats_list: list[dict[str, Any]] = []
        for day_name, path in entries:
            if not path.is_file():
                raise FileNotFoundError(f"Missing daily event archive for {split_name} ({day_name}): {path}")
            day_rows, day_ips, st = _process_day_file(
                day_name,
                path,
                excluded_ips=excluded_ips,
                seen_session_keys=seen_session_keys,
                salt=salt,
                schema_version=schema_version,
            )
            rows_for_split.extend(day_rows)
            split_seen_ips.update(day_ips)
            stats_list.append(st)
        excluded_ips.update(split_seen_ips)
        split_rows[split_name] = rows_for_split
        day_stats[split_name] = stats_list
        pq_path = out_dir / f"{split_name}_{schema_version}.parquet"
        pq_sha = _write_rows_parquet(rows_for_split, pq_path, schema_version=schema_version)
        parquet_artifacts[split_name] = {
            "path": str(pq_path),
            "filename": pq_path.name,
            "rows": len(rows_for_split),
            "sha256": pq_sha,
            "size_bytes": pq_path.stat().st_size,
        }

    validation = validate_precmd_dataset_rows(split_rows, schema_version=schema_version)
    manifest = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "schema_version": schema_version,
        "features": list(feature_names),
        "feature_specs": S3_PRECMD_SCHEMA_SPECS[schema_version],
        "parquet_artifacts": parquet_artifacts,
        "day_statistics": day_stats,
        "validation": validation,
    }
    manifest_path = out_dir / f"manifest_{schema_version}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def discover_split_day_files(
    event_dir: Path = DEFAULT_EVENT_PREFIX_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
) -> dict[str, list[tuple[str, Path]]]:
    """Map `splits.json` train/validation/test days to locally available `.json.gz`/`.jsonl` files."""
    if not splits_path.is_file():
        raise FileNotFoundError(f"Missing splits configuration: {splits_path}")
    splits_cfg = json.loads(splits_path.read_text(encoding="utf-8")).get("splits", {})
    mapping: dict[str, list[tuple[str, Path]]] = {}
    for split_name in ("train", "validation", "test"):
        found: list[tuple[str, Path]] = []
        for day in splits_cfg.get(split_name, []):
            for suffix in (".json.gz", ".jsonl.gz", ".jsonl", ".json"):
                cand = Path(event_dir) / f"{day}{suffix}"
                if cand.is_file():
                    found.append((day, cand))
                    break
        mapping[split_name] = found
    if not any(mapping.values()):
        raise FileNotFoundError(f"No event-prefix daily files matching splits.json found in {event_dir}")
    return mapping


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build strict pre-command S3 dataset")
    parser.add_argument("--event-dir", type=Path, default=DEFAULT_EVENT_PREFIX_DIR)
    parser.add_argument("--splits", type=Path, default=DEFAULT_SPLITS_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--schema-version", type=str, default=S3_PRECMD_SCHEMA_VERSION)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        day_files = discover_split_day_files(args.event_dir, args.splits)
        manifest = build_precmd_dataset(
            day_files,
            output_dir=args.output_dir,
            schema_version=args.schema_version,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: Pre-command dataset build failed: {exc}", file=sys.stderr)
        return 1
    if not manifest["validation"]["passed"]:
        print("ERROR: Pre-command dataset validation failed.", file=sys.stderr)
        return 1
    print(f"Built {args.schema_version} dataset manifest at: {Path(args.output_dir) / f'manifest_{args.schema_version}.json'}")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
