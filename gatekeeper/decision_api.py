"""
decision_api.py: In-process and HTTP Decision API for Schrödinger's Server.

Per SPEC.md Section 5.2:
- Ingests Cowrie session events or stage queries
- Evaluates visitor memory and stage features
- Scores session (via ML model or rule fallback)
- Applies upward-only escalation policy
- Logs decision to SQLite WAL with latency measurement
- Fail-cheap rule: On any error, timeout, or missing input, defaults safely to T1
"""

from __future__ import annotations

import argparse
import http.server
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from gatekeeper.feature_extractor import SessionFeatureExtractor
from gatekeeper.features import S3_PRECMD_V3_FEATURES, S3_PRECMD_V4_FEATURES, stage_vector, STAGE_ALLOWED_FEATURES
from gatekeeper.policy import EscalationPolicy, SessionBudget, TIER_RANK
from gatekeeper.visitor_memory import VisitorMemory, derive_visitor_id, get_masked_id, resolve_visitor_identity

VALID_PROVENANCES = frozenset({"SYNTHETIC", "LAB", "LIVE", "UNKNOWN"})
S3_SNAPSHOT_SCHEMA_VERSION = "s3_snapshot_v1"
S3_OUTCOME_SCHEMA_VERSION = "s3_outcome_v1"
VALID_OUTCOME_STATUSES = frozenset({"POSITIVE", "NEGATIVE", "INCOMPLETE", "UNKNOWN"})
_S3_POST_DECISION_EXCLUDED_KEYS = frozenset({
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
})

CANONICAL_S3_FEATURE_KEYS = frozenset({
    # Stage S1 features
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
    # Stage S2 features
    "s2_auth_attempts",
    "s2_failed_logins",
    "s2_has_success",
    # Stage S3 features
    "s3_has_pty",
    "s3_term_width",
    "s3_term_height",
    "s3_is_exec",
    "has_pty",
    "pre_pty",
    *S3_PRECMD_V3_FEATURES,
    *S3_PRECMD_V4_FEATURES,
    # Canonical model_s3 counters (STAGE_ALLOWED_FEATURES["S3"])
    *STAGE_ALLOWED_FEATURES["S3"],
})


def _freeze_s3_snapshot_features(features: dict[str, Any]) -> dict[str, float | int]:
    """Return the canonical Stage S3 decision-time feature vector for scoring and snapshots.

    Allows only canonical Stage S1/S2/S3 features and safe scale-compatible S3 aliases,
    stripping all S4/S5 commands, file transfer counters, direct-TCPIP events, and
    non-canonical arbitrary fields.
    """
    frozen: dict[str, float | int] = {}
    for key in sorted(CANONICAL_S3_FEATURE_KEYS):
        if key not in features:
            continue
        val = features[key]
        if isinstance(val, bool):
            frozen[key] = 1 if val else 0
        elif isinstance(val, int):
            frozen[key] = val
        elif isinstance(val, float):
            if math.isfinite(val):
                frozen[key] = val
    # Populate canonical STAGE_ALLOWED_FEATURES["S3"] keys via the same safe alias rules scored by model_s3.
    for fname in STAGE_ALLOWED_FEATURES["S3"]:
        if fname in frozen:
            continue
        val = None
        for alt in SAFE_S3_FEATURE_ALIASES.get(fname, ()):
            if alt in features:
                val = features[alt]
                break
        frozen[fname] = _finite_float(val, 0.0)
    return frozen


def _validate_event_seq(event_seq: Any) -> int | None:
    """Validate optional positive integer event sequence; raises ValueError if invalid."""
    if event_seq is None:
        return None
    if isinstance(event_seq, bool) or not isinstance(event_seq, int) or event_seq < 1:
        raise ValueError(f"Invalid event_seq {event_seq!r}; expected positive integer >= 1")
    return event_seq

# Scale-compatible S3 feature aliases only. Excludes mismatched semantic scales
# such as s1_ver_len, s1_kex_count, s3_term_width, or raw strings (version, hassh).
SAFE_S3_FEATURE_ALIASES: dict[str, tuple[str, ...]] = {
    "cnt_session_connect": ("cnt_session_connect", "s1_session_connect", "session_connect"),
    "cnt_client_version": ("cnt_client_version",),
    "cnt_client_kex": ("cnt_client_kex",),
    "cnt_client_fingerprint": ("cnt_client_fingerprint",),
    "cnt_login_failed": ("cnt_login_failed", "s2_failed_logins", "n_login_failed"),
    "cnt_login_success": ("cnt_login_success", "s2_has_success", "login_success"),
    "cnt_client_size": ("cnt_client_size",),
    "cnt_client_var": ("cnt_client_var", "s3_client_var", "client_var"),
    "cnt_session_params": ("cnt_session_params", "s3_session_params", "session_params"),
}


def _finite_float(val: Any, default: float = 0.0) -> float:
    """Safely convert value to a finite float, defaulting on None/NaN/Inf/invalid."""
    if val is None:
        return default
    try:
        f_val = float(val)
        return f_val if math.isfinite(f_val) else default
    except (ValueError, TypeError):
        return default

try:
    from analysis.exp0_rules import PurePythonLogisticRegression
except ImportError:
    proj_root = Path(__file__).resolve().parent.parent
    if str(proj_root) not in sys.path:
        sys.path.insert(0, str(proj_root))
    from analysis.exp0_rules import PurePythonLogisticRegression


