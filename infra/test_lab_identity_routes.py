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
    import ipaddress
    network = data["networks"]["internal_honeypot_net"]["ipam"]["config"][0]
    peers = {ipaddress.ip_address(services[name]["networks"]["internal_honeypot_net"]["ipv4_address"])
             for name in ("edge", "lab-relay")}
    assert len(peers) == 2
    assert all(ip in ipaddress.ip_network(network["subnet"]) and
               ip not in ipaddress.ip_network(network["ip_range"]) for ip in peers)


def test_alternate_port_stays_on_loopback():
    import os
    folder = Path(__file__).parent
    data = json.loads(subprocess.check_output(["docker", "compose", "-f", str(folder/"docker-compose.yml"),
                      "-f", str(folder/"docker-compose.lab-identities.yml"), "config", "--format", "json"],
                      env=dict(os.environ, LAB_VISITOR_PORT="2224")))
    ports = data["services"]["edge"]["ports"]
    assert [(p["host_ip"],p["published"]) for p in ports if p["target"] == 2223] == [("127.0.0.1","2224")]
