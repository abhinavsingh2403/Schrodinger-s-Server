"""Exercise transaction admission and durable tier floors on a shared SQLite file."""
from concurrent.futures import ThreadPoolExecutor
import math
import random
import sqlite3

from gatekeeper.decision_api import DecisionEngine


def test_parallel_admission_and_visits(tmp_path):
    db = tmp_path / "concurrent.db"
    engine = DecisionEngine(db, lab_mode=True)
    fraction = engine.policy.max_escalation_fraction = .2
    shared_ip = "127.0.0.2"

    def session(i):
        rng = random.Random(i)
        previous = "T1"
        for stage in ("S1", "S2", "S3", "S4", "S5"):
            row = engine.decide(str(i), stage=stage, current_tier="T2" if i % 17 == 0 else "T1",
                                features={"has_pty": rng.randrange(2), "session_command_count": 4})
            assert not row["fail_cheap"]
            budget = row["budget"]
            assert budget["limit"] == math.floor(fraction * budget["sessions"])
            if budget["escalated_sessions"] > budget["limit"] and previous == "T1" and i % 17:
                assert row["tier"] == "T1"
            assert row["tier"] >= previous
            previous = row["tier"]
        engine.record_session(shared_ip, previous)
        return previous

    with ThreadPoolExecutor(16) as pool:
        tiers = list(pool.map(session, range(240)))
    with sqlite3.connect(db) as conn:
        count, upgraded, mandatory = conn.execute(
            "SELECT count(*),sum(tier>=2),sum(mandatory) FROM session_budget").fetchone()
        assert count == len(tiers)
        assert upgraded == tiers.count("T2") <= math.floor(fraction*count) + mandatory
        assert conn.execute("SELECT count(*) FROM decision_log").fetchone()[0] == count*5
    visitor = engine.memory.get_visitor(shared_ip)
    assert visitor["highest_tier_served"] == "T2"
    assert visitor["n_sessions"] == count


def test_restart_keeps_budget_floor_and_memory(tmp_path):
    db = tmp_path / "restart.db"
    engine = DecisionEngine(db)
    before = engine.decide("retained", current_tier="T2")
    profile = engine.record_session("127.0.0.2", "T2")
    del engine
    restarted = DecisionEngine(db)
    after = restarted.decide("retained", current_tier="T1")
    assert before["budget"] == after["budget"]
    assert after["tier"] == "T2"
    assert restarted.memory.get_visitor("127.0.0.2") == profile
