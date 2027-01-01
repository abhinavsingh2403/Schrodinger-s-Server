"""
Read-Only Results Dashboard for Schrödinger's Server.
Pre-registered in SPEC.md Section 4 and AGENTS.md Rule 19.

Rules enforced:
- Every panel is explicitly labeled RECORDED, LAB, LIVE, SYNTHETIC, MIXED, or UNKNOWN.
- All attacker identifiers are cryptographically masked (vis_xxxx); zero raw IPs exposed.
- Impeccable dark-mode UI with high data density and zero external npm/pip dependencies.
- Zero fabricated data: all figures originate from results/*.json or SQLite decision log.
"""

from __future__ import annotations

import argparse
import http.server
from html import escape
import json
import logging
import os
import sqlite3
import statistics
import sys
import urllib.error
import urllib.request
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

# Ensure project root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboard import decision_views, evidence

logger = logging.getLogger("dashboard")


MAX_DECISIONS = 500
VALID_PROVENANCES = frozenset({"SYNTHETIC", "LAB", "LIVE", "UNKNOWN"})
_HYBRID_PLOTS_ROOT = Path(__file__).resolve().parents[1] / "results" / "hybrid"
_HYBRID_PLOTS = frozenset({
    "model_comparison.png",
    "precision_recall_curve.png",
    "budget_vs_recall.png",
    "latency_comparison.png",
    "ml_influence_comparison.png",
    "tier_distribution.png",
})
_TWO_REALITIES_ROOT = Path(__file__).resolve().parent / "static" / "two-realities"
_TWO_REALITIES_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def normalize_policy_profile(value):
    """Only engine-defined profiles are meaningful; legacy/invalid values stay unknown."""
    return value if value in ('DEFAULT', 'LAB_DEMO') else 'UNKNOWN'


def resolve_policy_profile(profiles):
    """Summarize the rows represented by this response, including unknown rows."""
    unique = {normalize_policy_profile(value) for value in profiles}
    return next(iter(unique)) if len(unique) == 1 else ('MIXED' if unique else 'UNKNOWN')


def decision_metadata_select(conn):
    """Read older databases without migrating or hiding their decision rows."""
    if conn.execute("PRAGMA user_version").fetchone()[0] == 1:
        return "provenance, policy_profile, score_source"
    columns = {row[1] for row in conn.execute('PRAGMA table_info(decision_log)')}
    return ", ".join(
        name if name in columns else f"'UNKNOWN' AS {name}"
        for name in ("provenance", "policy_profile", "score_source")
    )


def resolve_decision_provenance(mode: str, row_provenances: List[str]) -> str:
    """
    Deterministically resolves the aggregate sensor/decision provenance label.
    Shared by both /api/stats and /api/decisions.

    Rules:
    1. If there are no rows in the decision log:
       Return 'SYNTHETIC' if mode == 'SYNTHETIC' else 'UNKNOWN'.
    2. If all rows share the same provenance (e.g. all 'SYNTHETIC' or all 'LAB'):
       Return that row provenance.
       Note: A LAB-only DB under mode == 'LIVE' returns 'LAB', not 'LIVE'.
    3. If rows have mixed provenance (e.g. some 'SYNTHETIC' and some 'LAB'):
       Return 'MIXED'.
    """
    if not row_provenances:
        return "SYNTHETIC" if mode.upper() == "SYNTHETIC" else "UNKNOWN"

    clean_prov = [
        p.upper() if (p and p.upper() in VALID_PROVENANCES) else "UNKNOWN"
        for p in row_provenances
    ]
    unique_prov = set(clean_prov)
    if not unique_prov:
        return "SYNTHETIC" if mode.upper() == "SYNTHETIC" else "UNKNOWN"

    if len(unique_prov) > 1:
        return "MIXED"

    return next(iter(unique_prov))


