"""Verify optional ingress selects distinct upstream paths with an internal relay."""
import json
from pathlib import Path
import subprocess
from infra.edge_forward import routes


def test_lab_routes():
    direct, _, alternate = routes("two-listeners")
    assert direct == ("sensor", 2222, 2222)
    assert alternate == ("lab-relay", 2222, 2223)
    assert routes("relay") == [direct]
    assert alternate not in routes(None)


def test_lab_compose():
    folder = Path(__file__).parent
    data = json.loads(subprocess.check_output(["docker", "compose", "-f", str(folder/"docker-compose.yml"),
                      "-f", str(folder/"docker-compose.lab-identities.yml"), "config", "--format", "json"]))
    assert data["networks"]["internal_honeypot_net"]["internal"]
    services = data["services"]
    assert [k for k,v in services.items() if v.get("ports")] == ["edge"]
    assert {p["published"] for p in services["edge"]["ports"]} == {"2222", "2223", "8080"}
    assert all(p["host_ip"] == "127.0.0.1" for p in services["edge"]["ports"])
    assert set(services["lab-relay"]["networks"]) == {"internal_honeypot_net"}
