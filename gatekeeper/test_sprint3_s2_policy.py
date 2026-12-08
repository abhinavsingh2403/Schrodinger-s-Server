"""Sprint 3 regression tests for DEFAULT Stage S2 premature escalation fix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

from gatekeeper.decision_api import DecisionEngine
from gatekeeper.policy import EscalationPolicy


REPO_ROOT = Path(__file__).resolve().parent.parent
LAB_CAPTURE_FIXTURE = REPO_ROOT / "harness" / "demo" / "fixtures" / "lab_policy_capture.json"


def _seed_budget_slots(engine: DecisionEngine, count: int = 12) -> None:
    """Populate fresh T1 sessions so 10% SessionBudget admits a T2 escalation."""
    for i in range(count):
        res = engine.decide(
            session_id=f"seed_t1_{i}",
            source_ip=f"198.51.100.{10 + i}",
            stage="S1",
            features={"cnt_session_connect": 1},
            current_tier="T1",
        )
        assert res["tier"] == "T1"


def test_default_s2_login_success_alone_never_escalates_even_with_budget(tmp_path: Path) -> None:
    """Uncorroborated successful login at S2 must stay T1 in DEFAULT mode, even when budget is available."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    _seed_budget_slots(engine, count=12)

    s2_res = engine.decide(
        session_id="bot_auth_only",
        source_ip="203.0.113.10",
        stage="S2",
        features={
            "cnt_session_connect": 1,
            "cnt_client_version": 1,
            "cnt_client_kex": 1,
            "cnt_login_failed": 0,
            "cnt_login_success": 1,
        },
        current_tier="T1",
    )

    assert s2_res["tier"] == "T1"
    assert s2_res["score"] == 0.50
    assert s2_res["score_source"] == "rule_r1_login_success"
    assert s2_res["model_name"] == "R1_login_success"
    assert s2_res["threshold_applied"] == 0.70
    assert s2_res["decision_reason"] == "s2_login_success_supporting_held_t1"
    assert s2_res["budget"]["blocked"] is False


def test_default_bot_failed_then_success_stays_t1_through_s3(tmp_path: Path) -> None:
    """A credential-stuffing bot with failed attempts + login success stays T1 across S1->S2->S3."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    _seed_budget_slots(engine, count=12)

    s1 = engine.decide(
        session_id="bot_brute",
        source_ip="203.0.113.11",
        stage="S1",
        features={"cnt_session_connect": 1, "cnt_client_version": 1, "cnt_client_kex": 1},
        current_tier="T1",
    )
    assert s1["tier"] == "T1"

    s2 = engine.decide(
        session_id="bot_brute",
        source_ip="203.0.113.11",
        stage="S2",
        features={"cnt_login_failed": 4, "cnt_login_success": 1},
        current_tier=s1["tier"],
    )
    assert s2["tier"] == "T1"
    assert s2["score"] == 0.50
    assert s2["decision_reason"] == "s2_login_success_supporting_held_t1"

    s3 = engine.decide(
        session_id="bot_brute",
        source_ip="203.0.113.11",
        stage="S3",
        features={
            "cnt_login_failed": 4,
            "cnt_login_success": 1,
            "has_pty": 0,
            "cnt_channel_session": 1,
        },
        current_tier=s2["tier"],
    )
    assert s3["tier"] == "T1"
    assert s3["score_source"] == "ml_model_s3"
    assert s3["decision_reason"] == "s3_held_t1_uncorroborated_ml"
    assert s3["budget"]["blocked"] is False


def test_default_s2_failed_auth_only_stays_t1(tmp_path: Path) -> None:
    """Failed auth attempts at S2 (R6) must not escalate."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    _seed_budget_slots(engine, count=12)

    res = engine.decide(
        session_id="bot_failed_only",
        source_ip="203.0.113.12",
        stage="S2",
        features={"cnt_login_failed": 5, "cnt_login_success": 0},
        current_tier="T1",
    )
    assert res["tier"] == "T1"
    assert res["score"] == 0.40
    assert res["score_source"] == "rule_r6_failed_logins"
    assert res["model_name"] == "R6_failed_logins"


