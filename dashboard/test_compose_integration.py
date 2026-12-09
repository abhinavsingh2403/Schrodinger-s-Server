"""Exercise the dashboard image's fixed internal endpoints using local service aliases."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
from threading import Event, Thread

from dashboard import app, evidence
from gatekeeper.decision_api import DecisionEngine, GatekeeperHTTPHandler, GatekeeperHTTPServer


def test_image_includes_reviewed_evidence():
    from shlex import split
    dockerfile = Path(__file__).resolve().parents[1] / "infra/Dockerfile.dashboard"
    lines = dockerfile.read_text().splitlines()
    entry = json.loads(next(line.removeprefix("ENTRYPOINT ") for line in lines if line.startswith("ENTRYPOINT ")))
    assert entry[entry.index("--host") + 1] == "dashboard"
    assert entry[entry.index("--gatekeeper-host") + 1] == "gatekeeper"
    assert entry[entry.index("--gatekeeper-port") + 1] == "5000"
    assert "ENV DASHBOARD_COMPOSE_INTERNAL=1" in lines
    copied = {src for line in lines if line.startswith("COPY ")
              for src in split(line)[1:-1]}
    assert {entry[0] for entry in evidence.CATALOG.values()} <= copied


def test_internal_dashboard_serves_sessions_and_health(tmp_path, monkeypatch):
    db = tmp_path / "lab.db"
    engine = DecisionEngine(db, lab_mode=True)
    real_lookup = socket.getaddrinfo

    def local_alias(host, *args, **kwargs):
        if host in ("dashboard", "gatekeeper"):
            host = "127.0.0.1"
        return real_lookup(host, *args, **kwargs)

    monkeypatch.delenv("DASHBOARD_COMPOSE_INTERNAL", raising=False)
    assert app.probe_gatekeeper_health("gatekeeper")["status"] == "UNKNOWN"
    monkeypatch.setenv("DASHBOARD_COMPOSE_INTERNAL", "1")
    assert app.probe_gatekeeper_health("arbitrary.invalid")["status"] == "UNKNOWN"
    monkeypatch.setattr(socket, "getaddrinfo", local_alias)
    with GatekeeperHTTPServer(("127.0.0.1", 0), GatekeeperHTTPHandler) as gate:
        gate.decision_engine = engine
        running = Thread(target=gate.serve_forever)
        running.start()
        dash = app.DashboardServer(db_path=db, host="dashboard", port=0,
                                   gatekeeper_host="gatekeeper", gatekeeper_port=gate.server_port)
        ready = Event()
        class LocalServer(app.http.server.ThreadingHTTPServer):
            def __init__(self, address, handler):
                assert address == ("dashboard", 0)
                super().__init__(("127.0.0.1", 0), handler)

            def serve_forever(self):
                ready.set()
                super().serve_forever()

        monkeypatch.setattr(app.http.server, "ThreadingHTTPServer", LocalServer)
        web = Thread(target=dash.start)
        web.start()
        try:
            assert ready.wait(5)
            def get(path):
                with closing(HTTPConnection("127.0.0.1", dash.httpd.server_port, timeout=3)) as client:
                    client.request("GET", path)
                    response = client.getresponse()
                    assert response.status == 200
                    return json.loads(response.read())
            with closing(HTTPConnection("127.0.0.1", gate.server_port, timeout=3)) as sensor:
                body = {"session_id": "scripted", "stage": "S3", "features": {"has_pty": 1},
                        "provenance": "SYNTHETIC"}
                sensor.request("POST", "/decide", json.dumps(body), {"Content-Type": "application/json"})
                decision = sensor.getresponse()
                assert decision.status == 200 and not json.loads(decision.read())["fail_cheap"]
            health = get("/api/gatekeeper/health")
            assert health["status"] == "ONLINE" and health["target"] == f"gatekeeper:{gate.server_port}"
            sessions = get("/api/sessions")
            assert sessions["has_lab_demo"] and sessions["kpis"]["sessions"] == 1
            assert sessions["sessions"][0]["session_id"].startswith("ses_")
            assert "summary" not in sessions
            from unittest.mock import patch
            with patch.object(dash, "get_decisions_data", wraps=dash.get_decisions_data) as reads:
                snapshot = get("/api/sessions?include=summary")
                reads.assert_called_once_with(limit=-1, public=True)
            assert snapshot.pop("summary") == get("/api/decisions/summary")["data"]
            assert snapshot == sessions
        finally:
            if ready.is_set():
                dash.stop()
            gate.shutdown()
            running.join()
            web.join(5)
