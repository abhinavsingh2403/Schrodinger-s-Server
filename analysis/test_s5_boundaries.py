"""Exercise both S5 entry points with an ordered stream of commands."""
from types import SimpleNamespace
import duckdb
from sensor.adaptive_server import AdaptiveSessionAdapter
from analysis.experiment1_dataset import extract


def test_live_command_boundaries():
    calls = []
    state = SimpleNamespace(commands_history=[], _evaluate_stage=lambda stage, features: calls.append(stage))
    for command in ("id", "pwd", "hostname"):
        AdaptiveSessionAdapter.on_command_received(state, command)
    assert calls == ["S4", "S5", "S5"]


def test_offline_anchor_excludes_anchor_command():
    with duckdb.connect() as db:
        db.execute("""create table events as select 'sensor' sensor,'session' session,
            timestamp '2020-01-01' + i * interval '1 second' ts,
            'cowrie.' || kind eventid, 'source' src_ip, 'user' username,
            sha256(i::varchar) digest, 1 chars, 1 words
            from (values (0,'session.connect'), (1,'command.input'), (2,'command.input'),
                         (3,'command.input'), (4,'command.input'), (5,'session.closed')) t(i,kind)""")
        extract(db, "S5")
        assert db.execute("select reason,commands,elapsed from snapshot").fetchone() == ("eligible", 2, 3)
