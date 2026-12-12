"""Exercise smoke planning and Compose output parsing without launching services."""
import json
import subprocess

from harness.demo import smoke


def test_dry_run(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("dry run attempted I/O")

    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(smoke, "get", unexpected)
    assert smoke.main(["--dry-run"]) == 0
    plan = capsys.readouterr().out
    assert "up -d --build" in plan and "down -v" not in plan
    assert "harness.attackers.interactive" in plan and "/api/gatekeeper/health" in plan
    assert all(f"8080{path}\n" in plan for path in smoke.ROUTES)
    smoke.main(["--dry-run", "--no-build"])
    assert "up -d --no-build" in capsys.readouterr().out
    smoke.main(["--dry-run", "--no-up", "--purge"])
    plan = capsys.readouterr().out
    assert "up -d" not in plan and "down -v" in plan


def test_compose_rows():
    rows = [{"Service": name, "State": "running", "Health": "healthy", "Publishers": None}
            for name in sorted(smoke.SERVICES)]
    edge = next(row for row in rows if row["Service"] == "edge")
    edge["Publishers"] = [
        {"URL": "127.0.0.1", "PublishedPort": p, "TargetPort": p, "Protocol": "tcp"}
        for p in (2222, 8080)
    ]
    for raw in [json.dumps(rows), "\n".join(map(json.dumps, rows))]:
        parsed = smoke.parse_ps(raw)
        assert smoke.healthy(parsed) and smoke.loopback_only(parsed)
    assert not smoke.healthy(rows[:-1])
    assert not smoke.loopback_only([])
    edge["Health"] = "starting"
    assert not smoke.healthy(rows)
    edge["Publishers"][0]["URL"] = "0.0.0.0"
    assert not smoke.loopback_only(rows)
