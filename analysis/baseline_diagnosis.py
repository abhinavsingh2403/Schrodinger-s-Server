"""Deterministic offline baseline diagnosis for DEFAULT S2 premature escalation.

Generates synthetic Cowrie event sessions (>= 100) with authentication and S3 setup events,
executes them sequentially through the DEFAULT DecisionEngine on an isolated temporary SQLite DB,
and measures budget consumption at S2 vs S3 ML recommendations.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import tempfile
from typing import Any

from gatekeeper.decision_api import DecisionEngine
from gatekeeper.feature_extractor import SessionFeatureExtractor

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "results" / "hybrid" / "baseline.json"


def generate_synthetic_sessions(n_sessions: int = 120, seed: int = 20261214) -> list[dict[str, Any]]:
    """Build deterministic synthetic SSH session traces with auth and setup events."""
    rng = random.Random(seed)
    sessions: list[dict[str, Any]] = []
    returning_ips = ["198.51.100.201", "198.51.100.202", "198.51.100.203"]

    for idx in range(n_sessions):
        sid = f"sess_synth_base_{idx:04d}"
        # Revisit two sessions that naturally earned T2 earlier (idx=9 and idx=19)
        # so returning visitor memory obligations are exercised alongside fresh sessions.
        if idx == n_sessions - 15:
            ip = f"198.51.{(9 // 250) + 1}.{(9 % 250) + 1}"
            is_returning_seed = False
        elif idx == n_sessions - 5:
            ip = f"198.51.{(19 // 250) + 1}.{(19 % 250) + 1}"
            is_returning_seed = False
        else:
            ip = f"198.51.{(idx // 250) + 1}.{(idx % 250) + 1}"
            is_returning_seed = False

        events: list[dict[str, Any]] = [
            {"eventid": "cowrie.session.connect", "src_ip": ip},
        ]
        # Vary S1 handshake presence/absence so model_s3.json yields a natural mix of scores
        # above and below threshold_10pct_budget (~0.045197).
        include_version = (idx % 4 != 0)
        if include_version:
            events.append({"eventid": "cowrie.client.version", "version": "SSH-2.0-OpenSSH_8.9p1"})
        events.append({"eventid": "cowrie.client.kex", "kexAlgs": ["curve25519-sha256", "ecdh-sha2-nistp256"]})
        if include_version:
            events.append({"eventid": "cowrie.client.fingerprint", "hassh": f"hassh_{idx % 7:02d}"})

        n_failed = rng.choice([0, 0, 1, 2])
        for _ in range(n_failed):
            events.append({"eventid": "cowrie.login.failed", "username": "root"})
        events.append({"eventid": "cowrie.login.success", "username": "root"})

        if idx % 3 == 0:
            events.append({"eventid": "cowrie.client.size", "width": 80, "height": 24})
        events.append({"eventid": "cowrie.client.var", "name": "LANG", "value": "en_US.UTF-8"})
        n_params = 1 if include_version else 2
        for _ in range(n_params):
            events.append({"eventid": "cowrie.session.params"})

        commands = ["uname -a"]
        if idx % 5 == 0:
            commands = ["uname -a", "id", "cat /etc/passwd | head -n 5"]
        for cmd in commands:
            events.append({"eventid": "cowrie.command.input", "input": cmd})

        sessions.append({
            "session_id": sid,
            "source_ip": ip,
            "events": events,
            "commands": commands,
            "seed_memory_t2": is_returning_seed,
        })
    return sessions


def run_baseline_diagnosis(
    n_sessions: int = 120,
    db_path: Path | None = None,
    seed: int = 20261214,
) -> dict[str, Any]:
    """Run synthetic sessions through DEFAULT DecisionEngine and record budget/stage behavior."""
    if n_sessions < 100:
        raise ValueError("Baseline diagnosis requires at least 100 synthetic sessions.")

    sessions = generate_synthetic_sessions(n_sessions=n_sessions, seed=seed)

    def _execute(target_db: Path) -> dict[str, Any]:
        engine = DecisionEngine(db_path=target_db, salt=b"baseline-diag-salt")
        upgrades_by_stage = {"S1": 0, "S2": 0, "S3": 0, "S4": 0, "S5": 0}
        ml_recommendations = 0
        budget_blocked = 0
        returning_obligations = 0
        final_tiers: dict[str, str] = {}

        for spec in sessions:
            sid = spec["session_id"]
            ip = spec["source_ip"]
            extractor = SessionFeatureExtractor()
            current_tier = "T1"
            cmd_idx = 0

            # Pre-split events cleanly by stage so each stage runs cumulatively.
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
                    stage = "S4" if cmd_idx == 1 else ("S5" if cmd_idx == 2 else None)
                    extra = {"session_command_count": cmd_idx}

                if stage is None:
                    continue

                feats = {**extractor.extract_stage_features(stage), **extra}
                res = engine.decide(
                    session_id=sid,
                    source_ip=ip,
                    stage=stage,
                    features=feats,
                    current_tier=current_tier,
                    provenance="SYNTHETIC",
                )
                prev_tier = current_tier
                new_tier = res["tier"]
                budget_info = res.get("budget") or {}

                if res.get("score_source") == "ml_model_s3" and res["score"] >= res["threshold_applied"]:
                    ml_recommendations += 1
                if budget_info.get("blocked"):
                    budget_blocked += 1

                if prev_tier == "T1" and new_tier == "T2":
                    visitor = engine.memory.get_visitor(ip)
                    if stage == "S1" and (visitor or {}).get("highest_tier_served") == "T2":
                        returning_obligations += 1
                    else:
                        upgrades_by_stage[stage] += 1
                current_tier = new_tier

            final_tiers[sid] = current_tier
            # Record completion into visitor memory for returning visitor tracking.
            engine.record_session(source_ip=ip, tier_served=current_tier, value_label=0)

        t1_count = sum(1 for t in final_tiers.values() if t == "T1")
        t2_count = sum(1 for t in final_tiers.values() if t == "T2")
        max_frac = engine.policy.max_escalation_fraction
        available_slots = int(n_sessions * max_frac)

        return {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "provenance": "SYNTHETIC",
            "policy_profile": engine.policy_profile,
            "model_name": engine.model_metadata.get("model_name", "None"),
            "s2_threshold_t2": engine.policy.get_threshold_t2("S2"),
            "s3_threshold_t2": engine.policy.get_threshold_t2("S3"),
            "total_unique_sessions": n_sessions,
            "total_available_upgrade_slots": available_slots,
            "upgrades_triggered_at_s2": upgrades_by_stage["S2"],
            "upgrades_triggered_at_s3": upgrades_by_stage["S3"],
            "upgrades_triggered_at_s4_and_s5": upgrades_by_stage["S4"] + upgrades_by_stage["S5"],
            "upgrades_by_stage": upgrades_by_stage,
            "ml_recommendations": ml_recommendations,
            "budget_blocked_recommendations": budget_blocked,
            "returning_visitor_obligations": returning_obligations,
            "final_t1_sessions": t1_count,
            "final_t2_sessions": t2_count,
        }

    if db_path is not None:
        return _execute(db_path)
    with tempfile.TemporaryDirectory() as tmp:
        return _execute(Path(tmp) / "baseline.db")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run DEFAULT baseline diagnosis")
    parser.add_argument("--sessions", type=int, default=120)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    result = run_baseline_diagnosis(n_sessions=args.sessions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote baseline diagnosis to {args.output}")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