class DecisionEngine:
    """Core decision engine coordinating feature extraction, visitor memory, scoring, and policy."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        salt: bytes | str | None = None,
        policy: EscalationPolicy | None = None,
        model: Any | None = None,
        model_path: str | Path | None = None,
        memory: VisitorMemory | None = None,
        lab_mode: bool = False,
    ) -> None:
        self.db_path = str(db_path or getattr(memory, 'db_path', 'gatekeeper/gatekeeper.db'))
        if isinstance(salt, str):
            self.salt = salt.encode("utf-8")
        else:
            self.salt = salt or os.environ.get("VISITOR_SALT", "schrodinger-dev-salt-2026").encode("utf-8")
        self.memory = memory or VisitorMemory(self.db_path, salt=self.salt)
        self.lab_mode = lab_mode
        self.policy_profile = 'LAB_DEMO' if lab_mode else 'DEFAULT'
        self.policy = policy or (EscalationPolicy(config_path=Path(__file__).resolve().parent.parent / 'config/policy_lab.yaml')
                                 if lab_mode else EscalationPolicy(threshold_t2=0.50, threshold_t3=0.85))
        self.model = model
        self.model_metadata: dict[str, Any] = {}
        if self.model is None:
            self._load_model(model_path)
        self._init_decision_log()
        self.budget = SessionBudget(self.db_path)

    def _load_model(self, model_path: str | Path | None = None) -> None:
        """Safely load trained model artifact with fail-cheap fallback."""
        if model_path is not None:
            cand = Path(model_path)
            if cand.is_file():
                try:
                    loaded_model, metadata = PurePythonLogisticRegression.load_json(cand)
                    self.model = loaded_model
                    self.model_metadata = metadata
                    calibrated_th = float(metadata.get("threshold_10pct_budget", 0.045197))
                    if not self.lab_mode:
                        self.policy.thresholds_v2["S3"] = calibrated_th
                    return
                except Exception:
                    pass
            self.model = None
            self.model_metadata = {}
            return

        proj_root = Path(__file__).resolve().parent.parent
        candidates = [
            proj_root / "models" / "model_s3.json",
            proj_root / "results" / "exp0" / "model_s3.json",
            Path("models/model_s3.json"),
            Path("results/exp0/model_s3.json"),
        ]

        for cand in candidates:
            if cand.is_file():
                try:
                    loaded_model, metadata = PurePythonLogisticRegression.load_json(cand)
                    self.model = loaded_model
                    self.model_metadata = metadata
                    # Calibrated 10% escalation budget threshold from validation set
                    calibrated_th = float(metadata.get("threshold_10pct_budget", 0.045197))
                    if not self.lab_mode:
                        self.policy.thresholds_v2["S3"] = calibrated_th
                    return
                except Exception:
                    pass
        self.model = None
        self.model_metadata = {}

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_decision_log(self) -> None:
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS decision_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        visitor_id TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        score REAL NOT NULL,
                        tier_decided TEXT NOT NULL,
                        latency_ms REAL NOT NULL,
                        timestamp TEXT NOT NULL,
                        provenance TEXT NOT NULL DEFAULT 'UNKNOWN'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_decision_session
                    ON decision_log(session_id)
                    """
                )
                # Check for legacy databases missing provenance column
                cursor = conn.cursor()
                cursor.execute("PRAGMA table_info(decision_log)")
                cols = [row[1] for row in cursor.fetchall()]
                if "provenance" not in cols:
                    conn.execute("ALTER TABLE decision_log ADD COLUMN provenance TEXT NOT NULL DEFAULT 'UNKNOWN'")
                if 'policy_profile' not in cols:
                    conn.execute("ALTER TABLE decision_log ADD COLUMN policy_profile TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK(policy_profile IN ('UNKNOWN','DEFAULT','LAB_DEMO'))")
                if 'score_source' not in cols:
                    conn.execute("ALTER TABLE decision_log ADD COLUMN score_source TEXT NOT NULL DEFAULT 'UNKNOWN'")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS s3_decision_snapshots (
                        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_key TEXT NOT NULL UNIQUE,
                        visitor_id TEXT NOT NULL,
                        stage TEXT NOT NULL CHECK(stage = 'S3'),
                        snapshot_version TEXT NOT NULL,
                        event_seq INTEGER,
                        boundary_event TEXT NOT NULL,
                        ordering_guarantee TEXT NOT NULL,
                        decision_timestamp TEXT NOT NULL,
                        selected_tier TEXT NOT NULL,
                        score REAL NOT NULL,
                        score_source TEXT NOT NULL,
                        threshold_applied REAL NOT NULL,
                        decision_reason TEXT NOT NULL,
                        policy_profile TEXT NOT NULL,
                        provenance TEXT NOT NULL,
                        identity_status TEXT NOT NULL DEFAULT 'ATTRIBUTED',
                        features_json TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL
                    )
                    """
                )
                snap_cols = [
                    row[1]
                    for row in conn.execute("PRAGMA table_info(s3_decision_snapshots)").fetchall()
                ]
                if "identity_status" not in snap_cols:
                    conn.execute(
                        "ALTER TABLE s3_decision_snapshots ADD COLUMN identity_status TEXT NOT NULL DEFAULT 'ATTRIBUTED'"
                    )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_s3_snapshots_prov_ts
                    ON s3_decision_snapshots(provenance, decision_timestamp)
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS trg_s3_snapshot_no_update
                    BEFORE UPDATE ON s3_decision_snapshots
                    BEGIN
                        SELECT RAISE(ABORT, 's3_decision_snapshots is immutable');
                    END;
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS s3_session_outcomes (
                        session_key TEXT PRIMARY KEY,
                        visitor_id TEXT NOT NULL,
                        value_label INTEGER,
                        tier_served TEXT NOT NULL,
                        cmd_count INTEGER,
                        has_transfer INTEGER,
                        has_tcpip INTEGER,
                        outcome_source TEXT NOT NULL,
                        s3_snapshot_status TEXT NOT NULL DEFAULT 'UNSET',
                        missing_reason TEXT,
                        outcome_status TEXT NOT NULL DEFAULT 'UNKNOWN',
                        distinct_cmd_count INTEGER,
                        post_s3_event_count INTEGER,
                        observation_complete INTEGER NOT NULL DEFAULT 0,
                        interrupted INTEGER NOT NULL DEFAULT 0,
                        outcome_provenance TEXT NOT NULL DEFAULT 'UNKNOWN',
                        outcome_event_seq INTEGER,
                        duplicate_events_ignored INTEGER NOT NULL DEFAULT 0,
                        identity_status TEXT NOT NULL DEFAULT 'ATTRIBUTED',
                        closed_at_utc TEXT,
                        recorded_at_utc TEXT NOT NULL
                    )
                    """
                )
                out_cols = [
                    row[1]
                    for row in conn.execute("PRAGMA table_info(s3_session_outcomes)").fetchall()
                ]
                migrations = [
                    ("s3_snapshot_status", "TEXT NOT NULL DEFAULT 'UNSET'"),
                    ("missing_reason", "TEXT"),
                    ("outcome_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                    ("distinct_cmd_count", "INTEGER"),
                    ("post_s3_event_count", "INTEGER"),
                    ("observation_complete", "INTEGER NOT NULL DEFAULT 0"),
                    ("interrupted", "INTEGER NOT NULL DEFAULT 0"),
                    ("outcome_provenance", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                    ("outcome_event_seq", "INTEGER"),
                    ("duplicate_events_ignored", "INTEGER NOT NULL DEFAULT 0"),
                    ("identity_status", "TEXT NOT NULL DEFAULT 'ATTRIBUTED'"),
                    ("closed_at_utc", "TEXT"),
                ]
                for col_name, col_def in migrations:
                    if col_name not in out_cols:
                        conn.execute(f"ALTER TABLE s3_session_outcomes ADD COLUMN {col_name} {col_def}")
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_s3_snapshots_boundary_identity
                    ON s3_decision_snapshots(boundary_event, identity_status)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_s3_outcomes_status
                    ON s3_session_outcomes(s3_snapshot_status, outcome_status, observation_complete, interrupted)
                    """
                )
        except Exception:
            pass

    def score_features(self, stage: str, features: dict[str, Any]) -> tuple[float, str, str]:
        """Score stage features using loaded model or pre-declared heuristic fallback.
        
        Returns (score, score_source, model_name).
        """
        if stage == "S3":
            features = _freeze_s3_snapshot_features(features)
        if self.lab_mode:
            minimum = self.policy.cfg.get('lab_demo', {}).get('s5_min_commands')
            if stage == 'S5' and minimum is not None and features.get('session_command_count', 0) >= minimum:
                return 1.0, 'LAB_DEMO_NOT_ML_s5_command_count', 'LAB_DEMO_NOT_ML'
            requested = stage == 'S3' and features.get('s3_has_pty', features.get('has_pty', 0)) > 0
            return float(requested), 'lab_pty_mechanism', 'LAB_DEMO_NOT_ML'
        # 1. Learned ML model (S3 Post-Auth Channel Setup)
        if self.model is not None and stage == "S3":
            try:
                feature_names = self.model_metadata.get("features", [
                    "cnt_session_connect",
                    "cnt_client_version",
                    "cnt_client_kex",
                    "cnt_client_fingerprint",
                    "cnt_login_failed",
                    "cnt_login_success",
                    "cnt_client_size",
                    "cnt_client_var",
                    "cnt_session_params",
                ])
                aliases = self.model_metadata.get("feature_aliases", {})
                normalized = {}
                for fname in feature_names:
                    val = None
                    if fname in features:
                        val = features[fname]
                    else:
                        # Restrict alias resolution to scale-compatible counters so
                        # string lengths, alg counts, or terminal widths never skew logits.
                        safe_alts = SAFE_S3_FEATURE_ALIASES.get(fname, ())
                        meta_alts = aliases.get(fname, ()) if isinstance(aliases, dict) else ()
                        for alt in safe_alts:
                            if alt in features and (not meta_alts or alt in meta_alts or alt in safe_alts):
                                val = features[alt]
                                break
                    normalized[fname] = _finite_float(val, 0.0)
                if feature_names != STAGE_ALLOWED_FEATURES['S3']:
                    raise ValueError('Saved model feature schema does not match canonical S3')
                row = stage_vector('S3', normalized)

                if hasattr(self.model, "predict_proba_single"):
                    score = self.model.predict_proba_single(row)
                elif hasattr(self.model, "predict_proba"):
                    score = float(self.model.predict_proba([row])[0][1])
                else:
                    score = 0.0

                mname = self.model_metadata.get("model_name", "LogisticRegression(C=0.01)")
                return float(score), "ml_model_s3", mname
            except Exception:
                pass

        # 2. Custom model injected with predict_proba
        if self.model is not None and hasattr(self.model, "predict_proba") and not isinstance(self.model, PurePythonLogisticRegression):
            try:
                score = float(self.model.predict_proba([list(features.values())])[0][1])
                return score, "custom_model", "CustomModel"
            except Exception:
                pass

        # 3. Placeholder heuristic scores, not fitted rule probabilities.
        # In particular, the R7-labelled branch below does not execute a trained tree.
        has_success = _finite_float(features.get("s2_has_success", features.get("cnt_login_success", features.get("login_success", 0))))
        failed_logins = _finite_float(features.get("s2_failed_logins", features.get("cnt_login_failed", features.get("n_login_failed", 0))))
        has_pty = _finite_float(features.get("s3_has_pty", features.get("has_pty", 0)))

        if stage in ("S0", "S1"):
            return 0.05, "rule_r0_random", "R0_random"

        elif stage == "S2":
            has_pty_s2, has_transfer_s2 = self._s3_corroboration_signals(features)
            if has_pty_s2:
                return 0.80, "rule_r2_pty_requested", "R2_pty_requested"
            if has_transfer_s2:
                return 0.80, "heuristic_file_transfer", "HeuristicTransfer"
            if has_success > 0:
                # Supporting signal only (< tau_v2.S2=0.70 in DEFAULT mode):
                # successful login alone must not escalate bots at S2.
                return 0.50, "rule_r1_login_success", "R1_login_success"
            if failed_logins > 3:
                return 0.40, "rule_r6_failed_logins", "R6_failed_logins"
            return 0.10, "rule_r7_decision_tree", "R7_decision_tree"

        elif stage == "S3":
            if has_pty > 0 or _finite_float(features.get("cnt_client_size", 0)) > 0:
                return 0.80, "rule_r2_pty_requested", "R2_pty_requested"
            if failed_logins > 0:
                return 0.35, "rule_r6_failed_logins", "R6_failed_logins"
            return 0.1151, "rule_r6_failed_logins", "R6_failed_logins"

        elif stage in ("S4", "S5"):
            if (
                _finite_float(features.get("cnt_file_download", 0)) > 0
                or _finite_float(features.get("cnt_file_upload", 0)) > 0
                or _finite_float(features.get("cnt_direct_tcpip_request", 0)) > 0
            ):
                return 0.85, "heuristic_file_transfer", "HeuristicTransfer"
            if (
                _finite_float(features.get("s4_cmd1_has_pipe", 0)) > 0
                or _finite_float(features.get("s4_cmd1_has_chain", 0)) > 0
                or _finite_float(features.get("chaining_ops_count", 0)) > 0
            ):
                return 0.85, "heuristic_command_chain", "HeuristicCommand"
            return 0.20, "heuristic_command_base", "HeuristicCommand"

        return 0.05, "rule_r0_random", "R0_random"

    @staticmethod
    def _s3_corroboration_signals(features: dict[str, Any]) -> tuple[bool, bool]:
        """Return (has_pty, has_transfer_or_pivot) behavioral signals for Stage S3."""
        has_pty = (
            _finite_float(features.get("s3_has_pty", features.get("has_pty", 0))) > 0
            or _finite_float(features.get("cnt_client_size", 0)) > 0
        )
        has_transfer = (
            _finite_float(features.get("cnt_file_download", 0)) > 0
            or _finite_float(features.get("cnt_file_upload", 0)) > 0
            or _finite_float(features.get("cnt_direct_tcpip_request", 0)) > 0
        )
        return has_pty, has_transfer

    def decide(
        self,
        session_id: str,
        source_ip: str | None = None,
        stage: str = "S0",
        features: dict[str, Any] | None = None,
        current_tier: str = "T1",
        visitor_ip: str | None = None,
        provenance: str = "UNKNOWN",
        event_seq: int | None = None,
        boundary_event: str | None = None,
        ordering_guarantee: str | None = None,
    ) -> dict[str, Any]:
        """
        Evaluate session and return tier decision with strict fail-cheap safety.
        Accepts either source_ip or visitor_ip.
        """
        if provenance not in VALID_PROVENANCES:
            raise ValueError(f"Invalid provenance {provenance!r}; must be one of {sorted(VALID_PROVENANCES)}")

        raw_ip = source_ip if source_ip is not None else visitor_ip
        if raw_ip is None:
            ip, is_attributed_ip = "127.0.0.1", True
        else:
            ip, is_attributed_ip = resolve_visitor_identity(raw_ip, session_id)
        identity_status = "ATTRIBUTED" if is_attributed_ip else "MISSING_SOURCE_IP"
        feats = features or {}
        start_time = time.perf_counter()
        now = datetime.now(timezone.utc).isoformat()
        visitor_id = derive_visitor_id(ip, self.salt)
        masked_id = get_masked_id(ip, self.salt)

        try:
            validated_seq = _validate_event_seq(event_seq)
        except ValueError:
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            safe_tier = current_tier if current_tier in ("T1", "T2", "T3") else "T1"
            return {
                "session_id": session_id,
                "visitor_id": masked_id,
                "identity_status": identity_status,
                "stage": stage,
                "score": 0.0,
                "score_source": "fail_cheap_invalid_event_seq",
                "model_name": "None",
                "policy_profile": self.policy_profile,
                "threshold_applied": 0.50,
                "tier": safe_tier,
                "target_tier": safe_tier,
                "latency_ms": round(latency_ms, 3),
                "fail_cheap": True,
                "provenance": provenance,
                "decision_reason": "fail_cheap_invalid_event_seq",
            }

        try:
            # Canonicalize Stage S3 features once so scoring, corroboration, and
            # the persisted S3 snapshot operate on the identical pre-command vector.
            eval_feats = _freeze_s3_snapshot_features(feats) if stage == "S3" else feats

            # 1. Visitor memory lookup (skip persistent cross-session memory if source IP is missing)
            if is_attributed_ip:
                visitor = self.memory.get_visitor(ip)
            else:
                visitor = {
                    "visitor_id": visitor_id,
                    "first_seen": None,
                    "last_seen": None,
                    "n_sessions": 0,
                    "highest_tier_served": "T1",
                    "last_value_label": None,
                    "last_agent_score": None,
                }

            # 2. Score computation
            score, score_source, model_name = self.score_features(stage, eval_feats)

            # 3. Policy evaluation (monotone upward-only)
            target_tier = self.policy.decide_tier(
                current_tier=current_tier,
                model_score=score,
                visitor_profile=visitor,
                stage=stage,
            )
            memory_tier = (visitor or {}).get('highest_tier_served', 'T1')
            decision_reason = score_source

            if not self.lab_mode and stage == "S2":
                if current_tier != "T1" or memory_tier != "T1":
                    decision_reason = "s2_monotone_tier_retention"
                elif score_source == "rule_r1_login_success" and target_tier == "T1":
                    decision_reason = "s2_login_success_supporting_held_t1"
                elif score_source == "rule_r2_pty_requested":
                    decision_reason = "s2_pty_corroborated"
                elif score_source == "heuristic_file_transfer":
                    decision_reason = "s2_transfer_corroborated"

            # DEFAULT Stage S3 safety guard: the unvalidated S3 ML model must not
            # escalate fresh sessions to T2 on score alone (bot_like and empty vectors
            # exceed 0.045197). Require genuine decision-time S3 corroboration (PTY)
            # from the canonical Stage S3 feature set while strictly preserving monotone
            # upward-only current/memory tier retention.
            if not self.lab_mode and stage == "S3" and score_source == "ml_model_s3":
                if current_tier != "T1" or memory_tier != "T1":
                    decision_reason = "s3_monotone_tier_retention"
                else:
                    has_pty, _ = self._s3_corroboration_signals(eval_feats)
                    if has_pty:
                        target_tier = "T2"
                        decision_reason = "s3_ml_corroborated_by_pty"
                    else:
                        target_tier = "T1"
                        decision_reason = "s3_held_t1_uncorroborated_ml"

            # One transaction admits the session and logs its decision atomically.
            s3_snapshot_meta: dict[str, Any] | None = None
            with self._connection() as conn:
                target_tier, budget = self.budget.apply(session_id, target_tier, current_tier,
                    memory_tier,
                    self.policy.max_escalation_fraction, connection=conn)
                if budget.get("blocked") and target_tier == "T1":
                    decision_reason = f"{decision_reason}_budget_blocked"
                latency_ms = (time.perf_counter() - start_time) * 1000.0
                conn.execute(
                    """INSERT INTO decision_log (
                        session_id, visitor_id, stage, score, tier_decided, latency_ms, timestamp, provenance, policy_profile, score_source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (session_id, visitor_id, stage, score, target_tier, latency_ms, now, provenance, self.policy_profile, score_source))

                if stage == "S3":
                    session_key = derive_visitor_id(f"session:{session_id}", self.salt)
                    resolved_boundary = str(boundary_event or "UNKNOWN")
                    resolved_ordering = (
                        "INTERNAL_MONOTONIC_SEQ"
                        if (validated_seq is not None and ordering_guarantee == "INTERNAL_MONOTONIC_SEQ")
                        else "ORDERING_UNVERIFIED"
                    )
                    frozen_features = eval_feats
                    features_json = json.dumps(frozen_features, sort_keys=True, allow_nan=False)
                    thresh_val = round(self.policy.get_threshold_t2(stage), 4)
                    snap_cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO s3_decision_snapshots (
                            session_key, visitor_id, stage, snapshot_version,
                            event_seq, boundary_event, ordering_guarantee,
                            decision_timestamp, selected_tier, score, score_source,
                            threshold_applied, decision_reason, policy_profile,
                            provenance, identity_status, features_json, created_at_utc
                        ) VALUES (?, ?, 'S3', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            session_key,
                            masked_id,
                            S3_SNAPSHOT_SCHEMA_VERSION,
                            validated_seq,
                            resolved_boundary,
                            resolved_ordering,
                            now,
                            target_tier,
                            round(score, 6),
                            score_source,
                            thresh_val,
                            decision_reason,
                            self.policy_profile,
                            provenance,
                            identity_status,
                            features_json,
                            now,
                        ),
                    )
                    row = conn.execute(
                        """
                        SELECT snapshot_id, session_key, visitor_id, snapshot_version, event_seq,
                               boundary_event, ordering_guarantee, decision_timestamp,
                               selected_tier, decision_reason, identity_status, features_json
                        FROM s3_decision_snapshots
                        WHERE session_key = ?
                        """,
                        (session_key,),
                    ).fetchone()
                    if row is not None:
                        s3_snapshot_meta = {
                            "snapshot_id": row["snapshot_id"],
                            "session_key": row["session_key"],
                            "visitor_id": row["visitor_id"],
                            "snapshot_version": row["snapshot_version"],
                            "event_seq": row["event_seq"],
                            "boundary_event": row["boundary_event"],
                            "ordering_guarantee": row["ordering_guarantee"],
                            "decision_timestamp": row["decision_timestamp"],
                            "selected_tier": row["selected_tier"],
                            "decision_reason": row["decision_reason"],
                            "identity_status": row["identity_status"],
                            "features": json.loads(row["features_json"]),
                            "captured_now": snap_cur.rowcount == 1,
                            "immutable": True,
                        }

            result: dict[str, Any] = {
                "session_id": session_id,
                "visitor_id": masked_id,
                "identity_status": identity_status,
                "stage": stage,
                "score": round(score, 4),
                "score_source": score_source,
                "model_name": model_name,
                "threshold_applied": round(self.policy.get_threshold_t2(stage), 4),
                "tier": target_tier,
                "target_tier": target_tier,
                "latency_ms": round(latency_ms, 3),
                "fail_cheap": False,
                "budget": budget,
                "policy_profile": self.policy_profile,
                "provenance": provenance,
                "decision_reason": decision_reason,
            }
            if s3_snapshot_meta is not None:
                result["s3_snapshot"] = s3_snapshot_meta
            return result

        except Exception:
            # Fail-cheap rule: If any error happens, default to T1
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            return {
                "session_id": session_id,
                "visitor_id": masked_id,
                "stage": stage,
                "score": 0.0,
                "score_source": "fail_cheap_fallback",
                "model_name": "None",
                "policy_profile": self.policy_profile,
                "threshold_applied": 0.50,
                "tier": current_tier if current_tier in ("T1", "T2", "T3") else "T1",
                "target_tier": current_tier if current_tier in ("T1", "T2", "T3") else "T1",
                "latency_ms": round(latency_ms, 3),
                "fail_cheap": True,
                "provenance": provenance,
                "decision_reason": "fail_cheap_error",
            }

    def get_s3_snapshot(self, session_id: str, include_outcome: bool = True) -> dict[str, Any] | None:
        """Retrieve an immutable Stage S3 snapshot by raw session ID (hashed internally)."""
        session_key = derive_visitor_id(f"session:{session_id}", self.salt)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM s3_decision_snapshots WHERE session_key = ?",
                (session_key,),
            ).fetchone()
            if row is None:
                return None
            record = dict(row)
            record["features"] = json.loads(record.pop("features_json"))
            if include_outcome:
                out_row = conn.execute(
                    "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                    (session_key,),
                ).fetchone()
                record["outcome"] = dict(out_row) if out_row is not None else None
            return record

    def list_s3_snapshots(
        self,
        *,
        provenance: str | None = None,
        include_outcomes: bool = True,
    ) -> list[dict[str, Any]]:
        """Retrieve persisted Stage S3 decision snapshots for offline evaluation."""
        with self._connection() as conn:
            if provenance is not None:
                rows = conn.execute(
                    "SELECT * FROM s3_decision_snapshots WHERE provenance = ? ORDER BY snapshot_id ASC",
                    (provenance,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM s3_decision_snapshots ORDER BY snapshot_id ASC"
                ).fetchall()
            outcomes: dict[str, dict[str, Any]] = {}
            if include_outcomes:
                for out_row in conn.execute("SELECT * FROM s3_session_outcomes").fetchall():
                    outcomes[out_row["session_key"]] = dict(out_row)
            result: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["features"] = json.loads(item.pop("features_json"))
                if include_outcomes:
                    item["outcome"] = outcomes.get(item["session_key"])
                result.append(item)
            return result

    def record_s3_outcome(
        self,
        session_id: str,
        source_ip: str | None = None,
        value_label: int | None = None,
        tier_served: str = "T1",
        cmd_count: int | None = None,
        has_transfer: int | None = None,
        has_tcpip: int | None = None,
        outcome_source: str = "session_closed",
        timestamp: str | None = None,
        *,
        distinct_cmd_count: int | None = None,
        post_s3_event_count: int | None = None,
        observation_complete: int | None = None,
        interrupted: int | None = None,
        provenance: str = "UNKNOWN",
        outcome_event_seq: int | None = None,
        duplicate_events_ignored: int | None = None,
        closed_at_utc: str | None = None,
        outcome_status: str | None = None,
    ) -> dict[str, Any]:
        """Persist post-decision future session outcomes separately from immutable S3 snapshots."""
        if provenance not in VALID_PROVENANCES:
            raise ValueError(f"Invalid provenance {provenance!r}; must be one of {sorted(VALID_PROVENANCES)}")
        if outcome_status is not None and outcome_status not in VALID_OUTCOME_STATUSES:
            raise ValueError(f"Invalid outcome_status {outcome_status!r}")
        validated_seq = _validate_event_seq(outcome_event_seq)

        session_key = derive_visitor_id(f"session:{session_id}", self.salt)
        resolved_ip, is_attributed_ip = resolve_visitor_identity(source_ip, session_id)
        identity_status = "ATTRIBUTED" if is_attributed_ip else "MISSING_SOURCE_IP"
        masked_id = get_masked_id(resolved_ip, self.salt)
        now = timestamp or datetime.now(timezone.utc).isoformat()
        with self._connection() as conn:
            has_snap = conn.execute(
                "SELECT 1 FROM s3_decision_snapshots WHERE session_key = ?",
                (session_key,),
            ).fetchone() is not None
            initial_status = "CAPTURED" if has_snap else "UNSET"
            existing = conn.execute(
                "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                (session_key,),
            ).fetchone()

            if existing is not None:
                prev_seq = existing["outcome_event_seq"]
                prev_complete = int(existing["observation_complete"] or 0)
                prev_interrupted = int(existing["interrupted"] or 0)
                same_seq_transition = (
                    validated_seq == prev_seq
                    and (
                        (bool(interrupted) and prev_interrupted == 0)
                        or (outcome_source == "session_closed" and prev_complete == 0)
                    )
                )
                stale_seq = (
                    validated_seq is not None
                    and prev_seq is not None
                    and (validated_seq < prev_seq or (validated_seq == prev_seq and not same_seq_transition))
                )
                dup_close = prev_complete == 1 and outcome_source == "session_closed" and existing["outcome_source"] == "session_closed"
                delayed_post_close = prev_complete == 1 and outcome_source != "session_closed" and (validated_seq is None or prev_seq is None or validated_seq <= prev_seq)
                if stale_seq or dup_close or delayed_post_close:
                    new_dups = max(
                        int(existing["duplicate_events_ignored"] or 0) + 1,
                        int(duplicate_events_ignored or 0),
                    )
                    conn.execute(
                        """
                        UPDATE s3_session_outcomes
                        SET duplicate_events_ignored = ?, recorded_at_utc = ?
                        WHERE session_key = ?
                        """,
                        (new_dups, now, session_key),
                    )
                    row = conn.execute(
                        "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                        (session_key,),
                    ).fetchone()
                    return dict(row) if row is not None else {}

            prev_interrupted = int(existing["interrupted"] or 0) if existing is not None else 0
            is_interrupted = 1 if (bool(interrupted) or prev_interrupted == 1) else 0
            if observation_complete is None:
                obs_complete = 1 if (outcome_source == "session_closed" and not is_interrupted) else 0
            else:
                obs_complete = 1 if (int(observation_complete) == 1 and not is_interrupted) else 0
            if existing is not None and int(existing["observation_complete"] or 0) == 1 and not is_interrupted:
                obs_complete = 1

            prev_tier = str(existing["tier_served"]) if existing is not None else "T1"
            resolved_tier = tier_served if TIER_RANK.get(tier_served, 0) >= TIER_RANK.get(prev_tier, 0) else prev_tier
            resolved_source = "session_closed" if (existing is not None and existing["outcome_source"] == "session_closed" and obs_complete == 1) else outcome_source

            prev_label = existing["value_label"] if existing is not None else None
            eff_transfer = int(bool(has_transfer) or bool(existing["has_transfer"] if existing is not None else 0)) if (has_transfer is not None or (existing is not None and existing["has_transfer"] is not None)) else None
            eff_tcpip = int(bool(has_tcpip) or bool(existing["has_tcpip"] if existing is not None else 0)) if (has_tcpip is not None or (existing is not None and existing["has_tcpip"] is not None)) else None
            eff_distinct = max(
                int(distinct_cmd_count) if distinct_cmd_count is not None else -1,
                int(existing["distinct_cmd_count"]) if (existing is not None and existing["distinct_cmd_count"] is not None) else -1,
            )
            resolved_distinct = eff_distinct if eff_distinct >= 0 else None

            eff_cmd = max(
                int(cmd_count) if cmd_count is not None else -1,
                int(existing["cmd_count"]) if (existing is not None and existing["cmd_count"] is not None) else -1,
            )
            resolved_cmd = eff_cmd if eff_cmd >= 0 else None

            eff_events = max(
                int(post_s3_event_count) if post_s3_event_count is not None else -1,
                int(existing["post_s3_event_count"]) if (existing is not None and existing["post_s3_event_count"] is not None) else -1,
            )
            resolved_events = eff_events if eff_events >= 0 else None

            positive_evidence = (
                value_label == 1
                or prev_label == 1
                or bool(eff_transfer)
                or bool(eff_tcpip)
                or (resolved_distinct is not None and resolved_distinct >= 5)
            )
            if positive_evidence:
                resolved_label: int | None = 1
                resolved_status = "POSITIVE"
            elif is_interrupted:
                resolved_label = None
                resolved_status = "INCOMPLETE"
                obs_complete = 0
            elif outcome_status is not None:
                resolved_status = outcome_status
                if resolved_status == "NEGATIVE" and obs_complete == 1:
                    resolved_label = 0
                elif resolved_status == "POSITIVE":
                    resolved_label = 1
                else:
                    resolved_label = None
            elif obs_complete == 1:
                resolved_label = 0 if value_label is None else int(value_label)
                resolved_status = "POSITIVE" if resolved_label == 1 else "NEGATIVE"
            else:
                resolved_label = None
                resolved_status = "INCOMPLETE"

            resolved_closed_ts = closed_at_utc or (now if (outcome_source == "session_closed" or obs_complete == 1 or is_interrupted == 1) else None)
            if existing is not None and existing["closed_at_utc"] and resolved_closed_ts is None:
                resolved_closed_ts = existing["closed_at_utc"]

            resolved_dups = max(
                int(duplicate_events_ignored or 0),
                int(existing["duplicate_events_ignored"] or 0) if existing is not None else 0,
            )

            conn.execute(
                """
                INSERT INTO s3_session_outcomes (
                    session_key, visitor_id, value_label, tier_served,
                    cmd_count, has_transfer, has_tcpip, outcome_source,
                    s3_snapshot_status, missing_reason, outcome_status,
                    distinct_cmd_count, post_s3_event_count,
                    observation_complete, interrupted, outcome_provenance,
                    outcome_event_seq, duplicate_events_ignored, identity_status,
                    closed_at_utc, recorded_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_key) DO UPDATE SET
                    value_label = excluded.value_label,
                    tier_served = excluded.tier_served,
                    cmd_count = excluded.cmd_count,
                    has_transfer = excluded.has_transfer,
                    has_tcpip = excluded.has_tcpip,
                    outcome_source = excluded.outcome_source,
                    s3_snapshot_status = CASE
                        WHEN excluded.s3_snapshot_status = 'CAPTURED' THEN 'CAPTURED'
                        ELSE s3_session_outcomes.s3_snapshot_status
                    END,
                    missing_reason = CASE
                        WHEN excluded.s3_snapshot_status = 'CAPTURED' THEN NULL
                        ELSE s3_session_outcomes.missing_reason
                    END,
                    outcome_status = excluded.outcome_status,
                    distinct_cmd_count = excluded.distinct_cmd_count,
                    post_s3_event_count = excluded.post_s3_event_count,
                    observation_complete = excluded.observation_complete,
                    interrupted = MAX(s3_session_outcomes.interrupted, excluded.interrupted),
                    outcome_provenance = CASE
                        WHEN excluded.outcome_provenance != 'UNKNOWN' THEN excluded.outcome_provenance
                        ELSE s3_session_outcomes.outcome_provenance
                    END,
                    outcome_event_seq = COALESCE(excluded.outcome_event_seq, s3_session_outcomes.outcome_event_seq),
                    duplicate_events_ignored = MAX(s3_session_outcomes.duplicate_events_ignored, excluded.duplicate_events_ignored),
                    identity_status = CASE
                        WHEN s3_session_outcomes.identity_status = 'ATTRIBUTED' THEN 'ATTRIBUTED'
                        ELSE excluded.identity_status
                    END,
                    closed_at_utc = COALESCE(excluded.closed_at_utc, s3_session_outcomes.closed_at_utc),
                    recorded_at_utc = excluded.recorded_at_utc
                """,
                (
                    session_key,
                    masked_id,
                    resolved_label,
                    resolved_tier,
                    resolved_cmd,
                    eff_transfer,
                    eff_tcpip,
                    resolved_source,
                    initial_status,
                    None,
                    resolved_status,
                    resolved_distinct,
                    resolved_events,
                    obs_complete,
                    is_interrupted,
                    provenance,
                    validated_seq,
                    resolved_dups,
                    identity_status,
                    resolved_closed_ts,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                (session_key,),
            ).fetchone()
            return dict(row) if row is not None else {}

    def record_s3_missing_snapshot(
        self,
        session_id: str,
        source_ip: str | None = None,
        reason: str = "missing_s3_boundary",
        tier_served: str = "T1",
        timestamp: str | None = None,
        provenance: str = "UNKNOWN",
    ) -> dict[str, Any]:
        """Explicitly record that a session lacked a valid pre-command Stage S3 boundary."""
        prov = str(provenance or "UNKNOWN").upper()
        if prov not in VALID_PROVENANCES:
            prov = "UNKNOWN"
        session_key = derive_visitor_id(f"session:{session_id}", self.salt)
        resolved_ip, is_attributed_ip = resolve_visitor_identity(source_ip, session_id)
        identity_status = "ATTRIBUTED" if is_attributed_ip else "MISSING_SOURCE_IP"
        masked_id = get_masked_id(resolved_ip, self.salt)
        now = timestamp or datetime.now(timezone.utc).isoformat()
        with self._connection() as conn:
            has_snap = conn.execute(
                "SELECT 1 FROM s3_decision_snapshots WHERE session_key = ?",
                (session_key,),
            ).fetchone() is not None
            if has_snap:
                return {"session_key": session_key, "s3_snapshot_status": "CAPTURED", "already_captured": True}
            conn.execute(
                """
                INSERT INTO s3_session_outcomes (
                    session_key, visitor_id, value_label, tier_served,
                    cmd_count, has_transfer, has_tcpip, outcome_source,
                    s3_snapshot_status, missing_reason, outcome_provenance, identity_status, recorded_at_utc
                ) VALUES (?, ?, NULL, ?, NULL, NULL, NULL, 'missing_s3_boundary', 'MISSING_S3_BOUNDARY', ?, ?, ?, ?)
                ON CONFLICT(session_key) DO UPDATE SET
                    s3_snapshot_status = CASE
                        WHEN s3_session_outcomes.s3_snapshot_status = 'CAPTURED' THEN 'CAPTURED'
                        ELSE 'MISSING_S3_BOUNDARY'
                    END,
                    missing_reason = COALESCE(s3_session_outcomes.missing_reason, excluded.missing_reason),
                    outcome_provenance = CASE
                        WHEN s3_session_outcomes.outcome_provenance = 'UNKNOWN' THEN excluded.outcome_provenance
                        ELSE s3_session_outcomes.outcome_provenance
                    END,
                    recorded_at_utc = excluded.recorded_at_utc
                """,
                (session_key, masked_id, tier_served, reason, prov, identity_status, now),
            )
            row = conn.execute(
                "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                (session_key,),
            ).fetchone()
            res = dict(row) if row is not None else {}
            res["already_captured"] = False
            return res

    def get_s3_outcome(self, session_id: str) -> dict[str, Any] | None:
        """Retrieve a session outcome record by raw session ID (hashed internally)."""
        session_key = derive_visitor_id(f"session:{session_id}", self.salt)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM s3_session_outcomes WHERE session_key = ?",
                (session_key,),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_missing_s3_snapshots(self) -> list[dict[str, Any]]:
        """List session outcomes recorded as MISSING_S3_BOUNDARY."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM s3_session_outcomes
                WHERE s3_snapshot_status = 'MISSING_S3_BOUNDARY'
                ORDER BY recorded_at_utc ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def record_session(
        self,
        source_ip: str | None = None,
        tier_served: str = "T1",
        value_label: int | None = None,
        agent_score: float | None = None,
        session_id: str | None = None,
        cmd_count: int | None = None,
        has_transfer: int | None = None,
        has_tcpip: int | None = None,
        *,
        distinct_cmd_count: int | None = None,
        post_s3_event_count: int | None = None,
        observation_complete: int | None = None,
        interrupted: int | None = None,
        provenance: str = "UNKNOWN",
        outcome_event_seq: int | None = None,
        duplicate_events_ignored: int | None = None,
        closed_at_utc: str | None = None,
        outcome_status: str | None = None,
        outcome_source: str = "session_closed",
    ) -> dict[str, Any]:
        """
        Records completed session in visitor memory to persist tier history.
        Missing source IPs are never written into cross-session visitor memory.
        """
        try:
            resolved_ip, is_attributed_ip = resolve_visitor_identity(source_ip, session_id or "unattributed")
            if is_attributed_ip:
                mem_res = self.memory.record_session(
                    source_ip=resolved_ip,
                    tier_served=tier_served,
                    value_label=value_label,
                    agent_score=agent_score,
                )
            else:
                mem_res = {
                    "visitor_id": derive_visitor_id(resolved_ip, self.salt),
                    "highest_tier_served": "T1",
                    "identity_status": "MISSING_SOURCE_IP",
                    "memory_recorded": False,
                }
            if session_id:
                self.record_s3_outcome(
                    session_id=session_id,
                    source_ip=resolved_ip,
                    value_label=value_label,
                    tier_served=tier_served,
                    cmd_count=cmd_count,
                    has_transfer=has_transfer,
                    has_tcpip=has_tcpip,
                    outcome_source=outcome_source,
                    distinct_cmd_count=distinct_cmd_count,
                    post_s3_event_count=post_s3_event_count,
                    observation_complete=observation_complete,
                    interrupted=interrupted,
                    provenance=provenance,
                    outcome_event_seq=outcome_event_seq,
                    duplicate_events_ignored=duplicate_events_ignored,
                    closed_at_utc=closed_at_utc,
                    outcome_status=outcome_status,
                )
            return mem_res
        except Exception:
            return {}


class GatekeeperClient:
    """HTTP client communicating with remote Gatekeeper REST service (e.g. from Cowrie)."""

    def __init__(self, base_url: str = "http://gatekeeper:5000", timeout: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def decide(
        self,
        session_id: str,
        source_ip: str | None = None,
        stage: str = "S0",
        features: dict[str, Any] | None = None,
        current_tier: str = "T1",
        visitor_ip: str | None = None,
        provenance: str = "UNKNOWN",
        event_seq: int | None = None,
        boundary_event: str | None = None,
        ordering_guarantee: str | None = None,
    ) -> dict[str, Any]:
        if provenance not in VALID_PROVENANCES:
            raise ValueError(f"Invalid provenance {provenance!r}; must be one of {sorted(VALID_PROVENANCES)}")
        url = f"{self.base_url}/decide"
        raw_ip = source_ip if source_ip is not None else visitor_ip
        payload: dict[str, Any] = {
            "session_id": session_id,
            "source_ip": raw_ip if raw_ip is not None else f"missing_src_ip:{session_id}",
            "stage": stage,
            "features": features or {},
            "current_tier": current_tier,
            "provenance": provenance,
        }
        if event_seq is not None:
            payload["event_seq"] = event_seq
        if boundary_event is not None:
            payload["boundary_event"] = boundary_event
        if ordering_guarantee is not None:
            payload["ordering_guarantee"] = ordering_guarantee
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            pass

        # Fail-cheap default if service unreachable
        return {
            "session_id": session_id,
            "visitor_id": "vis_network_fallback",
            "stage": stage,
            "score": 0.0,
            "tier": current_tier if current_tier in ("T1", "T2", "T3") else "T1",
            "target_tier": current_tier if current_tier in ("T1", "T2", "T3") else "T1",
            "latency_ms": 0.0,
            "fail_cheap": True,
            "provenance": provenance,
        }

    def _post_outcome_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Post non-critical lifecycle/outcome payloads with larger timeout and one retry."""
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8")
        req_timeout = max(self.timeout, 1.0)
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    if resp.status == 200:
                        return json.loads(resp.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == 0:
                    continue
            except Exception:
                break
        return {}

    def record_session(
        self,
        source_ip: str | None = None,
        tier_served: str = "T1",
        value_label: int | None = None,
        agent_score: float | None = None,
        session_id: str | None = None,
        cmd_count: int | None = None,
        has_transfer: int | None = None,
        has_tcpip: int | None = None,
        *,
        distinct_cmd_count: int | None = None,
        post_s3_event_count: int | None = None,
        observation_complete: int | None = None,
        interrupted: int | None = None,
        provenance: str = "UNKNOWN",
        outcome_event_seq: int | None = None,
        duplicate_events_ignored: int | None = None,
        closed_at_utc: str | None = None,
        outcome_status: str | None = None,
        outcome_source: str = "session_closed",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source_ip": source_ip,
            "tier_served": tier_served,
            "value_label": value_label,
            "agent_score": agent_score,
        }
        optional_fields = {
            "session_id": session_id,
            "cmd_count": cmd_count,
            "has_transfer": has_transfer,
            "has_tcpip": has_tcpip,
            "distinct_cmd_count": distinct_cmd_count,
            "post_s3_event_count": post_s3_event_count,
            "observation_complete": observation_complete,
            "interrupted": interrupted,
            "outcome_event_seq": outcome_event_seq,
            "duplicate_events_ignored": duplicate_events_ignored,
            "closed_at_utc": closed_at_utc,
            "outcome_status": outcome_status,
        }
        for key, val in optional_fields.items():
            if val is not None:
                payload[key] = val
        if provenance != "UNKNOWN":
            payload["provenance"] = provenance
        if outcome_source != "session_closed":
            payload["outcome_source"] = outcome_source
        return self._post_outcome_json("/record_session", payload)

    def record_s3_outcome(
        self,
        session_id: str,
        source_ip: str | None = None,
        value_label: int | None = None,
        tier_served: str = "T1",
        cmd_count: int | None = None,
        has_transfer: int | None = None,
        has_tcpip: int | None = None,
        outcome_source: str = "post_s3_event",
        *,
        distinct_cmd_count: int | None = None,
        post_s3_event_count: int | None = None,
        observation_complete: int | None = None,
        interrupted: int | None = None,
        provenance: str = "UNKNOWN",
        outcome_event_seq: int | None = None,
        duplicate_events_ignored: int | None = None,
        closed_at_utc: str | None = None,
        outcome_status: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "session_id": session_id,
            "source_ip": source_ip,
            "value_label": value_label,
            "tier_served": tier_served,
            "outcome_source": outcome_source,
            "provenance": provenance,
        }
        optional_fields = {
            "cmd_count": cmd_count,
            "has_transfer": has_transfer,
            "has_tcpip": has_tcpip,
            "distinct_cmd_count": distinct_cmd_count,
            "post_s3_event_count": post_s3_event_count,
            "observation_complete": observation_complete,
            "interrupted": interrupted,
            "outcome_event_seq": outcome_event_seq,
            "duplicate_events_ignored": duplicate_events_ignored,
            "closed_at_utc": closed_at_utc,
            "outcome_status": outcome_status,
        }
        for key, val in optional_fields.items():
            if val is not None:
                payload[key] = val
        return self._post_outcome_json("/record_s3_outcome", payload)

    def record_s3_missing_snapshot(
        self,
        session_id: str,
        source_ip: str | None = None,
        reason: str = "missing_s3_boundary",
        tier_served: str = "T1",
        provenance: str = "UNKNOWN",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "session_id": session_id,
            "source_ip": source_ip,
            "reason": reason,
            "tier_served": tier_served,
            "provenance": provenance,
        }
        return self._post_outcome_json("/record_s3_missing", payload)


class GatekeeperHTTPHandler(http.server.BaseHTTPRequestHandler):
    """Minimal HTTP request handler for Gatekeeper REST service."""

    def do_GET(self) -> None:
        if self.path in ("/health", "/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "service": "gatekeeper", "version": "1.0.0"}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "JSON object body required"}).encode("utf-8"))
            return

        engine: DecisionEngine = getattr(self.server, "decision_engine", None)
        if not engine:
            self.send_response(500)
            self.end_headers()
            return

        if self.path == "/decide":
            prov = payload.get("provenance", "UNKNOWN")
            if prov not in VALID_PROVENANCES:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"Invalid provenance: {prov}"}).encode("utf-8"))
                return

            sid = payload.get("session_id", "sess_unknown")
            req_ip = payload.get("source_ip") if "source_ip" in payload else payload.get("visitor_ip")
            if req_ip is None:
                req_ip = f"missing_src_ip:{sid}"
            resp = engine.decide(
                session_id=sid,
                source_ip=req_ip,
                stage=payload.get("stage", "S0"),
                features=payload.get("features", {}),
                current_tier=payload.get("current_tier", "T1"),
                provenance=prov,
                event_seq=payload.get("event_seq"),
                boundary_event=payload.get("boundary_event"),
                ordering_guarantee=payload.get("ordering_guarantee"),
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        elif self.path == "/record_session":
            resp = engine.record_session(
                source_ip=payload.get("source_ip"),
                tier_served=payload.get("tier_served", "T1"),
                value_label=payload.get("value_label"),
                agent_score=payload.get("agent_score"),
                session_id=payload.get("session_id"),
                cmd_count=payload.get("cmd_count"),
                has_transfer=payload.get("has_transfer"),
                has_tcpip=payload.get("has_tcpip"),
                distinct_cmd_count=payload.get("distinct_cmd_count"),
                post_s3_event_count=payload.get("post_s3_event_count"),
                observation_complete=payload.get("observation_complete"),
                interrupted=payload.get("interrupted"),
                provenance=payload.get("provenance", "UNKNOWN"),
                outcome_event_seq=payload.get("outcome_event_seq"),
                duplicate_events_ignored=payload.get("duplicate_events_ignored"),
                closed_at_utc=payload.get("closed_at_utc"),
                outcome_status=payload.get("outcome_status"),
                outcome_source=payload.get("outcome_source", "session_closed"),
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        elif self.path == "/record_s3_outcome":
            prov = payload.get("provenance", "UNKNOWN")
            if prov not in VALID_PROVENANCES:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"Invalid provenance: {prov}"}).encode("utf-8"))
                return
            resp = engine.record_s3_outcome(
                session_id=payload.get("session_id", "sess_unknown"),
                source_ip=payload.get("source_ip"),
                value_label=payload.get("value_label"),
                tier_served=payload.get("tier_served", "T1"),
                cmd_count=payload.get("cmd_count"),
                has_transfer=payload.get("has_transfer"),
                has_tcpip=payload.get("has_tcpip"),
                outcome_source=payload.get("outcome_source", "post_s3_event"),
                distinct_cmd_count=payload.get("distinct_cmd_count"),
                post_s3_event_count=payload.get("post_s3_event_count"),
                observation_complete=payload.get("observation_complete"),
                interrupted=payload.get("interrupted"),
                provenance=prov,
                outcome_event_seq=payload.get("outcome_event_seq"),
                duplicate_events_ignored=payload.get("duplicate_events_ignored"),
                closed_at_utc=payload.get("closed_at_utc"),
                outcome_status=payload.get("outcome_status"),
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        elif self.path == "/record_s3_missing":
            prov = payload.get("provenance", "UNKNOWN")
            if prov not in VALID_PROVENANCES:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"Invalid provenance: {prov}"}).encode("utf-8"))
                return
            resp = engine.record_s3_missing_snapshot(
                session_id=payload.get("session_id", "sess_unknown"),
                source_ip=payload.get("source_ip"),
                reason=payload.get("reason", "missing_s3_boundary"),
                tier_served=payload.get("tier_served", "T1"),
                provenance=prov,
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy standard HTTP access logs
        pass


def run_server(
    host: str = "0.0.0.0",
    port: int = 5000,
    db_path: str | Path = "gatekeeper/gatekeeper.db",
    lab_mode: bool = False,
) -> None:
    """Starts the Gatekeeper HTTP service.

    When lab_mode is True, loads config/policy_lab.yaml with lower escalation
    thresholds so interactive attackers visibly trigger T2 in live demos.
    Production thresholds in config/policy.yaml are never modified.
    """
    if lab_mode:
        lab_config = Path(__file__).resolve().parent.parent / "config" / "policy_lab.yaml"
        policy = EscalationPolicy(config_path=lab_config)
        print(f"[LAB MODE] Loaded demo thresholds from {lab_config}")
        print(f"[LAB MODE] S2 threshold: {policy.get_threshold_t2('S2')}, "
              f"S3 threshold: {policy.get_threshold_t2('S3')}, "
              f"budget: {policy.max_escalation_fraction:.0%}")
        engine = DecisionEngine(db_path=db_path, policy=policy, lab_mode=True)
    else:
        engine = DecisionEngine(db_path=db_path)
    server = http.server.ThreadingHTTPServer((host, port), GatekeeperHTTPHandler)
    server.decision_engine = engine  # type: ignore[attr-defined]
    mode_label = "LAB" if lab_mode else "PRODUCTION"
    print(f"Gatekeeper Decision Service [{mode_label}] listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Gatekeeper Decision Service")
    parser.add_argument("--host", default="0.0.0.0", help="HTTP host to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=5000, help="HTTP port to bind (default: 5000)")
    parser.add_argument("--db", default="gatekeeper/gatekeeper.db", help="Path to SQLite DB")
    parser.add_argument("--lab-mode", action="store_true",
                        help="Use lower demo thresholds (config/policy_lab.yaml) so interactive "
                             "attackers visibly trigger T2 escalation in live demonstrations")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, db_path=args.db, lab_mode=args.lab_mode)
