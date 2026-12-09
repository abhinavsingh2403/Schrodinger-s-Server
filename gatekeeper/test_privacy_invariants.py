"""Trace a synthetic visitor across the private ledger, public dashboard and logs."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import logging
import sqlite3
from threading import Thread

from dashboard import app, decision_views, evidence
from gatekeeper import decision_api as api
from gatekeeper.visitor_memory import derive_visitor_id


@contextmanager
def serving(server):
    with server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


def request(address, path, body=None):
    with closing(HTTPConnection(*address, timeout=5)) as conn:
        if body is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read()


def test_privacy_across_storage_http_and_logs(tmp_path, capfd, caplog):
    ip = "127.0.0.77"
    sid = "private-session-7be906"
    command = "echo private-command-88d501"
    markers = [marker.encode() for marker in (ip, sid, command)]
    caplog.set_level(logging.DEBUG)
    db = tmp_path / "privacy.db"
    engine = api.DecisionEngine(db)
    gate = api.GatekeeperHTTPServer(("127.0.0.1", 0), api.GatekeeperHTTPHandler)
    gate.decision_engine = engine
    with serving(gate) as addr:
        code, body = request(addr, "/decide", dict(source_ip=ip, session_id=sid, stage="S4",
                                                    features={"command": command}, provenance="LAB"))
        assert code == 200 and json.loads(body)["session_id"] == sid
        assert not json.loads(body)["fail_cheap"]
        assert markers[0] not in body and markers[2] not in body
        code, body = request(addr, "/record_session", dict(source_ip=ip, tier_served="T1"))
        assert code == 200 and json.loads(body)["visitor_id"] == derive_visitor_id(ip, engine.salt)
        provider = app.DashboardServer(db, gatekeeper_host=addr[0], gatekeeper_port=addr[1])
        dashboard = app.http.server.HTTPServer(("127.0.0.1", 0), app.make_dashboard_handler(provider))
        public_sid = decision_views.masked(sid, "ses_")
        paths = [*app.PAGE_TITLES, "/", "/index.html", "/research", "/mission",
                 "/api/session/" + public_sid, "/api/decisions/summary", "/api/evidence/index",
                 "/api/progress", "/api/gatekeeper/health", "/api/health/gatekeeper"]
        paths.extend("/api/" + name for name in app.LEGACY)
        paths.extend("/api/evidence/" + key for key in evidence.CATALOG)
        with serving(dashboard) as web:
            for path in paths:
                status, raw = request(web, path)
                assert status == 200 or (status == 404 and path.startswith("/api/evidence/"))
                assert all(marker not in raw for marker in markers), path
                if path.startswith("/api/session/"):
                    assert json.loads(raw)["data"]["session_id"] == public_sid
    raw_keys = set()
    with closing(sqlite3.connect(db)) as conn:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            quoted = table.replace('"', '""')
            cursor = conn.execute(f'SELECT * FROM "{quoted}"')
            for row in cursor:
                for (column, *_), value in zip(cursor.description, row):
                    if isinstance(value, str):
                        assert ip not in value and command not in value
                        if sid in value:
                            raw_keys.add((table, column))
        assert raw_keys == {("decision_log", "session_id"), ("session_budget", "session_id")}
        for table in ("decision_log", "visitors"):
            assert conn.execute(f"SELECT visitor_id FROM {table}").fetchone()[0] == derive_visitor_id(ip, engine.salt)
        for artifact in tmp_path.glob("privacy.db*"):
            raw = artifact.read_bytes()
            assert markers[0] not in raw and markers[2] not in raw
    assert markers[1] in db.read_bytes()
    out, err = capfd.readouterr()
    assert all(marker.decode() not in out + err + caplog.text for marker in markers)