def test_default_s2_holds_then_escalates_on_s3_pty_or_s4_exec_or_transfer(tmp_path: Path) -> None:
    """Fresh sessions hold T1 at S2 on login success, then escalate when S3 PTY, S4 chain, or transfer arrives."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    _seed_budget_slots(engine, count=40)

    # 1) S2 (T1) -> S3 PTY allocation (T2)
    s2_a = engine.decide(
        session_id="interactive_a",
        source_ip="203.0.113.20",
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    assert s2_a["tier"] == "T1"

    s3_a = engine.decide(
        session_id="interactive_a",
        source_ip="203.0.113.20",
        stage="S3",
        features={"cnt_login_success": 1, "has_pty": 1, "cnt_client_size": 1},
        current_tier=s2_a["tier"],
    )
    assert s3_a["tier"] == "T2"
    assert s3_a["score_source"] == "ml_model_s3"
    assert s3_a["decision_reason"] == "s3_ml_corroborated_by_pty"
    assert s3_a["budget"]["blocked"] is False

    # 2) S2 (T1) -> S4 command chain (T2) vs single non-chain bot command (stays T1)
    s2_b = engine.decide(
        session_id="exec_chain_b",
        source_ip="203.0.113.21",
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    assert s2_b["tier"] == "T1"

    s4_b = engine.decide(
        session_id="exec_chain_b",
        source_ip="203.0.113.21",
        stage="S4",
        features={"cnt_login_success": 1, "s4_cmd1_has_chain": 1, "cnt_command_input": 1},
        current_tier=s2_b["tier"],
    )
    assert s4_b["tier"] == "T2"
    assert s4_b["score"] == 0.85
    assert s4_b["score_source"] == "heuristic_command_chain"

    s2_bot_cmd = engine.decide(
        session_id="exec_simple_bot",
        source_ip="203.0.113.22",
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    s4_bot_cmd = engine.decide(
        session_id="exec_simple_bot",
        source_ip="203.0.113.22",
        stage="S4",
        features={"cnt_login_success": 1, "cnt_command_input": 1, "s4_cmd1_has_chain": 0},
        current_tier=s2_bot_cmd["tier"],
    )
    assert s4_bot_cmd["tier"] == "T1"
    assert s4_bot_cmd["score_source"] == "heuristic_command_base"

    # 3) S2 (T1) -> S4 file transfer (T2)
    s2_c = engine.decide(
        session_id="transfer_c",
        source_ip="203.0.113.23",
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    assert s2_c["tier"] == "T1"

    s4_c = engine.decide(
        session_id="transfer_c",
        source_ip="203.0.113.23",
        stage="S4",
        features={"cnt_login_success": 1, "cnt_file_download": 1, "s4_cmd1_has_download": 1},
        current_tier=s2_c["tier"],
    )
    assert s4_c["tier"] == "T2"
    assert s4_c["score"] == 0.85
    assert s4_c["score_source"] == "heuristic_file_transfer"


def test_default_s2_corroborated_pty_or_transfer_signals_still_escalate(tmp_path: Path) -> None:
    """If stronger corroboration is already present at S2, DEFAULT mode escalates safely."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    _seed_budget_slots(engine, count=25)

    pty_s2 = engine.decide(
        session_id="s2_with_pty",
        source_ip="203.0.113.30",
        stage="S2",
        features={"cnt_login_success": 1, "has_pty": 1},
        current_tier="T1",
    )
    assert pty_s2["tier"] == "T2"
    assert pty_s2["score"] == 0.80
    assert pty_s2["decision_reason"] == "s2_pty_corroborated"

    xfer_s2 = engine.decide(
        session_id="s2_with_transfer",
        source_ip="203.0.113.31",
        stage="S2",
        features={"cnt_login_success": 1, "cnt_direct_tcpip_request": 1},
        current_tier="T1",
    )
    assert xfer_s2["tier"] == "T2"
    assert xfer_s2["score"] == 0.80
    assert xfer_s2["decision_reason"] == "s2_transfer_corroborated"


