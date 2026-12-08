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
from gatekeeper.features import stage_vector, STAGE_ALLOWED_FEATURES
from gatekeeper.policy import EscalationPolicy, SessionBudget
from gatekeeper.visitor_memory import VisitorMemory, derive_visitor_id, get_masked_id

VALID_PROVENANCES = frozenset({"SYNTHETIC", "LAB", "LIVE", "UNKNOWN"})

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
            if (
                _finite_float(features.get("cnt_file_download", 0)) > 0
                or _finite_float(features.get("cnt_file_upload", 0)) > 0
                or _finite_float(features.get("cnt_direct_tcpip_request", 0)) > 0
            ):
                return 0.80, "heuristic_file_transfer", "HeuristicTransfer"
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

            # 2. Score computation
            score, score_source, model_name = self.score_features(stage, feats)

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
            # escalate fresh sessions to T2 on score alone (bot_like, transfer_like,
            # and empty vectors all exceed 0.045197). Require corroborating PTY or
            # transfer/direct-TCPIP evidence for discretionary S3 escalation while
            # strictly preserving monotone upward-only current/memory retention.
            if not self.lab_mode and stage == "S3" and score_source == "ml_model_s3":
                if current_tier != "T1" or memory_tier != "T1":
                    decision_reason = "s3_monotone_tier_retention"
                else:
                    has_pty, has_transfer = self._s3_corroboration_signals(feats)
                    if has_pty:
                        target_tier = "T2"
                        decision_reason = "s3_ml_corroborated_by_pty"
                    elif has_transfer:
                        target_tier = "T2"
                        decision_reason = "s3_ml_corroborated_by_transfer"
                    else:
                        target_tier = "T1"
                        decision_reason = "s3_held_t1_uncorroborated_ml"

            # One transaction admits the session and logs its decision atomically.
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

            return {
                "session_id": session_id,
                "visitor_id": masked_id,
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
