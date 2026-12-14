"""Automated evaluation pipeline for the AI-Driven Hybrid Decision Engine.

Compares DEFAULT, RULE_ONLY, ML_ONLY, and HYBRID across:
  Track A: Offline operational replay (>=100 synthetic sessions on isolated SQLite DBs)
           measuring S2 vs S3 budget usage, latency (avg/p50/p95/p99), timeouts,
           fallbacks, tier distributions, and read-only counterfactual ML influence.
  Track B: Held-out historical S3 dataset (results/exp0/test.parquet when present)
           with pre-registered budgets (1%, 5%, 10%, 20%), R0 random, constant-score,
           and shuffled-label controls, plus explicit NOT RUN marking when unavailable.

Generates JSON outputs, EVALUATION_REPORT.md, and matplotlib research plots in results/hybrid/.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from analysis.baseline_diagnosis import generate_synthetic_sessions, run_baseline_diagnosis
from analysis.exp0_permutation_null import permute
from analysis.exp0_rules import (
    PurePythonLogisticRegression,
    evaluate_escalation_budgets,
    pr_auc_score,
    score_r0_random,
)
from analysis.exp0_train import filter_prefix_determined_exclusions
from analysis.ml_influence import measure_counterfactual_influence
from gatekeeper.decision_api import DecisionEngine
from gatekeeper.decision_modes import (
    DECISION_MODE_DEFAULT,
    DECISION_MODE_HYBRID,
    DECISION_MODE_ML_ONLY,
    DECISION_MODE_RULE_ONLY,
)
from gatekeeper.feature_extractor import SessionFeatureExtractor
from gatekeeper.features import STAGE_ALLOWED_FEATURES, stage_vector
from gatekeeper.hybrid_engine import inspect_v4_shadow_compatibility

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "results" / "hybrid"
DEFAULT_TEST_PARQUET = PROJECT_ROOT / "results" / "exp0" / "test.parquet"
DEFAULT_MODEL_PATH = PROJECT_ROOT / "models" / "model_s3.json"
SENSOR_DEADLINE_MS = 200.0
ALL_MODES = (
    DECISION_MODE_DEFAULT,
    DECISION_MODE_RULE_ONLY,
    DECISION_MODE_ML_ONLY,
    DECISION_MODE_HYBRID,
)


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))
    return float(sorted_vals[idx])


def _run_operational_mode(
    mode: str,
    sessions: list[dict[str, Any]],
    db_path: Path,
) -> dict[str, Any]:
    engine = DecisionEngine(db_path=db_path, decision_mode=mode, salt=b"eval-hybrid-salt")
    upgrades_by_stage = {"S1": 0, "S2": 0, "S3": 0, "S4": 0, "S5": 0}
    ml_recommendations = 0
    budget_blocked = 0
    returning_obligations = 0
    fallback_count = 0
    timeout_count = 0
    latencies: list[float] = []
    final_tiers: dict[str, str] = {}
    s3_cf_records: list[dict[str, Any]] = []

    for spec in sessions:
        sid = spec["session_id"]
        ip = spec["source_ip"]
        extractor = SessionFeatureExtractor()
        current_tier = "T1"
        cmd_idx = 0
        s5_boundary = 3 if mode == DECISION_MODE_HYBRID else 2

        for ev in spec["events"]:
            extractor.ingest_event(ev)
            eid = ev["eventid"]
            stage: str | None = None
            extra: dict[str, Any] = {}
            if eid == "cowrie.client.kex":
                stage = "S1"
            elif eid == "cowrie.login.success":
                stage = "S2"
            elif eid == "cowrie.session.params":
                stage = "S3"
            elif eid == "cowrie.command.input":
                cmd_idx += 1
                if cmd_idx == 1:
                    stage = "S4"
                elif cmd_idx == s5_boundary:
                    stage = "S5"
                elif s5_boundary == 2 and cmd_idx > 2:
                    stage = "S5"
                extra = {"session_command_count": min(cmd_idx, 3) if mode == DECISION_MODE_HYBRID else cmd_idx}

            if stage is None:
                continue

            feats = {**extractor.extract_stage_features(stage), **extra}
            visitor_before = engine.memory.get_visitor(ip)
            pre_tier_before = current_tier
            if stage == "S3":
                s3_cf_records.append({
                    "session_id": sid,
                    "source_ip": ip,
                    "stage": "S3",
                    "current_tier": pre_tier_before,
                    "features": dict(feats),
                    "visitor_profile": dict(visitor_before),
                })

            res = engine.decide(
                session_id=sid,
                source_ip=ip,
                stage=stage,
                features=feats,
                current_tier=current_tier,
                provenance="SYNTHETIC",
            )
            lat = float(res["latency_ms"])
            latencies.append(lat)
            if lat > SENSOR_DEADLINE_MS:
                timeout_count += 1
            if res.get("fallback_used"):
                fallback_count += 1
            if res.get("score_source") == "ml_model_s3" and res["score"] >= res["threshold_applied"]:
                ml_recommendations += 1
            if (res.get("budget") or {}).get("blocked"):
                budget_blocked += 1

            new_tier = res["tier"]
            if pre_tier_before == "T1" and new_tier == "T2":
                if stage == "S1" and (visitor_before or {}).get("highest_tier_served") == "T2":
                    returning_obligations += 1
                else:
                    upgrades_by_stage[stage] += 1
            current_tier = new_tier

        final_tiers[sid] = current_tier
        engine.record_session(source_ip=ip, tier_served=current_tier, value_label=0)

    # Read-only counterfactual ML influence on S3 decisions encountered in this mode.
    max_slots = int(len(sessions) * engine.policy.max_escalation_fraction)
    discretionary_used = sum(upgrades_by_stage.values())
    cf = measure_counterfactual_influence(
        engine=engine,
        records=s3_cf_records,
        budget_available_slots=max(0, max_slots - discretionary_used),
        ml_mode=DECISION_MODE_HYBRID if mode != DECISION_MODE_RULE_ONLY else DECISION_MODE_RULE_ONLY,
        fallback_mode=DECISION_MODE_RULE_ONLY,
    )
    if mode == DECISION_MODE_RULE_ONLY:
        cf["ml_triggered_upgrades"] = 0
        cf["final_tier_changes"] = 0
        cf["final_admitted_tier_influence_rate_pct"] = 0.0
        cf["ml_influence_rate_pct"] = 0.0

    sorted_lat = sorted(latencies)
    t1_count = sum(1 for t in final_tiers.values() if t == "T1")
    t2_count = sum(1 for t in final_tiers.values() if t == "T2")
    n_sess = len(sessions)

    return {
        "mode": mode,
        "provenance": "SYNTHETIC",
        "total_unique_sessions": n_sess,
        "total_decisions": len(latencies),
        "available_discretionary_slots": max_slots,
        "actual_budget_utilization_pct": round((discretionary_used / n_sess) * 100.0, 4),
        "discretionary_upgrades": discretionary_used,
        "returning_visitor_obligations": returning_obligations,
        "upgrades_by_stage": upgrades_by_stage,
        "ml_recommendations": ml_recommendations,
        "budget_blocked_recommendations": budget_blocked,
        "tier_distribution": {"T1": t1_count, "T2": t2_count, "T3": 0},
        "latency_ms": {
            "average": round(sum(latencies) / max(1, len(latencies)), 4),
            "p50": round(_percentile(sorted_lat, 0.50), 4),
            "p95": round(_percentile(sorted_lat, 0.95), 4),
            "p99": round(_percentile(sorted_lat, 0.99), 4),
            "max": round(sorted_lat[-1], 4) if sorted_lat else 0.0,
        },
        "timeout_count": timeout_count,
        "fallback_count": fallback_count,
        "ml_influence": cf,
    }


def _binary_threshold_metrics(scores: list[float], labels: list[int], threshold: float) -> dict[str, Any]:
    tp = fp = fn = tn = 0
    for s, y in zip(scores, labels):
        pred = 1 if s >= threshold else 0
        if pred == 1 and y == 1:
            tp += 1
        elif pred == 1 and y == 0:
            fp += 1
        elif pred == 0 and y == 1:
            fn += 1
        else:
            tn += 1
    n = len(labels)
    acc = (tp + tn) / n if n else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2.0 * prec * rec) / (prec + rec) if (prec + rec) else 0.0
    return {
        "threshold": threshold,
        "accuracy": round(acc, 6),
        "precision": round(prec, 6),
        "recall": round(rec, 6),
        "f1_score": round(f1, 6),
        "selected_sessions": tp + fp,
        "budget_utilization": round((tp + fp) / n, 6) if n else 0.0,
        "confusion_matrix": {"TP": tp, "FP": fp, "FN": fn, "TN": tn},
    }


def _precision_recall_curve_points(scores: list[float], labels: list[int], max_points: int = 80) -> list[dict[str, float]]:
    total_pos = sum(labels)
    if total_pos == 0:
        return [{"recall": 0.0, "precision": 1.0}]
    bins = defaultdict(lambda: [0, 0])
    for s, y in zip(scores, labels):
        bins[s][0] += 1
        bins[s][1] += y
    pts: list[dict[str, float]] = []
    cum_total = 0
    cum_tp = 0
    for s in sorted(bins.keys(), reverse=True):
        c, p = bins[s]
        cum_total += c
        cum_tp += p
        pts.append({
            "recall": round(cum_tp / total_pos, 6),
            "precision": round(cum_tp / cum_total, 6),
        })
    if len(pts) <= max_points:
        return pts
    step = len(pts) / max_points
    sampled = [pts[int(i * step)] for i in range(max_points - 1)]
    sampled.append(pts[-1])
    return sampled


def _evaluate_heldout_parquet(test_parquet: Path, model_path: Path) -> dict[str, Any]:
    if not test_parquet.is_file() or not model_path.is_file():
        return {
            "status": "NOT RUN",
            "reason": f"Required artifact unavailable ({test_parquet} or {model_path}).",
        }

    model, meta = PurePythonLogisticRegression.load_json(model_path)
    threshold_ml = float(meta["threshold_10pct_budget"])

    with duckdb.connect() as db:
        cur = db.execute(
            "SELECT * FROM read_parquet(?) WHERE cnt_login_success > 0 OR has_pty OR cnt_command_input > 0",
            [str(test_parquet)],
        )
        keys = [desc[0] for desc in cur.description]
        raw_rows = [dict(zip(keys, row)) for row in cur.fetchall()]

    test_rows, reached_stats = filter_prefix_determined_exclusions(raw_rows, "S3")
    labels = [int(r["v_full"]) for r in test_rows]
    n = len(labels)
    n_pos = sum(labels)
    base_rate = n_pos / n if n else 0.0

    # Vectorized exact LR inference matching model_s3.json normalization and clipping [-20, 20].
    cols = STAGE_ALLOWED_FEATURES["S3"]
    x_mat = np.array([[float(r.get(c, 0) or 0) for c in cols] for r in test_rows], dtype=np.float64)
    mins = np.array(model.mins, dtype=np.float64)
    ranges = np.array(model.ranges, dtype=np.float64)
    weights = np.array(model.weights, dtype=np.float64)
    x_norm = (x_mat - mins) / ranges
    z = np.clip(float(model.bias) + x_norm @ weights, -20.0, 20.0)
    ml_scores = (1.0 / (1.0 + np.exp(-z))).tolist()

    rule_scores = [
        0.80 if bool(r.get("has_pty")) or float(r.get("cnt_client_size", 0) or 0) > 0
        else (0.35 if float(r.get("cnt_login_failed", 0) or 0) > 0 else 0.1151)
        for r in test_rows
    ]
    # In DEFAULT mode, R1_login_success scores 0.70 >= 0.70 at S2 before S3 is reached.
    default_scores = [
        0.70 if float(r.get("cnt_login_success", 0) or 0) > 0
        else rs
        for r, rs in zip(test_rows, rule_scores)
    ]
    r0_scores = score_r0_random(n, seed=42)
    const_scores = [0.5] * n
    shuffled_labels = permute(labels, seed=42)

    budgets = [0.01, 0.05, 0.10, 0.20]
    scorers = {
        "HYBRID": (ml_scores, labels, threshold_ml),
        "ML_ONLY": (ml_scores, labels, threshold_ml),
        "RULE_ONLY": (rule_scores, labels, 0.65),
        "DEFAULT": (default_scores, labels, 0.70),
        "R0_random": (r0_scores, labels, 0.90),
        "ConstantScoreControl": (const_scores, labels, 0.50),
        "ShuffledLabelControl": (ml_scores, shuffled_labels, threshold_ml),
    }

    methods_out: dict[str, Any] = {}
    pr_curves: dict[str, list[dict[str, float]]] = {}
    for name, (sc, lbls, op_th) in scorers.items():
        eval_b = evaluate_escalation_budgets(sc, lbls, budgets=budgets)
        op_metrics = _binary_threshold_metrics(sc, lbls, op_th)
        methods_out[name] = {
            "pr_auc": eval_b["pr_auc"],
            "budgets": eval_b["budgets"],
            "operating_threshold_metrics": op_metrics,
        }
        if name in ("HYBRID", "RULE_ONLY", "DEFAULT", "R0_random"):
            pr_curves[name] = _precision_recall_curve_points(sc, lbls)

    # Read-only counterfactual ML influence summary on held-out S3 test set (10% budget)
    budget_10 = math.ceil(0.10 * n)
    # Sort indices by descending score to reflect real 10% admission boundary
    ml_selected_idx = set(sorted(range(n), key=lambda i: ml_scores[i], reverse=True)[:budget_10])
    rule_selected_idx = set(sorted(range(n), key=lambda i: rule_scores[i], reverse=True)[:budget_10])
    rec_diverged = sum(
        1 for i in range(n)
        if (ml_scores[i] >= threshold_ml) != (rule_scores[i] >= 0.65)
    )
    tier_diverged = len(ml_selected_idx ^ rule_selected_idx)
    add_pos = sum(1 for i in (ml_selected_idx - rule_selected_idx) if labels[i] == 1)
    missed_pos = sum(1 for i in (rule_selected_idx - ml_selected_idx) if labels[i] == 1)

    return {
        "status": "COMPLETE_RETROSPECTIVE_PARQUET",
        "provenance": "RECORDED_HISTORICAL_TEST",
        "caveat": (
            "Held-out S3 counters (results/exp0/test.parquet) are whole-session aggregates "
            "including cnt_session_params and cnt_client_size; see Sprint 5/11 leakage findings."
        ),
        "total_sessions": n,
        "total_positives": n_pos,
        "base_rate": round(base_rate, 6),
        "reach_stats": reached_stats,
        "methods": methods_out,
        "pr_curves": pr_curves,
        "heldout_counterfactual_10pct": {
            "eligible_s3_sessions": n,
            "budget_10pct_slots": budget_10,
            "recommendation_divergences": rec_diverged,
            "recommendation_influence_rate_pct": round(rec_diverged / n * 100.0, 4) if n else 0.0,
            "budget_selection_divergences": tier_diverged,
            "final_admitted_tier_influence_rate_pct": round(tier_diverged / n * 100.0, 4) if n else 0.0,
            "additional_valuable_sessions_identified_vs_rule": add_pos,
            "valuable_sessions_missed_vs_rule": missed_pos,
        },
    }


def _generate_plots(
    out_dir: Path,
    op_modes: dict[str, Any],
    heldout: dict[str, Any],
) -> list[str]:
    plt.style.use("dark_background")
    generated: list[str] = []
    modes_order = list(ALL_MODES)
    colors = {
        "DEFAULT": "#94a3b8",
        "RULE_ONLY": "#fbbf24",
        "ML_ONLY": "#38bdf8",
        "HYBRID": "#34d399",
        "R0_random": "#64748b",
    }

    # 1. Decision latency comparison
    fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=180)
    x = np.arange(len(modes_order))
    p50s = [op_modes[m]["latency_ms"]["p50"] for m in modes_order]
    p95s = [op_modes[m]["latency_ms"]["p95"] for m in modes_order]
    p99s = [op_modes[m]["latency_ms"]["p99"] for m in modes_order]
    w = 0.25
    ax.bar(x - w, p50s, width=w, label="p50", color="#38bdf8")
    ax.bar(x, p95s, width=w, label="p95", color="#fbbf24")
    ax.bar(x + w, p99s, width=w, label="p99", color="#f43f5e")
    ax.set_xticks(x)
    ax.set_xticklabels(modes_order)
    ax.set_ylabel("Compute Latency (ms)")
    ax.set_title("Decision Engine Compute Latency by Mode (Synthetic Replay)")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    plt.tight_layout()
    fig.savefig(out_dir / "latency_comparison.png", dpi=180)
    plt.close(fig)
    generated.append("latency_comparison.png")

    # 2. Tier distribution & stage upgrade provenance
    fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=180)
    s2_vals = [op_modes[m]["upgrades_by_stage"]["S2"] for m in modes_order]
    s3_vals = [op_modes[m]["upgrades_by_stage"]["S3"] for m in modes_order]
    s45_vals = [op_modes[m]["upgrades_by_stage"]["S4"] + op_modes[m]["upgrades_by_stage"]["S5"] for m in modes_order]
    ret_vals = [op_modes[m]["returning_visitor_obligations"] for m in modes_order]
    ax.bar(modes_order, s2_vals, label="S2 (Auth)", color="#f59e0b")
    ax.bar(modes_order, s3_vals, bottom=s2_vals, label="S3 (ML Setup)", color="#34d399")
    b3 = np.array(s2_vals) + np.array(s3_vals)
    ax.bar(modes_order, s45_vals, bottom=b3, label="S4/S5 (Commands)", color="#38bdf8")
    b4 = b3 + np.array(s45_vals)
    ax.bar(modes_order, ret_vals, bottom=b4, label="Visitor Memory Floor", color="#c084fc")
    ax.set_ylabel("Escalated T2 Sessions")
    ax.set_title("T2 Escalation Stage Allocation Across Modes (10% Budget)")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    plt.tight_layout()
    fig.savefig(out_dir / "tier_distribution.png", dpi=180)
    plt.close(fig)
    generated.append("tier_distribution.png")

    # 3. ML influence comparison
    fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=180)
    rec_rates = [op_modes[m]["ml_influence"]["recommendation_influence_rate_pct"] if m != "RULE_ONLY" else 0.0 for m in modes_order]
    tier_rates = [op_modes[m]["ml_influence"]["final_admitted_tier_influence_rate_pct"] if m != "RULE_ONLY" else 0.0 for m in modes_order]
    ax.bar(x - 0.18, rec_rates, width=0.35, label="Recommendation Divergence (%)", color="#38bdf8")
    ax.bar(x + 0.18, tier_rates, width=0.35, label="Final Admitted Tier Changed (%)", color="#34d399")
    ax.set_xticks(x)
    ax.set_xticklabels(modes_order)
    ax.set_ylabel("ML Influence Rate (%)")
    ax.set_title("Paired Counterfactual ML Influence Across Modes")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    plt.tight_layout()
    fig.savefig(out_dir / "ml_influence_comparison.png", dpi=180)
    plt.close(fig)
    generated.append("ml_influence_comparison.png")

    # 4-6. Historical held-out evaluation charts (or honest NOT RUN notice panels if absent)
    if heldout.get("status") == "COMPLETE_RETROSPECTIVE_PARQUET":
        methods = heldout["methods"]
        comp_names = ["HYBRID", "ML_ONLY", "RULE_ONLY", "DEFAULT", "R0_random"]

        # 4. Model comparison (PR-AUC & Recall@10%)
        fig, ax = plt.subplots(figsize=(8.0, 4.2), dpi=180)
        cx = np.arange(len(comp_names))
        pr_aucs = [methods[m]["pr_auc"] for m in comp_names]
        rec10 = [methods[m]["budgets"]["10%"]["recall"] for m in comp_names]
        ax.bar(cx - 0.18, pr_aucs, width=0.35, label="PR-AUC", color="#38bdf8")
        ax.bar(cx + 0.18, rec10, width=0.35, label="Recall@10%", color="#34d399")
        ax.set_xticks(cx)
        ax.set_xticklabels(comp_names)
        ax.set_ylabel("Score")
        ax.set_title(f"Held-Out S3 Model Comparison (N={heldout['total_sessions']:,})")
        ax.grid(axis="y", alpha=0.25)
        ax.legend()
        plt.tight_layout()
        fig.savefig(out_dir / "model_comparison.png", dpi=180)
        plt.close(fig)
        generated.append("model_comparison.png")

        # 5. Precision-Recall curve
        fig, ax = plt.subplots(figsize=(7.5, 4.5), dpi=180)
        for m in ("HYBRID", "RULE_ONLY", "DEFAULT", "R0_random"):
            pts = heldout["pr_curves"][m]
            ax.plot([p["recall"] for p in pts], [p["precision"] for p in pts], label=f"{m} (PR-AUC={methods[m]['pr_auc']:.3f})", color=colors[m], linewidth=2.0)
        ax.axhline(heldout["base_rate"], color="#64748b", linestyle=":", label=f"Base rate={heldout['base_rate']:.3f}")
        ax.set_xlabel("Recall")
        ax.set_ylabel("Precision")
        ax.set_xlim(0.0, 1.02)
        ax.set_ylim(0.0, 1.02)
        ax.set_title("Held-Out S3 Precision-Recall Curves")
        ax.grid(alpha=0.25)
        ax.legend()
        plt.tight_layout()
        fig.savefig(out_dir / "precision_recall_curve.png", dpi=180)
        plt.close(fig)
        generated.append("precision_recall_curve.png")

        # 6. Budget vs Recall
        fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=180)
        b_labels = ["1%", "5%", "10%", "20%"]
        b_vals = [1, 5, 10, 20]
        for m in ("HYBRID", "RULE_ONLY", "DEFAULT", "R0_random"):
            ys = [methods[m]["budgets"][b]["recall"] for b in b_labels]
            ax.plot(b_vals, ys, marker="o", label=m, color=colors[m], linewidth=2.0)
        ax.set_xticks(b_vals)
        ax.set_xticklabels(b_labels)
        ax.set_xlabel("Escalation Budget")
        ax.set_ylabel("Recall")
        ax.set_title("Escalation Budget vs Recall (Held-Out S3)")
        ax.grid(alpha=0.25)
        ax.legend()
        plt.tight_layout()
        fig.savefig(out_dir / "budget_vs_recall.png", dpi=180)
        plt.close(fig)
        generated.append("budget_vs_recall.png")
    else:
        for fname, title in (
            ("model_comparison.png", "Held-Out Model Comparison: NOT RUN"),
            ("precision_recall_curve.png", "Held-Out Precision-Recall Curve: NOT RUN"),
            ("budget_vs_recall.png", "Held-Out Budget vs Recall: NOT RUN"),
        ):
            fig, ax = plt.subplots(figsize=(7.0, 3.5), dpi=150)
            ax.text(0.5, 0.5, f"{title}\n(Held-out test dataset not evaluated in this run)", ha="center", va="center", color="#fbbf24", fontsize=11)
            ax.set_axis_off()
            plt.tight_layout()
            fig.savefig(out_dir / fname, dpi=150)
            plt.close(fig)
            generated.append(fname)

    return generated


def _build_report_markdown(
    baseline: dict[str, Any],
    comparison: dict[str, Any],
    heldout: dict[str, Any],
    v4_compat: dict[str, Any],
) -> str:
    op = comparison["operational_replay"]["modes"]
    lines = [
        "# Hybrid Decision Engine Evaluation Report",
        "",
        f"Generated: `{comparison['generated_at_utc']}`",
        "",
        "## 1. Baseline Diagnosis (Unmodified DEFAULT Mode)",
        "",
        f"- Synthetic auth+setup sessions: `{baseline['total_unique_sessions']}`",
        f"- 10% discretionary upgrade slots: `{baseline['total_available_upgrade_slots']}`",
        f"- Discretionary upgrades triggered at S2: `{baseline['upgrades_triggered_at_s2']}`",
        f"- Discretionary upgrades triggered at S3 ML: `{baseline['upgrades_triggered_at_s3']}`",
        f"- Returning visitor memory obligations: `{baseline['returning_visitor_obligations']}`",
        f"- ML recommendations blocked/superseded: `{baseline['ml_recommendations']}` S3 ML recs, `{baseline['budget_blocked_recommendations']}` stage budget blocks",
        "",
        "## 2. Operational Replay Mode Comparison (SYNTHETIC, Temp SQLite DBs)",
        "",
        "> Caveat: Synthetic replay measures operational budget allocation, stage transition timing, counterfactual divergence, and compute latency; it does not establish real-world predictive accuracy.",
        "",
        "| Mode | S2 Upgrades | S3 ML Upgrades | S4/S5 Upgrades | Memory Floor | Budget Util (%) | ML Tier Influence (%) | p50 (ms) | p95 (ms) | p99 (ms) | Fallbacks |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode in ALL_MODES:
        m = op[mode]
        up = m["upgrades_by_stage"]
        lat = m["latency_ms"]
        inf = m["ml_influence"]
        lines.append(
            f"| `{mode}` | {up['S2']} | {up['S3']} | {up['S4'] + up['S5']} | {m['returning_visitor_obligations']} | "
            f"{m['actual_budget_utilization_pct']:.2f}% | {inf['final_admitted_tier_influence_rate_pct']:.2f}% | "
            f"{lat['p50']:.3f} | {lat['p95']:.3f} | {lat['p99']:.3f} | {m['fallback_count']} |"
        )

    lines.extend(["", "## 3. Held-Out Historical S3 Evaluation", ""])
    if heldout.get("status") == "COMPLETE_RETROSPECTIVE_PARQUET":
        lines.extend([
            f"- Source: `results/exp0/test.parquet` (`N={heldout['total_sessions']:,}`, positives=`{heldout['total_positives']:,}`, base rate=`{heldout['base_rate']:.4%}`)",
            f"- Caveat: {heldout['caveat']}",
            "",
            "| Method / Control | PR-AUC | Recall@1% | Recall@5% | Recall@10% | Precision@10% | Recall@20% | F1@Threshold |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for name in ("HYBRID", "ML_ONLY", "RULE_ONLY", "DEFAULT", "R0_random", "ConstantScoreControl", "ShuffledLabelControl"):
            mm = heldout["methods"][name]
            b = mm["budgets"]
            opm = mm["operating_threshold_metrics"]
            lines.append(
                f"| `{name}` | {mm['pr_auc']:.4f} | {b['1%']['recall']:.4f} | {b['5%']['recall']:.4f} | "
                f"{b['10%']['recall']:.4f} | {b['10%']['precision']:.4f} | {b['20%']['recall']:.4f} | {opm['f1_score']:.4f} |"
            )
    else:
        lines.append(f"- Status: **NOT RUN** ({heldout.get('reason', 'dataset unavailable')})")

    lines.extend([
        "",
        "## 4. Prospective Pre-Command Event-Prefix Boundary Verification",
        "",
        f"- Status: **{comparison['event_prefix_live_boundary']['status']}** — {comparison['event_prefix_live_boundary']['reason']}",
        "",
        "## 5. `exp-1` V4 Shadow Compatibility Assessment",
        "",
        f"- Live compatible: `{v4_compat['compatible_live']}` (shadow-only analysis)",
        f"- Notes: {v4_compat['notes']}",
        "",
    ])
    return "\n".join(lines)


def run_hybrid_evaluation(
    *,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    n_synthetic_sessions: int = 120,
    include_heldout_parquet: bool = True,
    test_parquet_path: Path = DEFAULT_TEST_PARQUET,
    model_path: Path = DEFAULT_MODEL_PATH,
) -> dict[str, Any]:
    """Run complete offline + optional held-out hybrid evaluation and write artifacts."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).isoformat()

    baseline = run_baseline_diagnosis(n_sessions=n_synthetic_sessions)
    (out / "baseline.json").write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")

    sessions = generate_synthetic_sessions(n_sessions=n_synthetic_sessions)
    op_modes: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for mode in ALL_MODES:
            op_modes[mode] = _run_operational_mode(mode, sessions, Path(tmp) / f"{mode.lower()}.db")

    heldout = (
        _evaluate_heldout_parquet(test_parquet_path, model_path)
        if include_heldout_parquet
        else {"status": "NOT RUN", "reason": "Skipped by invocation option."}
    )
    v4_compat = inspect_v4_shadow_compatibility()

    event_prefix_status = {
        "status": "NOT RUN",
        "reason": (
            "EXPERIMENT1.md documents that historical event-prefix S3 lacks verified boundary logs; "
            "live prospective S3 collection requires deployment collection runs."
        ),
    }

    comparison = {
        "generated_at_utc": generated_at,
        "operational_replay": {
            "provenance": "SYNTHETIC",
            "n_sessions": n_synthetic_sessions,
            "modes": op_modes,
        },
        "heldout_historical": heldout,
        "event_prefix_live_boundary": event_prefix_status,
        "v4_shadow_compatibility": v4_compat,
    }
    (out / "policy_comparison.json").write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")

    ml_influence_payload = {
        "generated_at_utc": generated_at,
        "operational_replay_by_mode": {m: op_modes[m]["ml_influence"] for m in ALL_MODES},
        "heldout_historical_10pct": heldout.get("heldout_counterfactual_10pct") if heldout.get("status") == "COMPLETE_RETROSPECTIVE_PARQUET" else {"status": "NOT RUN"},
    }
    (out / "ml_influence.json").write_text(json.dumps(ml_influence_payload, indent=2) + "\n", encoding="utf-8")

    latency_payload = {
        "generated_at_utc": generated_at,
        "sensor_deadline_ms": SENSOR_DEADLINE_MS,
        "modes": {
            m: {
                **op_modes[m]["latency_ms"],
                "timeout_count": op_modes[m]["timeout_count"],
                "fallback_count": op_modes[m]["fallback_count"],
                "total_decisions": op_modes[m]["total_decisions"],
            }
            for m in ALL_MODES
        },
    }
    (out / "latency.json").write_text(json.dumps(latency_payload, indent=2) + "\n", encoding="utf-8")

    confusion_payload = {
        "generated_at_utc": generated_at,
        "status": heldout.get("status"),
        "base_rate": heldout.get("base_rate"),
        "methods": {
            name: {
                "operating_threshold": details["operating_threshold_metrics"],
                "budget_10pct_confusion_matrix": details["budgets"]["10%"]["confusion_matrix"],
                "budgets": details["budgets"],
            }
            for name, details in heldout.get("methods", {}).items()
        } if heldout.get("status") == "COMPLETE_RETROSPECTIVE_PARQUET" else {},
    }
    (out / "confusion_matrix.json").write_text(json.dumps(confusion_payload, indent=2) + "\n", encoding="utf-8")

    plots = _generate_plots(out, op_modes, heldout)
    comparison["generated_plots"] = plots
    (out / "policy_comparison.json").write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")

    report_md = _build_report_markdown(baseline, comparison, heldout, v4_compat)
    (out / "EVALUATION_REPORT.md").write_text(report_md, encoding="utf-8")
    return comparison


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Hybrid Decision Engine modes")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--sessions", type=int, default=120)
    parser.add_argument("--no-heldout", action="store_true")
    args = parser.parse_args()

    result = run_hybrid_evaluation(
        output_dir=args.output_dir,
        n_synthetic_sessions=args.sessions,
        include_heldout_parquet=not args.no_heldout,
    )
    print(f"Generated hybrid evaluation artifacts in {args.output_dir}")
    for mode in ALL_MODES:
        m = result["operational_replay"]["modes"][mode]
        print(
            f"  {mode:9s} | upgrades={m['upgrades_by_stage']} | "
            f"ml_inf={m['ml_influence']['final_admitted_tier_influence_rate_pct']:5.2f}% | "
            f"p50={m['latency_ms']['p50']:.3f}ms"
        )
    if result["heldout_historical"].get("status") == "COMPLETE_RETROSPECTIVE_PARQUET":
        h = result["heldout_historical"]
        print(f"  Held-out S3 (N={h['total_sessions']}): HYBRID PR-AUC={h['methods']['HYBRID']['pr_auc']:.4f}, R0 PR-AUC={h['methods']['R0_random']['pr_auc']:.4f}")


if __name__ == "__main__":
    main()