def test_default_returning_visitor_retains_t2_at_s2_and_s3(tmp_path: Path) -> None:
    """Returning visitors who already earned T2 retain T2 via memory across S2 and S3."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)
    ip = "203.0.113.40"
    engine.record_session(ip, tier_served="T2")

    s2_ret = engine.decide(
        session_id="ret_sess",
        source_ip=ip,
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    assert s2_ret["tier"] == "T2"
    assert s2_ret["decision_reason"] == "s2_monotone_tier_retention"

    s3_ret = engine.decide(
        session_id="ret_sess",
        source_ip=ip,
        stage="S3",
        features={"cnt_login_success": 1},
        current_tier=s2_ret["tier"],
    )
    assert s3_ret["tier"] == "T2"
    assert s3_ret["decision_reason"] == "s3_monotone_tier_retention"


def test_default_s2_and_s3_respect_exhausted_budget(tmp_path: Path) -> None:
    """Exhausted 10% SessionBudget blocks corroborated S3 escalation without losing accounting."""
    engine = DecisionEngine(db_path=tmp_path / "gk.db", salt=b"sprint3-salt", lab_mode=False)

    # Without 10 prior T1 sessions, 0 escalation slots exist:
    # S2 uncorroborated login is not blocked by budget because it never requests T2.
    s2 = engine.decide(
        session_id="no_budget_sess",
        source_ip="203.0.113.50",
        stage="S2",
        features={"cnt_login_success": 1},
        current_tier="T1",
    )
    assert s2["tier"] == "T1"
    assert s2["budget"]["blocked"] is False
    assert s2["decision_reason"] == "s2_login_success_supporting_held_t1"

    # S3 with PTY requests T2, so SessionBudget blocks it cleanly.
    s3 = engine.decide(
        session_id="no_budget_sess",
        source_ip="203.0.113.50",
        stage="S3",
        features={"cnt_login_success": 1, "has_pty": 1},
        current_tier=s2["tier"],
    )
    assert s3["tier"] == "T1"
    assert s3["budget"]["blocked"] is True
    assert s3["budget"]["limit"] == 0
    assert s3["decision_reason"] == "s3_ml_corroborated_by_pty_budget_blocked"


def test_default_vs_lab_mode_on_captured_s2_to_s3_replay(tmp_path: Path) -> None:
    """Replay lab_policy_capture.json S2->S3 sequences with budget capacity in DEFAULT vs LAB mode."""
    fixture = json.loads(LAB_CAPTURE_FIXTURE.read_text(encoding="utf-8"))

    scenario_tiers: Dict[str, Dict[str, list[str]]] = {"default": {}, "lab": {}}

    for scenario in fixture["scenarios"]:
        name = scenario["scenario"]
        default_engine = DecisionEngine(
            db_path=tmp_path / f"default_{name}.db",
            salt=b"replay-salt",
            lab_mode=False,
        )
        _seed_budget_slots(default_engine, count=80)

        lab_policy = EscalationPolicy(config_path=str(REPO_ROOT / "config" / "policy_lab.yaml"))
        lab_engine = DecisionEngine(
            db_path=tmp_path / f"lab_{name}.db",
            salt=b"replay-salt",
            policy=lab_policy,
            lab_mode=True,
        )

        default_tiers = []
        lab_tiers = []
        for s_idx, sess in enumerate(scenario["sessions"]):
            cur_def = "T1"
            cur_lab = "T1"
            for r_idx, row in enumerate(sess["adapter_replay"]):
                res_def = default_engine.decide(
                    session_id=f"def_{name}_{sess['session']}",
                    source_ip=f"198.51.100.{s_idx * 10 + r_idx + 1}",
                    stage=row["stage"],
                    features=row["features"],
                    current_tier=cur_def,
                )
                cur_def = res_def["tier"]
                default_tiers.append(cur_def)

                if row["stage"] == "S2" and row["features"].get("cnt_login_success", 0) > 0:
                    assert res_def["tier"] == "T1"
                    assert res_def["score"] == 0.50
                    assert res_def["decision_reason"] == "s2_login_success_supporting_held_t1"
                    assert res_def["budget"]["blocked"] is False

                res_lab = lab_engine.decide(
                    session_id=f"lab_{name}_{sess['session']}",
                    source_ip=f"198.51.101.{s_idx * 10 + r_idx + 1}",
                    stage=row["stage"],
                    features=row["features"],
                    current_tier=cur_lab,
                )
                cur_lab = res_lab["tier"]
                lab_tiers.append(cur_lab)

        scenario_tiers["default"][name] = default_tiers
        scenario_tiers["lab"][name] = lab_tiers

    # In DEFAULT mode with available budget:
    # - bot_like authenticates at S2 without escalating at S2 or S3 (all T1)
    # - interactive session-1 holds T1 at S2 (idx 0), then escalates at S3 (idx 1) when PTY arrives
    assert set(scenario_tiers["default"]["bot_like"]) == {"T1"}
    assert scenario_tiers["default"]["interactive"][0] == "T1"  # S2 held at T1
    assert scenario_tiers["default"]["interactive"][1] == "T2"  # S3 PTY escalates
    assert ("T2" in scenario_tiers["default"]["interactive"]) is True

    # In LAB mode (lab_mode=True uses lab_pty_mechanism for S2->S3):
    # S2 stays T1 and S3 PTY escalates interactive cleanly while bot_like stays T1.
    assert set(scenario_tiers["lab"]["bot_like"]) == {"T1"}
    assert scenario_tiers["lab"]["interactive"][0] == "T1"
    assert scenario_tiers["lab"]["interactive"][1] == "T2"
