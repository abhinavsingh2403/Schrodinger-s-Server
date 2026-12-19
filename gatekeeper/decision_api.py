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
import os
from pathlib import Path
import socket
import sqlite3
import sys
import time
from threading import Lock
import urllib.error
import urllib.request
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Any

from gatekeeper.decision_explainer import build_decision_explanation
from gatekeeper.decision_modes import DECISION_MODE_DEFAULT, resolve_decision_mode
from gatekeeper.feature_extractor import SessionFeatureExtractor
from gatekeeper.features import stage_vector, STAGE_ALLOWED_FEATURES
from gatekeeper.hybrid_engine import (
    HybridDecisionEngine,
    extract_canonical_s3_vector,
    validate_s3_model_artifact,
)
from gatekeeper.policy import EscalationPolicy, SessionBudget, RANK_TO_TIER, TIER_RANK
from gatekeeper.visitor_memory import VisitorMemory, derive_visitor_id, get_masked_id

LISTEN_BACKLOG = 256  # Allow simultaneous sensor connections to queue while the server accepts them.
MAX_REQUEST_BYTES = 64 * 1024
VALID_PROVENANCES = frozenset({"SYNTHETIC", "LAB", "LIVE", "UNKNOWN"})
CANONICAL_SCORE_SOURCES = frozenset({
    "ml_model_s3",
    "rule_r7_decision_tree",
    "rule_r1_login_success",
    "rule_r2_pty_requested",
    "rule_r6_failed_logins",
    "rule_r0_random",
})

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
        decision_mode: str | None = None,
        hybrid_config_path: str | Path | None = None,
    ) -> None:
        self.db_path = str(db_path or getattr(memory, 'db_path', 'gatekeeper/gatekeeper.db'))
        if isinstance(salt, str):
            self.salt = salt.encode("utf-8")
        else:
            self.salt = salt or os.environ.get("VISITOR_SALT", "schrodinger-dev-salt-2026").encode("utf-8")
        self.memory = memory or VisitorMemory(self.db_path, salt=self.salt)
        self.lab_mode = lab_mode
        if lab_mode:
            if decision_mode is not None and decision_mode.strip().upper() != DECISION_MODE_DEFAULT:
                raise ValueError("Cannot combine lab_mode=True with experimental decision_mode; LAB_DEMO uses dedicated mechanism profile")
            self.decision_mode = DECISION_MODE_DEFAULT
        else:
            self.decision_mode = resolve_decision_mode(decision_mode, config_path=hybrid_config_path)
        self.policy_profile = 'LAB_DEMO' if lab_mode else 'DEFAULT'
        self.policy = policy or (EscalationPolicy(config_path=Path(__file__).resolve().parent.parent / 'config/policy_lab.yaml')
                                 if lab_mode else EscalationPolicy(threshold_t2=0.50, threshold_t3=0.85))
        # Preserve the original rule S3 threshold (0.65 in policy.yaml) before _load_model
        # overwrites thresholds_v2["S3"] with the calibrated ML threshold (~0.045197).
        base_rule_s3_th = float(self.policy.get_threshold_t2("S3"))
        from gatekeeper.decision_modes import parse_hybrid_policy_yaml
        self.hybrid_cfg = parse_hybrid_policy_yaml(hybrid_config_path)
        self.hybrid_engine = HybridDecisionEngine(
            {**self.hybrid_cfg.get("hybrid", {}), "rule_threshold_s3": base_rule_s3_th}
        )
        self.model = model
        self.model_metadata: dict[str, Any] = {}
        if self.model is None:
            self._load_model(model_path)
        self.model_validation = validate_s3_model_artifact(self.model, self.model_metadata)
        self.model_valid = self.model_validation.valid
        if not self.model_valid:
            self.model = None
        # Windows busy retries exhausted the write deadline under bursts. On Linux
        # a separate queue increased the number of sensor deadline misses.
        self._writer = Lock() if os.name == "nt" else nullcontext()
        self._init_decision_log()
        self.budget = SessionBudget(self.db_path)

    def _load_model(self, model_path: str | Path | None = None) -> None:
        """Safely load trained model artifact with fail-cheap fallback."""
        if model_path is not None:
            cand = Path(model_path)
            if cand.is_file():
                try:
                    loaded_model, metadata = PurePythonLogisticRegression.load_json(cand)
                    validation = validate_s3_model_artifact(loaded_model, metadata)
                    if not validation.valid:
                        self.model = None
                        self.model_metadata = dict(metadata) if isinstance(metadata, dict) else {}
                        return
                    self.model = loaded_model
                    self.model_metadata = metadata
                    calibrated_th = float(validation.threshold_t2)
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
                    validation = validate_s3_model_artifact(loaded_model, metadata)
                    if not validation.valid:
                        continue
                    self.model = loaded_model
                    self.model_metadata = metadata
                    # Calibrated 10% escalation budget threshold from validation set
                    calibrated_th = float(validation.threshold_t2)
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
            # Queue local writers before BEGIN IMMEDIATE instead of racing SQLite busy retries.
            with self._writer:
                yield conn
                conn.commit()
        finally:
            conn.close()

    def _init_decision_log(self) -> None:
        try:
            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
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
                conn.execute("CREATE INDEX IF NOT EXISTS idx_decision_latency ON decision_log(latency_ms)")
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
                if 'decision_mode' not in cols:
                    conn.execute("ALTER TABLE decision_log ADD COLUMN decision_mode TEXT NOT NULL DEFAULT 'DEFAULT'")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS decision_explanations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        decision_id INTEGER NOT NULL UNIQUE,
                        decision_mode TEXT NOT NULL DEFAULT 'DEFAULT',
                        model_id TEXT NOT NULL DEFAULT 'None',
                        model_version TEXT NOT NULL DEFAULT 'unknown',
                        ml_score REAL,
                        ml_threshold REAL,
                        rule_recommendation TEXT NOT NULL DEFAULT 'T1',
                        ml_recommendation TEXT,
                        previous_tier TEXT NOT NULL DEFAULT 'T1',
                        mandatory_tier_floor TEXT NOT NULL DEFAULT 'T1',
                        proposed_tier TEXT NOT NULL DEFAULT 'T1',
                        final_tier TEXT NOT NULL DEFAULT 'T1',
                        budget_blocked INTEGER NOT NULL DEFAULT 0,
                        reason_codes_json TEXT NOT NULL DEFAULT '[]',
                        decision_reason TEXT NOT NULL DEFAULT '',
                        ml_influence_status TEXT NOT NULL DEFAULT 'NOT_ELIGIBLE',
                        fallback_used INTEGER NOT NULL DEFAULT 0,
                        fallback_reason TEXT,
                        feature_contributions_json TEXT
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expl_decision_id ON decision_explanations(decision_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expl_mode ON decision_explanations(decision_mode)")
                if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                    conn.execute("PRAGMA user_version = 1")
        except Exception:
            pass

    def score_features(self, stage: str, features: dict[str, Any]) -> tuple[float, str, str]:
        """Score stage features using loaded model or pre-declared heuristic fallback.

        Returns (score, score_source, model_name).
        """
        if self.lab_mode:
            minimum = self.policy.cfg.get('lab_demo', {}).get('s5_min_commands')
            if stage == 'S5' and minimum is not None and features.get('session_command_count', 0) >= minimum:
                return 1.0, 'LAB_DEMO_NOT_ML_s5_command_count', 'LAB_DEMO_NOT_ML'
            requested = stage == 'S3' and features.get('s3_has_pty', features.get('has_pty', 0)) > 0
            return float(requested), 'lab_pty_mechanism', 'LAB_DEMO_NOT_ML'
        rec = self.hybrid_engine.recommend(
            session_id="",
            stage=stage,
            features=features,
            current_tier="T1",
            visitor_profile=None,
            model=self.model,
            model_metadata=self.model_metadata,
            model_validation=self.model_validation,
            policy=self.policy,
            decision_mode=self.decision_mode,
            t3_enabled=bool(self.policy.t3_enabled),
        )
        return float(rec.score), rec.score_source, rec.model_name

    def decide(
        self,
        session_id: str,
        source_ip: str | None = None,
        stage: str = "S0",
        features: dict[str, Any] | None = None,
        current_tier: str = "T1",
        visitor_ip: str | None = None,
        provenance: str = "UNKNOWN",
    ) -> dict[str, Any]:
        """
        Evaluate session and return tier decision with strict fail-cheap safety.
        Accepts either source_ip or visitor_ip.
        """
        if provenance not in VALID_PROVENANCES:
            raise ValueError(f"Invalid provenance {provenance!r}; must be one of {sorted(VALID_PROVENANCES)}")

        ip = source_ip or visitor_ip or "127.0.0.1"
        feats = features or {}
        start_time = time.perf_counter()
        now = datetime.now(timezone.utc).isoformat()
        visitor_id = derive_visitor_id(ip, self.salt)
        masked_id = get_masked_id(ip, self.salt)

        try:
            # 1. Visitor memory lookup
            visitor = self.memory.get_visitor(ip)

            # 2 & 3. Stage-aware score computation & recommendation
            if self.lab_mode:
                score, score_source, model_name = self.score_features(stage, feats)
                target_tier = self.policy.decide_tier(
                    current_tier=current_tier,
                    model_score=score,
                    visitor_profile=visitor,
                    stage=stage,
                )
                prev_tier = current_tier if current_tier in TIER_RANK else "T1"
                mem_tier = (visitor or {}).get("highest_tier_served", "T1")
                floor_rank = max(TIER_RANK[prev_tier], TIER_RANK.get(mem_tier, 1))
                mandatory_floor = RANK_TO_TIER[min(2, floor_rank) if not self.policy.t3_enabled else floor_rank]
                proposed_tier = target_tier
                threshold_applied = float(self.policy.get_threshold_t2(stage))
                model_id = model_name
                model_version = "lab_demo_not_ml"
                ml_score = None
                ml_threshold = None
                ml_rec = None
                rule_rec = target_tier
                rule_source = score_source
                model_available = False
                fallback_used = False
                fallback_reason = None
                reason_codes = ["VISITOR_MEMORY_RETAINED"] if TIER_RANK.get(mem_tier, 1) > 1 else ["RULE_RECOMMENDATION"]
                lr_contributions = None
            else:
                rec = self.hybrid_engine.recommend(
                    session_id=session_id,
                    stage=stage,
                    features=feats,
                    current_tier=current_tier,
                    visitor_profile=visitor,
                    model=self.model,
                    model_metadata=self.model_metadata,
                    model_validation=self.model_validation,
                    policy=self.policy,
                    decision_mode=self.decision_mode,
                    t3_enabled=bool(self.policy.t3_enabled),
                )
                score = rec.score
                score_source = rec.score_source
                model_name = rec.model_name
                # Respect custom EscalationPolicy threshold_t2 overrides while preserving upward-only semantics.
                if (
                    self.decision_mode == DECISION_MODE_DEFAULT
                    and not (stage == "S3" and self.model is not None)
                ):
                    target_tier = self.policy.decide_tier(
                        current_tier=current_tier,
                        model_score=score,
                        visitor_profile=visitor,
                        stage=stage,
                    )
                else:
                    target_tier = rec.proposed_tier
                prev_tier = rec.previous_tier
                mandatory_floor = rec.mandatory_floor
                proposed_tier = target_tier
                threshold_applied = rec.threshold_applied
                model_id = rec.model_id
                model_version = rec.model_version
                ml_score = rec.ml_score
                ml_threshold = rec.ml_threshold
                ml_rec = rec.ml_recommendation
                rule_rec = rec.rule_recommendation
                rule_source = rec.rule_source
                model_available = rec.model_available
                fallback_used = rec.fallback_used
                fallback_reason = rec.fallback_reason
                reason_codes = list(rec.reason_codes)
                lr_contributions = rec.lr_contributions

            # One transaction admits the session, logs decision, and persists explanation atomically.
            with self._connection() as conn:
                target_tier, budget = self.budget.apply(
                    session_id,
                    target_tier,
                    current_tier,
                    (visitor or {}).get('highest_tier_served', 'T1'),
                    self.policy.max_escalation_fraction,
                    connection=conn,
                )
                if budget.get("blocked") and "BUDGET_BLOCKED" not in reason_codes:
                    reason_codes.append("BUDGET_BLOCKED")
                latency_ms = (time.perf_counter() - start_time) * 1000.0
                cur = conn.execute(
                    """INSERT INTO decision_log (
                        session_id, visitor_id, stage, score, tier_decided, latency_ms, timestamp,
                        provenance, policy_profile, score_source, decision_mode
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        session_id, visitor_id, stage, score, target_tier, latency_ms, now,
                        provenance, self.policy_profile, score_source, self.decision_mode,
                    ),
                )
                explanation = build_decision_explanation(
                    session_id=session_id,
                    visitor_id=masked_id,
                    timestamp=now,
                    stage=stage,
                    decision_mode=self.decision_mode,
                    model_id=model_id,
                    model_version=model_version,
                    ml_score=ml_score,
                    ml_threshold=ml_threshold,
                    rule_recommendation=rule_rec,
                    ml_recommendation=ml_rec,
                    previous_tier=prev_tier,
                    mandatory_tier_floor=mandatory_floor,
                    proposed_tier=proposed_tier,
                    final_tier=target_tier,
                    budget_status=budget,
                    reason_codes=reason_codes,
                    rule_source=rule_source,
                    model_available=model_available,
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                    latency_ms=latency_ms,
                    provenance=provenance,
                    lr_contributions=lr_contributions,
                )
                conn.execute(
                    """INSERT INTO decision_explanations (
                        decision_id, decision_mode,
                        model_id, model_version, ml_score, ml_threshold,
                        rule_recommendation, ml_recommendation,
                        previous_tier, mandatory_tier_floor, proposed_tier, final_tier,
                        budget_blocked, reason_codes_json, decision_reason,
                        ml_influence_status, fallback_used, fallback_reason,
                        feature_contributions_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        int(cur.lastrowid),
                        self.decision_mode,
                        model_id,
                        model_version,
                        ml_score,
                        ml_threshold,
                        rule_rec,
                        ml_rec,
                        prev_tier,
                        mandatory_floor,
                        proposed_tier,
                        target_tier,
                        1 if budget.get("blocked") else 0,
                        json.dumps(reason_codes),
                        explanation["decision_reason"],
                        explanation["ml_influence_status"],
                        1 if fallback_used else 0,
                        fallback_reason,
                        json.dumps(lr_contributions) if lr_contributions is not None else None,
                    ),
                )

            return {
                "session_id": session_id,
                "visitor_id": masked_id,
                "stage": stage,
                "score": round(score, 4),
                "score_source": score_source,
                "model_name": model_name,
                "threshold_applied": round(threshold_applied, 4),
                "tier": target_tier,
                "target_tier": target_tier,
                "latency_ms": round(latency_ms, 3),
                "fail_cheap": False,
                "budget": budget,
                "policy_profile": self.policy_profile,
                "provenance": provenance,
                "decision_mode": self.decision_mode,
                "ml_score": round(ml_score, 6) if ml_score is not None else None,
                "ml_threshold": round(ml_threshold, 6) if ml_threshold is not None else None,
                "rule_recommendation": rule_rec,
                "ml_recommendation": ml_rec,
                "previous_tier": prev_tier,
                "mandatory_tier_floor": mandatory_floor,
                "proposed_tier": proposed_tier,
                "fallback_used": fallback_used,
                "reason_codes": reason_codes,
                "ml_influence_status": explanation["ml_influence_status"],
                "explanation": explanation,
            }

        except Exception:
            # Preserve the recorded floor when scoring fails before budget admission.
            floor = TIER_RANK.get(current_tier, 1)
            try:
                with self._connection() as conn:
                    row = conn.execute("SELECT tier FROM session_budget WHERE session_id=?", (session_id,)).fetchone()
                    if row:
                        floor = max(floor, row[0])
            except sqlite3.Error:
                pass
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            final_fail_tier = RANK_TO_TIER[floor]
            return {
                "session_id": session_id,
                "visitor_id": masked_id,
                "stage": stage,
                "score": 0.0,
                "score_source": "fail_cheap_fallback",
                "model_name": "None",
                "policy_profile": self.policy_profile,
                "decision_mode": self.decision_mode,
                "threshold_applied": 0.50,
                "tier": final_fail_tier,
                "target_tier": final_fail_tier,
                "latency_ms": round(latency_ms, 3),
                "fail_cheap": True,
                "fallback_used": True,
                "reason_codes": ["FALLBACK"],
                "provenance": provenance,
            }

    def record_session(
        self,
        source_ip: str,
        tier_served: str = "T1",
        value_label: int | None = None,
        agent_score: float | None = None,
    ) -> dict[str, Any]:
        """
        Records completed session in visitor memory to persist tier history.
        Completes the operational lifecycle hook when sessions terminate.
        """
        try:
            return self.memory.record_session(
                source_ip=source_ip,
                tier_served=tier_served,
                value_label=value_label,
                agent_score=agent_score,
            )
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
    ) -> dict[str, Any]:
        if provenance not in VALID_PROVENANCES:
            raise ValueError(f"Invalid provenance {provenance!r}; must be one of {sorted(VALID_PROVENANCES)}")
        url = f"{self.base_url}/decide"
        payload = {
            "session_id": session_id,
            "source_ip": source_ip or visitor_ip or "127.0.0.1",
            "stage": stage,
            "features": features or {},
            "current_tier": current_tier,
            "provenance": provenance,
        }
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

    def record_session(
        self,
        source_ip: str,
        tier_served: str = "T1",
        value_label: int | None = None,
        agent_score: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/record_session"
        payload = {
            "source_ip": source_ip,
            "tier_served": tier_served,
            "value_label": value_label,
            "agent_score": agent_score,
        }
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            pass
        return {}


def _unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON field")
    return data


def _valid_decision(payload):
    if not payload.get("session_id") or payload.get("current_tier", "T1") not in TIER_RANK:
        return False
    if payload.get("stage", "S0") not in ("S0", "S1", "S2", "S3", "S4", "S5"):
        return False
    features = payload.get("features", {})
    if not isinstance(features, dict):
        return False
    for key, value in features.items():
        if isinstance(value, str) and key in ("client_version", "hassh", "command"):
            if len(value) > 4096 or "\x00" in value:
                return False
        elif not isinstance(value, (int, float)) or not 0 <= value <= sys.maxsize:
            return False
    return True


class GatekeeperHTTPHandler(http.server.BaseHTTPRequestHandler):
    """Minimal HTTP request handler for Gatekeeper REST service."""

    timeout = 0.10  # Leave time for a response before the sensor deadline.

    _counter_lock = Lock()

    def _rejections(self, reason=None):
        # Counters belong to this server instance. Store only fixed reason keys.
        with self._counter_lock:
            if not hasattr(self.server, "rejected"):
                self.server.rejected = dict.fromkeys(("400", "408", "413", "invalid_provenance"), 0)
            if reason is not None:
                self.server.rejected[reason] += 1
            return self.server.rejected.copy()

    def send_response(self, code, message=None):
        if code in (400, 408, 413):
            self._rejections(getattr(self, "_reason", str(int(code))))
        super().send_response(code, message)

    def do_GET(self) -> None:
        if self.path in ("/health", "/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            health = {"status": "ok", "service": "gatekeeper", "version": "1.0.0",
                      "policy_profile": getattr(getattr(self.server, "decision_engine", None), "policy_profile", "UNKNOWN"),
                      "rejected": self._rejections()}
            self.wfile.write(json.dumps(health).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def _bad_request(self):
        self.send_response(400)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            self._bad_request()
            return
        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            self.send_error(413 if content_length > MAX_REQUEST_BYTES else 400)
            if content_length > MAX_REQUEST_BYTES:
                # Finish the response before close can reset a socket with unread data.
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                    self.connection.setblocking(False)
                    self.rfile.read(MAX_REQUEST_BYTES + 1)
                except OSError:
                    pass
            return
        try:
            deadline = time.monotonic() + self.timeout
            body = bytearray()
            while len(body) < content_length:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(content_length - len(body))
                if not chunk:
                    raise ValueError("incomplete body")
                body.extend(chunk)
            payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        except TimeoutError:
            self.connection.settimeout(self.timeout)
            self.send_error(408)
            return
        except (ValueError, RecursionError):
            self._bad_request()
            return

        if not isinstance(payload, dict):
            self._bad_request()
            return
        for key in ("session_id", "source_ip", "visitor_ip", "stage", "current_tier", "provenance"):
            value = payload.get(key)
            if key in payload and (not isinstance(value, str) or len(value) > 1024
                                   or "\x00" in value or not value.isprintable()):
                self._bad_request()
                return

        engine: DecisionEngine = getattr(self.server, "decision_engine", None)
        if not engine:
            self.send_response(500)
            self.end_headers()
            return

        if self.path == "/decide":
            if not payload:
                # Preserve the empty-object response without admitting a fictitious session.
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"session_id":"sess_unknown","tier":"T1","target_tier":"T1","fail_cheap":true}')
                return
            if not _valid_decision(payload):
                self._bad_request()
                return
            prov = payload.get("provenance", "UNKNOWN")
            if prov not in VALID_PROVENANCES:
                self._reason = "invalid_provenance"
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid provenance"}).encode("utf-8"))
                return

            resp = engine.decide(
                session_id=payload.get("session_id", "sess_unknown"),
                source_ip=payload.get("source_ip") or payload.get("visitor_ip"),
                stage=payload.get("stage", "S0"),
                features=payload.get("features", {}),
                current_tier=payload.get("current_tier", "T1"),
                provenance=prov,
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        elif self.path == "/record_session":
            resp = engine.record_session(
                source_ip=payload.get("source_ip", "127.0.0.1"),
                tier_served=payload.get("tier_served", "T1"),
                value_label=payload.get("value_label"),
                agent_score=payload.get("agent_score"),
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


class GatekeeperHTTPServer(http.server.ThreadingHTTPServer):
    """Queue incoming sensor connections during short bursts."""
    request_queue_size = LISTEN_BACKLOG


def run_server(
    host: str = "127.0.0.1",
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
    server = GatekeeperHTTPServer((host, port), GatekeeperHTTPHandler)
    server.decision_engine = engine  # type: ignore[attr-defined]
    mode_label = "LAB" if lab_mode else "PRODUCTION"
    print(f"Gatekeeper Decision Service [{mode_label}] listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def build_parser():
    """Build the CLI with local-only network defaults."""
    parser = argparse.ArgumentParser(description="Gatekeeper Decision Service")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host to bind (default: %(default)s)")
    parser.add_argument("--port", type=int, default=5000, help="HTTP port to bind (default: 5000)")
    parser.add_argument("--db", default="gatekeeper/gatekeeper.db", help="Path to SQLite DB")
    parser.add_argument("--lab-mode", action="store_true",
                        help="Use lower demo thresholds (config/policy_lab.yaml) so interactive "
                             "attackers visibly trigger T2 escalation in live demonstrations")
    return parser


if __name__ == "__main__":
    args = build_parser().parse_args()
    run_server(host=args.host, port=args.port, db_path=args.db, lab_mode=args.lab_mode)
