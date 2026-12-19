"""Same-session S5 rule is lab-only and leaves fresh default admission unchanged."""
import pytest
from gatekeeper.decision_api import DecisionEngine

@pytest.mark.parametrize('lab',[False,True])
def test_s5_rule(tmp_path,lab):
    engine=DecisionEngine(db_path=tmp_path/'test.db',lab_mode=lab)
    tiers=[]
    current='T1'
    for count in range(1,5):
        result=engine.decide('same',stage='S4' if count==1 else 'S5',features={'session_command_count':count},current_tier=current)
        tiers.append(result['tier']);current=result['tier']
    assert tiers==(['T1','T1','T2','T2'] if lab else ['T1']*4)
    if lab: assert result['score_source']=='LAB_DEMO_NOT_ML_s5_command_count'


def test_lab_sensor_dispatches_one_s5_at_policy_boundary(tmp_path):
    from sensor.run_sensor import LifecycleBridge
    engine = DecisionEngine(db_path=tmp_path/'bridge.db', lab_mode=True)
    decisions = []

    class Client:
        def decide(self, **request):
            response = engine.decide(**request)
            decisions.append((request["stage"], request["features"].get("session_command_count"), response["tier"]))
            return response

    bridge = LifecycleBridge(Client())
    bridge.event(dict(session="demo", eventid="cowrie.session.connect", src_ip="127.0.0.1"))
    for line in ("echo one", "echo two", "echo three", "echo four"):
        bridge.event(dict(session="demo", eventid="cowrie.command.input", input=line))
    assert decisions == [("S4", 1, "T1"), ("S5", engine.policy.cfg["lab_demo"]["s5_min_commands"], "T2")]