class DashboardServer:
    """Core state and data provider for the read-only dashboard."""

    def __init__(
        self,
        db_path: str | Path = "gatekeeper/gatekeeper.db",
        base_rates_path: str | Path = "results/base_rates.json",
        arm_simulation_path: str | Path = "results/arm_simulation.json",
        natural_experiment_path: str | Path = "results/natural_experiment.json",
        model_path: str | Path = "models/model_s3.json",
        exp0_path: str | Path = "results/exp0/rules_summary.json",
        mode: str = "LAB",
        host: str = "127.0.0.1",
        port: int = 8080,
        gatekeeper_host: str = "127.0.0.1",
        gatekeeper_port: int = 15000,
    ) -> None:
        self.db_path = str(db_path)
        self.base_rates_path = str(base_rates_path)
        self.arm_simulation_path = str(arm_simulation_path)
        self.natural_experiment_path = str(natural_experiment_path)
        self.model_path = str(model_path)
        self.exp0_path = str(exp0_path)
        self.mode = mode.upper() if mode.upper() in ("LIVE", "LAB", "SYNTHETIC", "UNKNOWN") else "UNKNOWN"
        self.host = host
        self.gatekeeper_host = gatekeeper_host
        self.gatekeeper_port = gatekeeper_port
        self.port = port
        self.httpd: Optional[http.server.HTTPServer] = None

    def _get_db_connection(self) -> Optional[sqlite3.Connection]:
        """Safely open read-only connection to SQLite database."""
        if not os.path.exists(self.db_path):
            return None
        try:
            conn = sqlite3.connect(Path(self.db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3.0)
            conn.row_factory = sqlite3.Row
            return conn
        except Exception:
            return None

    def get_stats_data(self) -> Dict[str, Any]:
        """Returns aggregated metrics for the RECORDED dataset and LAB/LIVE engine.
        
        If results/base_rates.json is missing, returns status 'NO DATA'.
        """
        if not os.path.exists(self.base_rates_path):
            return {"status": "NO DATA", "source": "RECORDED"}

        dataset_stats: Dict[str, Any] = {
            "source": "RECORDED",
            "label": "RECORDED",
            "total_sessions": None,
            "positive_sessions": None,
            "base_rate_pct": None,
            "days_covered": None,
            "source_description": "RECORDED",
        }

        try:
            with open(self.base_rates_path, "r", encoding="utf-8") as f:
                br = json.load(f)
                overall = br.get("overall", {})
                total = overall.get("total_sessions", br.get("total_sessions"))
                val1_approx = overall.get("value_1_approximation", {})
                pos = val1_approx.get("count", br.get("value_1_count"))

                dataset_stats["total_sessions"] = total
                dataset_stats["positive_sessions"] = pos
                if total and pos is not None:
                    dataset_stats["base_rate_pct"] = round((pos / total) * 100, 2)
                by_day = br.get("by_day", {})
                if isinstance(by_day, dict) and by_day:
                    dataset_stats["days_covered"] = len(by_day)
                dataset_stats["source_description"] = br.get("metadata", {}).get(
                    "approximation_note", "Cowrie public aggregation (DATA.md D1)"
                )
        except Exception as e:
            logger.warning("Error reading %s: %s", self.base_rates_path, e)
            return {"status": "NO DATA", "source": "RECORDED"}

        # Sensor decisions stats (LAB / LIVE / SYNTHETIC / MIXED)
        tier_counts = {"T1": 0, "T2": 0, "T3": 0}
        total_decisions = 0
        p95_lat = None
        row_provenances: List[str] = []
        profiles = []
        sensor_read_ok = False

        conn = self._get_db_connection()
        if conn:
            try:
                metadata = decision_metadata_select(conn)
                conn.execute("BEGIN")
                # Four tiers including UNKNOWN, four provenance values and three profiles.
                rows = conn.execute(f"""
                    SELECT CASE WHEN tier_decided IN ('T1','T2','T3') THEN tier_decided ELSE 'UNKNOWN' END AS tier_decided,
                           CASE WHEN upper(provenance) IN ('LIVE','LAB','SYNTHETIC') THEN upper(provenance) ELSE 'UNKNOWN' END AS provenance,
                           CASE WHEN policy_profile IN ('LAB_DEMO','DEFAULT') THEN policy_profile ELSE 'UNKNOWN' END AS policy_profile,
                           COUNT(*) AS n
                    FROM (SELECT tier_decided, {metadata} FROM decision_log)
                    GROUP BY 1, 2, 3 LIMIT 48
                """)
                for row in rows:
                    tier = row["tier_decided"]
                    tier_counts[tier] = tier_counts.get(tier, 0) + row["n"]
                    total_decisions += row["n"]
                    row_provenances.append(row["provenance"] or "UNKNOWN")
                    profiles.append(row["policy_profile"])
                percentile = conn.execute("""
                    SELECT latency_ms FROM decision_log
                    WHERE latency_ms IS NOT NULL ORDER BY latency_ms LIMIT 1
                    OFFSET (SELECT CAST(COUNT(*) * 0.95 AS INTEGER)
                            FROM decision_log WHERE latency_ms IS NOT NULL)
                """).fetchone()
                if percentile:
                    p95_lat = float(percentile[0])
                sensor_read_ok = True
            except Exception:
                pass
            finally:
                conn.close()


        # Shared provenance resolution across stats and decisions
        sensor_source = resolve_decision_provenance(self.mode, row_provenances)

        sensor_stats = {
            "policy_profile": resolve_policy_profile(profiles),
            "source": sensor_source,
            "label": sensor_source,
            "total_decisions": total_decisions,
            "tier_counts": tier_counts,
            "escalated_count": tier_counts.get("T2", 0) + tier_counts.get("T3", 0),
            "escalation_rate_pct": round(
                ((tier_counts.get("T2", 0) + tier_counts.get("T3", 0)) / total_decisions * 100), 2
            ) if total_decisions > 0 else None,
            "p95_latency_ms": round(p95_lat, 2) if p95_lat is not None else None,
        }

        if not sensor_read_ok:
            sensor_stats["status"] = "NO DATA"

        return {
            "status": "ok",
            "source": "RECORDED",
            "dataset": dataset_stats,
            "sensor": sensor_stats,
        }

    def get_decisions_data(self, limit: int = 50, public: bool = False, *, session=None) -> Dict[str, Any]:
        """Returns the recent decision stream with cryptographically masked visitor IDs."""
        if not os.path.exists(self.db_path):
            fallback_source = resolve_decision_provenance(self.mode, [])
            return {"status": "NO DATA", "source": fallback_source, "label": fallback_source, "policy_profile": "UNKNOWN", "decisions": []}

        read_ok = True
        rows = []
        decisions: List[Dict[str, Any]] = []
        row_provenances: List[str] = []
        conn = self._get_db_connection()

        if conn:
            try:
                metadata = decision_metadata_select(conn)
                limit = MAX_DECISIONS if limit < 0 else min(limit, MAX_DECISIONS)
                where = ""
                params = []
                if session is not None:
                    # Resolve historical public IDs without returning raw identifiers.
                    conn.create_function("public_id", 1, lambda key: decision_views.masked(key, "ses_"))
                    where = """WHERE session_id = (
                        SELECT session_id FROM decision_log WHERE public_id(session_id) = ? LIMIT 1
                    )"""
                    params.append(session)
                rows = conn.execute(
                    f"""
                    SELECT session_id, visitor_id, stage, score, tier_decided, latency_ms, timestamp, {metadata}
                    FROM decision_log {where}
                    ORDER BY id DESC LIMIT ?
                    """,
                    (*params, limit + 1),
                ).fetchall()

                for r in rows[:limit]:
                    vid = r["visitor_id"]
                    masked = vid if vid.startswith("vis_") else f"vis_{vid[:8]}"
                    raw_prov = r["provenance"] if ("provenance" in r.keys() and r["provenance"]) else "UNKNOWN"
                    prov = raw_prov.upper() if raw_prov and raw_prov.upper() in VALID_PROVENANCES else "UNKNOWN"
                    row_provenances.append(prov)
                    decisions.append({
                        "session_id": r["session_id"],
                        "visitor_id": vid if public else masked,
                        "stage": r["stage"],
                        "score": decision_views.number(r["score"]),
                        "tier": r["tier_decided"],
                        "latency_ms": decision_views.number(r["latency_ms"]),
                        "timestamp": r["timestamp"],
                        "provenance": prov,
                        "policy_profile": normalize_policy_profile(r['policy_profile']),
                        "score_source": r["score_source"],
                    })
            except Exception:
                read_ok = False
            finally:
                conn.close()

        if public:
            decisions = [decision_views.public_row(row) for row in decisions]
        # Shared provenance resolution across stats and decisions
        source = resolve_decision_provenance(self.mode, row_provenances)

        return {
            "status": "ok" if read_ok and conn else "NO DATA",
            "source": source,
            "label": source,
            "count": len(decisions),
            "truncated": bool(read_ok and conn and len(rows) > limit),
            "policy_profile": resolve_policy_profile(r['policy_profile'] for r in decisions),
            "decisions": decisions,
        }

    def get_sessions_data(self, public=False, include_summary=False):
        """Summarize recent decisions; returning means an earlier session in this window."""
        payload = self.get_decisions_data(limit=-1, public=public)
        rows = list(reversed(payload['decisions']))
        sessions, seen = {}, set()
        for row in rows:
            sid = row['session_id']
            if sid not in sessions:
                sessions[sid] = {'session_id': sid, 'visitor_id': row['visitor_id'],
                    'returning_visitor': row['visitor_id'] in seen, 'stages': {},
                    'transitions': [], 'decisions': [], 'reached_t2': False}
                seen.add(row['visitor_id'])
            session = sessions[sid]
            previous = session['decisions'][-1]['tier'] if session['decisions'] else None
            if previous and previous != row['tier']:
                session['transitions'].append({'stage': row['stage'], 'from': previous, 'to': row['tier']})
            session['stages'][row['stage']] = row['tier']
            session['decisions'].append(row)
            session['reached_t2'] |= row['tier'] in ('T2', 'T3')
        times = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
        count = len(sessions)
        escalated = sum(s['reached_t2'] for s in sessions.values())
        result = {'status': payload['status'], 'source': payload['source'],
            'has_lab_demo': any(r['policy_profile'] == 'LAB_DEMO' for r in rows),
            'sessions': list(sessions.values()),
            'kpis': {'sessions': count, 'reached_t2': escalated,
                'escalation_fraction': escalated/count if count else None,
                'median_compute_ms': statistics.median(round(t, 2) for t in times) if times else None}}
        if payload.get("truncated"):
            result["recent_decision_limit"] = MAX_DECISIONS
        if include_summary:
            result["summary"] = decision_views.summarize_decisions(rows)
        return result

    def get_arms_data(self) -> Dict[str, Any]:
        """Returns comparative intelligence yield per rupee across experimental arms.
        
        Reads only results/arm_simulation.json. Zero fabricated fallback data.
        """
        if not os.path.exists(self.arm_simulation_path):
            return {"status": "NO DATA", "source": "RECORDED"}

        try:
            with open(self.arm_simulation_path, "r", encoding="utf-8") as f:
                sim_data = json.load(f)
            arms_payload = dict(sim_data.get("arms", {}))
            if "Arm D (Adaptive)" in arms_payload and "Arm D (Schrodinger Adaptive)" not in arms_payload:
                arms_payload["Arm D (Schrodinger Adaptive)"] = arms_payload["Arm D (Adaptive)"]

            return {
                "status": "ok",
                "source": "RECORDED",
                "label": "RECORDED",
                "badge": "SIMULATED ORACLE (HINDSIGHT UPPER BOUND)",
                "methodology": "Oracle Retrospective Simulation",
                "scientific_disclaimer": "Retrospective counter-based policy (Oracle Upper Bound); not an online early gatekeeper.",
                **arms_payload,
            }
        except Exception as e:
            logger.warning("Could not read %s: %s", self.arm_simulation_path, e)
            return {"status": "NO DATA", "source": "RECORDED"}

    def get_natural_experiment_data(self) -> Dict[str, Any]:
        """Returns natural experiment association results from results/natural_experiment.json."""
        if not os.path.exists(self.natural_experiment_path):
            return {"status": "NO DATA", "source": "RECORDED"}

        try:
            with open(self.natural_experiment_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["source"] = "RECORDED"
            data["status"] = "ok"
            return data
        except Exception as e:
            logger.warning("Could not read %s: %s", self.natural_experiment_path, e)
            return {"status": "NO DATA", "source": "RECORDED"}

    def get_model_data(self) -> Dict[str, Any]:
        """Returns the serialized model schema and metadata."""
        if not os.path.exists(self.model_path):
            return {"status": "NO DATA", "source": "RECORDED"}

        try:
            with open(self.model_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["source"] = "RECORDED"
            data["status"] = "ok"
            return data
        except Exception as e:
            logger.warning("Could not read %s: %s", self.model_path, e)
            return {"status": "NO DATA", "source": "RECORDED"}

    def get_exp0_data(self) -> Dict[str, Any]:
        """Returns Experiment 0 summary data."""
        if not os.path.exists(self.exp0_path):
            return {"status": "NO DATA", "source": "RECORDED"}

        try:
            with open(self.exp0_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["source"] = "RECORDED"
            data["status"] = "ok"
            return data
        except Exception as e:
            logger.warning("Could not read %s: %s", self.exp0_path, e)
            return {"status": "NO DATA", "source": "RECORDED"}

    def get_detector_data(self) -> Dict[str, Any]:
        """Returns third-party detector evaluation status (EVAL H4)."""
        detector_file = Path(__file__).resolve().parent.parent / "results" / "detector_eval.json"
        if not os.path.exists(detector_file):
            return {
                "status": "NO DATA",
                "source": "RECORDED",
                "badge": "EVAL H4 NOT YET EVALUATED",
                "message": "EVAL H4 NOT YET EVALUATED: Third-party detector evaluation is held out for live trial (see HANDOFF.md).",
            }

        try:
            with open(detector_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["source"] = "RECORDED"
            data["status"] = "ok"
            return data
        except Exception as e:
            logger.warning("Could not read %s: %s", detector_file, e)
            return {
                "status": "NO DATA",
                "source": "RECORDED",
                "badge": "EVAL H4 NOT YET EVALUATED",
            }

    def get_ai_intelligence_data(self, limit: int = 100) -> Dict[str, Any]:
        """Read-only summary of Hybrid Decision Engine modes, explanations, and offline evaluation."""
        model_info: Dict[str, Any] = {
            "model_name": "NO DATA",
            "model_availability": "UNAVAILABLE",
            "threshold_10pct_budget": None,
            "stage": "S3",
        }
        if os.path.exists(self.model_path):
            try:
                with open(self.model_path, "r", encoding="utf-8") as mf:
                    mjson = json.load(mf)
                if mjson.get("stage") == "S3" and isinstance(mjson.get("features"), list):
                    model_info["model_name"] = str(mjson.get("model_name", "LogisticRegression(C=0.01)"))
                    model_info["model_availability"] = "AVAILABLE"
                    model_info["threshold_10pct_budget"] = decision_views.number(mjson.get("threshold_10pct_budget"))
            except Exception:
                model_info["model_availability"] = "UNAVAILABLE"

        hybrid_dir = Path(self.base_rates_path).resolve().parent / "hybrid"
        if not hybrid_dir.is_dir():
            hybrid_dir = Path(__file__).resolve().parents[1] / "results" / "hybrid"

        eval_summary: Dict[str, Any] = {"status": "NOT RUN"}
        comp_path = hybrid_dir / "policy_comparison.json"
        if comp_path.is_file():
            try:
                comp_data = evidence.clean(json.loads(comp_path.read_text(encoding="utf-8")))
                eval_summary = {
                    "status": "ok",
                    "generated_at_utc": comp_data.get("generated_at_utc"),
                    "operational_replay": comp_data.get("operational_replay"),
                    "heldout_historical": {
                        k: v for k, v in (comp_data.get("heldout_historical") or {}).items()
                        if k != "pr_curves"
                    },
                    "event_prefix_live_boundary": comp_data.get("event_prefix_live_boundary"),
                    "v4_shadow_compatibility": comp_data.get("v4_shadow_compatibility"),
                    "available_plots": [
                        name for name in sorted(_HYBRID_PLOTS)
                        if (hybrid_dir / name).is_file()
                    ],
                }
            except Exception:
                eval_summary = {"status": "NOT RUN"}

        empty_kpis: Dict[str, Any] = {
            "active_decision_mode": "UNKNOWN",
            "active_ml_model": model_info["model_name"],
            "model_availability": model_info["model_availability"],
            "ml_influence_rate_pct": None,
            "ml_triggered_upgrades": 0,
            "rule_triggered_upgrades": 0,
            "budget_blocked_recommendations": 0,
            "average_decision_latency_ms": None,
            "model_fallback_count": 0,
            "budget_utilization_pct": None,
            "total_decisions": 0,
        }

        conn = self._get_db_connection()
        if not conn:
            source = resolve_decision_provenance(self.mode, [])
            return {
                "status": "NO DATA",
                "source": source,
                "label": source,
                "policy_profile": "UNKNOWN",
                "kpis": empty_kpis,
                "model": model_info,
                "decisions": [],
                "evaluation": eval_summary,
            }

        decisions: List[Dict[str, Any]] = []
        row_provenances: List[str] = []
        row_profiles: List[str] = []
        row_modes: set[str] = set()
        read_ok = False

        try:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "decision_log" in tables:
                dl_cols = {r[1] for r in conn.execute("PRAGMA table_info(decision_log)").fetchall()}
                has_expl = "decision_explanations" in tables
                has_budget = "session_budget" in tables

                mode_expr = "d.decision_mode" if "decision_mode" in dl_cols else "'DEFAULT' AS decision_mode"
                prov_expr = "d.provenance" if "provenance" in dl_cols else "'UNKNOWN' AS provenance"
                prof_expr = "d.policy_profile" if "policy_profile" in dl_cols else "'UNKNOWN' AS policy_profile"
                src_expr = "d.score_source" if "score_source" in dl_cols else "'UNKNOWN' AS score_source"

                agg = conn.execute(
                    "SELECT COUNT(*) AS n, AVG(d.latency_ms) AS avg_lat FROM decision_log d"
                ).fetchone()
                total_decisions = int(agg["n"] or 0) if agg else 0
                avg_lat = decision_views.number(agg["avg_lat"]) if agg else None

                budget_util_pct = None
                if has_budget:
                    b_row = conn.execute("SELECT COUNT(*) AS n, SUM(tier >= 2) AS esc FROM session_budget").fetchone()
                    if b_row and int(b_row["n"] or 0) > 0:
                        budget_util_pct = round(int(b_row["esc"] or 0) / int(b_row["n"]) * 100.0, 2)

                ml_influence_rate = None
                ml_upgrades = 0
                rule_upgrades = 0
                budget_blocked = 0
                fallback_count = 0

                if has_expl:
                    ex_agg = conn.execute(
                        """
                        SELECT
                            SUM(CASE WHEN e.ml_influence_status = 'ML_UPGRADE_TRIGGERED' THEN 1 ELSE 0 END) AS ml_upg,
                            SUM(CASE WHEN e.ml_influence_status IN ('ML_UPGRADE_TRIGGERED', 'ML_RESTRAINED_RULE_UPGRADE') THEN 1 ELSE 0 END) AS tier_chg,
                            SUM(CASE WHEN d.stage = 'S3' AND e.ml_recommendation IS NOT NULL THEN 1 ELSE 0 END) AS eligible_s3,
                            SUM(CASE WHEN e.final_tier = 'T2' AND COALESCE(e.ml_influence_status, '') NOT IN ('ML_UPGRADE_TRIGGERED', 'ML_OVERRIDDEN_BY_MANDATORY_FLOOR', 'ML_AGREED_UPGRADE') THEN 1 ELSE 0 END) AS rule_upg,
                            SUM(CASE WHEN e.budget_blocked = 1 THEN 1 ELSE 0 END) AS blocked_cnt,
                            SUM(CASE WHEN e.fallback_used = 1 THEN 1 ELSE 0 END) AS fb_cnt
                        FROM decision_explanations e
                        JOIN decision_log d ON d.id = e.decision_id
                        """
                    ).fetchone()
                    if ex_agg:
                        ml_upgrades = int(ex_agg["ml_upg"] or 0)
                        rule_upgrades = int(ex_agg["rule_upg"] or 0)
                        budget_blocked = int(ex_agg["blocked_cnt"] or 0)
                        fallback_count = int(ex_agg["fb_cnt"] or 0)
                        eligible = int(ex_agg["eligible_s3"] or 0)
                        if eligible > 0:
                            ml_influence_rate = round(int(ex_agg["tier_chg"] or 0) / eligible * 100.0, 2)

                    sql = f"""
                        SELECT
                            d.session_id, d.visitor_id, d.stage, d.score, d.tier_decided, d.latency_ms, d.timestamp,
                            {prov_expr}, {prof_expr}, {src_expr}, {mode_expr},
                            e.model_id, e.model_version, e.ml_score, e.ml_threshold,
                            e.rule_recommendation, e.ml_recommendation, e.previous_tier,
                            e.mandatory_tier_floor, e.proposed_tier, e.final_tier,
                            e.budget_blocked, e.reason_codes_json, e.decision_reason,
                            e.ml_influence_status, e.fallback_used, e.fallback_reason,
                            e.feature_contributions_json
                        FROM decision_log d
                        LEFT JOIN decision_explanations e ON e.decision_id = d.id
                        ORDER BY d.id DESC LIMIT ?
                    """
                else:
                    sql = f"""
                        SELECT
                            d.session_id, d.visitor_id, d.stage, d.score, d.tier_decided, d.latency_ms, d.timestamp,
                            {prov_expr}, {prof_expr}, {src_expr}, {mode_expr}
                        FROM decision_log d
                        ORDER BY d.id DESC LIMIT ?
                    """

                safe_limit = min(max(1, int(limit)), MAX_DECISIONS)
                for r in conn.execute(sql, (safe_limit,)).fetchall():
                    rk = set(r.keys())
                    raw_prov = r["provenance"] if "provenance" in rk and r["provenance"] else "UNKNOWN"
                    prov = raw_prov.upper() if raw_prov.upper() in VALID_PROVENANCES else "UNKNOWN"
                    row_provenances.append(prov)
                    prof = normalize_policy_profile(r["policy_profile"] if "policy_profile" in rk else "UNKNOWN")
                    row_profiles.append(prof)
                    dmode = str(r["decision_mode"]) if "decision_mode" in rk and r["decision_mode"] else "DEFAULT"
                    row_modes.add(dmode)

                    contrib_obj = None
                    if "feature_contributions_json" in rk and r["feature_contributions_json"]:
                        try:
                            contrib_obj = json.loads(r["feature_contributions_json"])
                        except Exception:
                            contrib_obj = None
                    reasons = []
                    if "reason_codes_json" in rk and r["reason_codes_json"]:
                        try:
                            reasons = json.loads(r["reason_codes_json"])
                        except Exception:
                            reasons = []

                    blocked_val = bool(r["budget_blocked"]) if "budget_blocked" in rk and r["budget_blocked"] is not None else False
                    floor_val = r["mandatory_tier_floor"] if "mandatory_tier_floor" in rk and r["mandatory_tier_floor"] else "T1"
                    b_label = "BLOCKED" if blocked_val else ("MANDATORY_FLOOR" if floor_val in ("T2", "T3") else "ADMITTED")

                    decisions.append({
                        "session_id": decision_views.masked(r["session_id"], "ses_"),
                        "visitor_id": decision_views.masked(r["visitor_id"], "vis_"),
                        "stage": r["stage"],
                        "decision_mode": dmode,
                        "ml_score": decision_views.number(r["ml_score"]) if "ml_score" in rk else None,
                        "applied_threshold": decision_views.number(r["ml_threshold"]) if "ml_threshold" in rk else None,
                        "rule_recommendation": r["rule_recommendation"] if "rule_recommendation" in rk and r["rule_recommendation"] else "UNKNOWN",
                        "ml_recommendation": r["ml_recommendation"] if "ml_recommendation" in rk else None,
                        "previous_tier": r["previous_tier"] if "previous_tier" in rk and r["previous_tier"] else "T1",
                        "final_tier": r["final_tier"] if "final_tier" in rk and r["final_tier"] else r["tier_decided"],
                        "budget_status": b_label,
                        "reason_codes": reasons,
                        "decision_explanation": (r["decision_reason"] if "decision_reason" in rk and r["decision_reason"] else f"Legacy decision ({r['score_source'] if 'score_source' in rk else 'UNKNOWN'})"),
                        "important_features": list((contrib_obj or {}).get("top_features", [])),
                        "feature_contributions": contrib_obj,
                        "ml_influence_status": r["ml_influence_status"] if "ml_influence_status" in rk and r["ml_influence_status"] else "UNKNOWN",
                        "fallback_used": bool(r["fallback_used"]) if "fallback_used" in rk and r["fallback_used"] is not None else False,
                        "latency_ms": decision_views.number(r["latency_ms"]),
                        "timestamp": r["timestamp"],
                        "provenance": prov,
                        "policy_profile": prof,
                    })

                if not has_expl and total_decisions > 0:
                    for item in decisions:
                        if item["final_tier"] == "T2":
                            rule_upgrades += 1

                if len(row_modes) == 1:
                    active_mode = next(iter(row_modes))
                elif len(row_modes) > 1:
                    active_mode = "MIXED"
                else:
                    active_mode = "UNKNOWN"

                empty_kpis.update({
                    "active_decision_mode": active_mode,
                    "ml_influence_rate_pct": ml_influence_rate,
                    "ml_triggered_upgrades": ml_upgrades,
                    "rule_triggered_upgrades": rule_upgrades,
                    "budget_blocked_recommendations": budget_blocked,
                    "average_decision_latency_ms": round(avg_lat, 3) if avg_lat is not None else None,
                    "model_fallback_count": fallback_count,
                    "budget_utilization_pct": budget_util_pct,
                    "total_decisions": total_decisions,
                })
                read_ok = True
        except Exception as e:
            logger.warning("Could not query AI intelligence metrics: %s", e)
        finally:
            conn.close()

        source = resolve_decision_provenance(self.mode, row_provenances)
        return {
            "status": "ok" if (read_ok and empty_kpis["total_decisions"] > 0) else "NO DATA",
            "source": source,
            "label": source,
            "policy_profile": resolve_policy_profile(row_profiles),
            "kpis": empty_kpis,
            "model": model_info,
            "decisions": decisions,
            "evaluation": eval_summary,
        }

    def render_live_html(self) -> str:
        """Render the session-first demo view, without research cost panels."""
        return navigation((Path(__file__).resolve().parent / 'templates/live.html').read_text(encoding='utf-8'), '/mission')

    def render_index_html(self) -> str:
        """Renders responsive single page application with embedded charts."""
        template_path = Path(__file__).resolve().parent / "templates" / "index.html"
        if template_path.exists():
            try:
                return navigation(template_path.read_text(encoding="utf-8"), "/")
            except Exception as e:
                logger.warning("Could not read template %s: %s", template_path, e)

        return """<!DOCTYPE html>
<html>
<head><title>Schrödinger's Server</title></head>
<body>
  <h1>Schrödinger's Server // Cyber Protocol</h1>
  <span>RECORDED</span><span>LAB</span><span>LIVE</span><span>SYNTHETIC</span><span>MIXED</span><span>UNKNOWN</span>
  <div>Yield per Rupee Optimization</div>
  <div>NO DATA</div>
</body>
</html>"""

    def start(self) -> None:
        """Run the dashboard HTTP server."""
        internal_listener = self.host == "dashboard" and os.environ.get("DASHBOARD_COMPOSE_INTERNAL") == "1"
        if self.host != "127.0.0.1" and not internal_listener:
            raise ValueError("Dashboard requires IPv4 loopback")
        handler_cls = make_dashboard_handler(self)
        self.httpd = http.server.ThreadingHTTPServer((self.host, self.port), handler_cls)
        logger.info("Serving Schrödinger's Server dashboard at http://%s:%d", self.host, self.port)
        self.httpd.serve_forever()

    def stop(self) -> None:
        """Gracefully stop server."""
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


PAGE_TITLES = {
    "/evidence": "Evidence Vault",
    "/cost": "Resource Observatory",
    "/ml": "Model & Research",
    "/session": "Session Forensics",
    "/visitors": "Visitor Atlas",
    "/deception": "Deception Engine",
    "/lab": "Lab Console",
    "/replay": "Replay",
    "/detector": "Detector",
}


PRIMARY = ("/", "/mission", "/session", "/visitors", "/deception", "/ml")
SECONDARY = ("/evidence", "/cost", "/replay", "/detector", "/lab")


def navigation(html, current):
    """Use the same page titles and accessible links across the three templates."""
    titles = {**PAGE_TITLES, "/": "Dashboard", "/mission": "Mission Control"}

    def links(routes):
        result = []
        for route in routes:
            active = ' class="active" aria-current="page"' if route == current else ''
            result.append(f'<a href="{route}"{active}>{escape(titles[route])}</a>')
        return " ".join(result)

    frames = {"/": 1, "/mission": 43, "/session": 68, "/visitors": 85, "/deception": 108,
              "/ml": 132, "/cost": 155, "/evidence": 176, "/lab": 189, "/detector": 60, "/replay": 96}
    frame = frames.get(current, 1)
    theme = (Path(__file__).with_name("templates") / "observatory.html").read_text(encoding="utf-8")
    scene = f"<style>:root{{--scene:url('/landing/assets/seq/{frame:04d}.webp')}}</style>"
    html = html.replace("</head>", theme + scene + "</head>", 1)
    return html.replace("{{primary}}", links(PRIMARY)).replace("{{secondary}}", links(SECONDARY))


LEGACY = {
    "sessions": "decision_log", "decisions": "decision_log", "stats": "results/base_rates.json",
    "arms": "results/arm_simulation.json", "model": "models/model_s3.json",
    "exp0": "results/exp0/rules_summary.json", "natural_experiment": "results/natural_experiment.json",
    "detector": "results/detector_eval.json",
}


def probe_gatekeeper_health(
    host: str = "127.0.0.1",
    port: int = 15000,
    timeout: float = 1.0,
) -> Dict[str, Any]:
    """Probe the configured local or Compose-internal gatekeeper.

    Security constraints:
    - The Compose image also permits its fixed internal gatekeeper service name.
    - Prohibits user-supplied or external URLs.
    - Validates HTTP 200 status and {"status": "ok"} response shape.
    - Accurately reports ONLINE, UNAVAILABLE, or UNKNOWN.
    """
    internal_service = host == "gatekeeper" and os.environ.get("DASHBOARD_COMPOSE_INTERNAL") == "1"
    if host not in ("127.0.0.1", "localhost") and not internal_service:
        return {
            "status": "UNKNOWN",
            "service": "gatekeeper",
            "error": "Security boundary: probing non-loopback host is forbidden",
            "port": port,
        }

    url = f"http://{host}:{port}/health"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Schrodinger-Dashboard/1.0", "Accept": "application/json"},
        )
        # Connect directly to loopback. HTTPErrorProcessor is the component
        # that normally dispatches redirects; bypass redirect and proxy handlers.
        class DirectResponse(urllib.request.HTTPErrorProcessor):
            def http_response(self, request, response):
                return response

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), DirectResponse())
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return {
                    "status": "UNAVAILABLE",
                    "service": "gatekeeper",
                    "error": f"Unexpected HTTP status {resp.status}",
                    "port": port,
                }
            raw = resp.read(8193)
            if len(raw) > 8192:
                raise ValueError("Oversized health response")
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and data.get("status") == "ok":
                return {
                    "status": "ONLINE",
                    "service": data.get("service", "gatekeeper"),
                    "version": data.get("version", "unknown"),
                    "policy_profile": normalize_policy_profile(data.get("policy_profile")),
                    "port": port,
                    "target": f"{host}:{port}",
                }
            return {
                "status": "UNAVAILABLE",
                "service": "gatekeeper",
                "error": "Malformed health payload (missing status='ok')",
                "port": port,
            }
    except urllib.error.HTTPError as e:
        return {
            "status": "UNAVAILABLE",
            "service": "gatekeeper",
            "error": f"HTTP error {e.code}: {e.reason}",
            "port": port,
        }
    except urllib.error.URLError as e:
        return {
            "status": "UNAVAILABLE",
            "service": "gatekeeper",
            "error": f"Connection failed: {e.reason}",
            "port": port,
        }
    except TimeoutError:
        return {
            "status": "UNAVAILABLE",
            "service": "gatekeeper",
            "error": "Connection timed out",
            "port": port,
        }
    except Exception as e:
        return {
            "status": "UNAVAILABLE",
            "service": "gatekeeper",
            "error": f"Unexpected probe error: {e}",
            "port": port,
        }


def sensor_readiness(gatekeeper_host):
    """Only check the fixed internal Compose service. No authentication or SSH requests."""
    import socket
    if gatekeeper_host != "gatekeeper" or os.environ.get("DASHBOARD_COMPOSE_INTERNAL") != "1":
        return "NOT CHECKED"
    try:
        with socket.create_connection(("sensor", 2222), timeout=1) as sock:
            prefix = b""
            while len(prefix) < 8:
                chunk = sock.recv(8 - len(prefix))
                if not chunk:
                    break
                prefix += chunk
            return "READY" if prefix == b"SSH-2.0-" else "UNAVAILABLE"
    except OSError:
        return "UNAVAILABLE"


def api_response(server, path, *, include_summary=False):
    """One wire representation for HTTP and offline fixture generation."""
    if path in ("/api/gatekeeper/health", "/api/health/gatekeeper"):
        health = probe_gatekeeper_health(server.gatekeeper_host, server.gatekeeper_port)
        health["sensor_status"] = sensor_readiness(server.gatekeeper_host)
        health["metadata"] = evidence.labels("gatekeeper /health", "LAB", "done" if health["status"] == "ONLINE" else "INCONCLUSIVE")
        return 200, health
    if path in ("/api/ai-intelligence", "/api/ai_intelligence"):
        payload = server.get_ai_intelligence_data()
        payload["metadata"] = evidence.labels(
            "decision_explanations",
            payload.get("source", "UNKNOWN"),
            "done" if payload.get("status") == "ok" else "NOT RUN",
            payload.get("policy_profile", "UNKNOWN"),
        )
        return 200, payload
    if path.startswith("/api/evidence/") or path == "/api/progress":
        return evidence.response(path)
    if path == "/api/decisions/summary" or path.startswith("/api/session/"):
        return decision_views.decision_response(server, path)
    name = path.removeprefix("/api/")
    if name not in LEGACY:
        return 404, {**evidence.labels(), "data": None, "empty": "Unknown endpoint"}
    getter = getattr(server, f"get_{name}_data")
    if name == "sessions" and include_summary:
        payload = getter(public=True, include_summary=True)
    else:
        payload = getter(public=True) if name in ("sessions", "decisions") else evidence.clean(getter())
    rows = payload.get("decisions", []) if name == "decisions" else [
        r for session in payload.get("sessions", []) for r in session["decisions"]]
    scope = payload.get("source")
    status = "exploratory" if payload.get("status") == "ok" else "NOT RUN"
    if name in ("sessions", "decisions"):
        status = "done" if rows else "NOT RUN"
    payload["metadata"] = evidence.labels(LEGACY[name], scope if scope in VALID_PROVENANCES else "UNKNOWN",
                                          status, decision_views.common(rows, "policy_profile"))
    return 200, payload


# Static files are explicit. Sequence names must match the complete raw path.
_STORY_FRAME = re.compile(r"/landing/assets/seq(?:-m)?/[0-9]{4}\.webp")
_STORY_ROOT = Path(__file__).resolve().parents[1] / "landing"
_STORY_FILES = {
    **{f"/landing/assets/dashboard/{name}.webp": (f"assets/dashboard/{name}.webp", "image/webp")
       for name in ("server", "mission", "session", "visitors", "deception")},
    "/landing/": ("index.html", "text/html; charset=utf-8"),
    "/landing/style.css": ("style.css", "text/css; charset=utf-8"),
    "/landing/main.js": ("main.js", "text/javascript"),
    "/landing/assets/manrope.woff2": ("assets/manrope.woff2", "font/woff2"),
    **{f"/landing/assets/{name}": (f"assets/{name}", "text/javascript") for name in (
        "gsap.min.js", "ScrollTrigger.min.js", "SplitText.min.js",
        "DrawSVGPlugin.min.js", "lenis.min.js", "scene.bundle.js",
    )},
}
_UI_ROOT = Path(__file__).resolve().parents[1] / "ui" / "dist"
_UI_FILES = {
    "/ui/pillnav.bundle.js": ("pillnav.bundle.js", "text/javascript; charset=utf-8"),
    "/ui/pillnav.bundle.css": ("pillnav.bundle.css", "text/css; charset=utf-8"),
}


def make_dashboard_handler(server_instance: DashboardServer):
    """Factory creating an HTTP request handler bound to the DashboardServer."""

    class DashboardHandler(http.server.BaseHTTPRequestHandler):
        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # Navigating away can cancel a pending poll or asset transfer.
                self.close_connection = True

        def end_headers(self):
            cache = "public, max-age=3600" if getattr(self, "_served_frame", False) else "no-store"
            self.send_header("Cache-Control", cache)
            self._served_frame = False
            super().end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            raw_path = self.path.partition("?")[0]
            if _STORY_FRAME.fullmatch(raw_path):
                assets = _STORY_ROOT / "assets"
                frame = assets / raw_path.removeprefix("/landing/assets/")
                try:
                    if not frame.resolve().is_relative_to(assets.resolve()) or not frame.is_file():
                        raise FileNotFoundError
                    body = frame.read_bytes()
                except (OSError, RuntimeError):
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/webp")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self._served_frame = True
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/landing":
                self.send_response(302)
                self.send_header("Location", "/landing/")
                self.end_headers()
                return

            if path in _STORY_FILES:
                filename, mime = _STORY_FILES[path]
                try:
                    body = (_STORY_ROOT / filename).read_bytes()
                except OSError:
                    self.send_error(404)
                    return
                if filename == "index.html":
                    # Keep the offline default, but follow the serving dashboard's host and port.
                    body = body.replace(b'href="http://127.0.0.1:8080"', b'href="/"')
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return

            if path in _UI_FILES:
                filename, mime = _UI_FILES[path]
                try:
                    target = _UI_ROOT / filename
                    if not target.resolve().is_relative_to(_UI_ROOT.resolve()) or not target.is_file():
                        raise FileNotFoundError
                    body = target.read_bytes()
                except (OSError, RuntimeError):
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/static/two-realities/"):
                rel_path = path.removeprefix("/static/two-realities/")
                if not rel_path or rel_path.endswith("/"):
                    self.send_response(404)
                    self.end_headers()
                    return
                target = _TWO_REALITIES_ROOT / rel_path
                mime = _TWO_REALITIES_TYPES.get(target.suffix.lower())
                try:
                    if not mime or not target.resolve().is_relative_to(_TWO_REALITIES_ROOT.resolve()) or not target.is_file():
                        raise FileNotFoundError
                    body = target.read_bytes()
                except (OSError, RuntimeError):
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/api/hybrid/plots/"):
                plot_name = path.removeprefix("/api/hybrid/plots/")
                if plot_name not in _HYBRID_PLOTS:
                    self.send_response(404)
                    self.end_headers()
                    return
                plot_file = _HYBRID_PLOTS_ROOT / plot_name
                try:
                    if not plot_file.resolve().is_relative_to(_HYBRID_PLOTS_ROOT.resolve()) or not plot_file.is_file():
                        raise FileNotFoundError
                    body = plot_file.read_bytes()
                except (OSError, RuntimeError):
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/api/"):
                include_summary = path == "/api/sessions" and "summary" in parse_qs(parsed.query).get("include", [])
                code, data = api_response(server_instance, path, include_summary=include_summary)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode("utf-8"))
                return

            if path == "/mission":
                html = server_instance.render_live_html()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html.encode("utf-8"))

            elif path in PAGE_TITLES:
                template = Path(__file__).with_name("templates") / "page_shell.html"
                html = template.read_text(encoding="utf-8-sig").replace("{{title}}", PAGE_TITLES[path])
                html = navigation(html, path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html.encode("utf8"))
            elif path in ("/", "/index.html", "/research"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(server_instance.render_index_html().encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not Found")

        def log_message(self, format: str, *args: Any) -> None:
            # Silence default stderr request logging
            pass

    return DashboardHandler


def warn_if_unsalted():
    """Explain the default visitor mask before serving requests."""
    if not os.environ.get("DASHBOARD_MASKING_SALT"):
        print("Visitor masks are unsalted hashes; set DASHBOARD_MASKING_SALT for any demo that shows visitor ids.", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Schrödinger's Server Dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Host interface")
    parser.add_argument("--port", type=int, default=8080, help="Listen port")
    parser.add_argument("--mode", default="LAB", choices=["LAB", "LIVE", "SYNTHETIC", "UNKNOWN"], help="Operational mode")
    parser.add_argument("--db", default="gatekeeper/gatekeeper.db", help="Path to SQLite decision DB (default: gatekeeper/gatekeeper.db)")
    parser.add_argument("--gatekeeper-host", default="127.0.0.1", choices=("localhost", "127.0.0.1", "gatekeeper"))
    parser.add_argument("--gatekeeper-port", default=15000, type=int)
    args = parser.parse_args()
    if not 1 <= args.gatekeeper_port <= 65535:
        parser.error("gatekeeper port outside TCP range")

    warn_if_unsalted()
    dash = DashboardServer(db_path=args.db, host=args.host, port=args.port, mode=args.mode, gatekeeper_host=args.gatekeeper_host, gatekeeper_port=args.gatekeeper_port)
    print(f"Starting Schrödinger's Server dashboard on http://{args.host}:{args.port} [DB: {args.db}]")
    try:
        dash.start()
    except KeyboardInterrupt:
        dash.stop()

