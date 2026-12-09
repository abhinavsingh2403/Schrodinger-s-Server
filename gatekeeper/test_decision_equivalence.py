"""Compare deterministic decisions with the pre-hardening engine on separate ledgers."""
import random
import subprocess
import types
from pathlib import Path

from gatekeeper.decision_api import DecisionEngine


def test_reference_sequence(tmp_path):
    root = Path(__file__).resolve().parents[1]
    filename = "gatekeeper/decision_api.py"
    source = subprocess.check_output(["git", "show", f"29709cf:{filename}"], cwd=root)
    reference = types.ModuleType("gatekeeper.reference_api")
    reference.__file__ = str(root / filename)
    reference.__package__ = "gatekeeper"
    exec(compile(source, reference.__file__, "exec"), reference.__dict__)
    engines = [cls(tmp_path / name, lab_mode=True)
               for cls, name in ((reference.DecisionEngine, "old.db"), (DecisionEngine, "new.db"))]
    rng = random.Random(81)
    for engine in engines:
        engine.policy.max_escalation_fraction = .25
    for i in range(200):
        ip = f"127.0.0.{i % 50 + 1}"
        tier = "T1"
        for stage in ("S1", "S2", "S3", "S4", "S5"):
            features = {"cnt_session_params": rng.randrange(4), "session_command_count": rng.randrange(6),
                        "s3_has_pty": rng.randrange(2)}
            old, new = [e.decide(str(i), ip, stage, features, tier, provenance="LAB") for e in engines]
            assert not old["fail_cheap"] and not new["fail_cheap"]
            for key in ("tier", "score", "score_source", "budget"):
                assert old[key] == new[key]
            tier = new["tier"]
        profiles = [e.memory.record_session(ip, tier, timestamp=f"session-{i}") for e in engines]
        assert profiles[0] == profiles[1]
