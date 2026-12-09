"""Check the dashboard's read-only HTTP surface against unavailable decision ledgers."""
from contextlib import ExitStack, closing
from http.client import HTTPConnection
from http.server import HTTPServer
import json
import random
import sqlite3
from threading import Thread

import pytest

from dashboard import app, evidence


@pytest.mark.parametrize("state", ["missing", "empty", "partial", "corrupt", "locked"])
def test_unavailable_database_routes(tmp_path, monkeypatch, state):
    db = tmp_path / "decisions.db"
    with ExitStack() as stack:
        if state == "empty":
            db.touch()
        elif state == "corrupt":
            db.write_bytes(random.Random(21).randbytes(2048))
        elif state in ("partial", "locked"):
            writer = stack.enter_context(closing(sqlite3.connect(db)))
            writer.execute("CREATE TABLE decision_log (id INTEGER)")
            if state == "locked":
                writer.execute("BEGIN EXCLUSIVE")
        real_connect = sqlite3.connect
        opened = []

        def check_readonly(database, **kwargs):
            assert database.endswith("?mode=ro") and kwargs["uri"] is True
            opened.append(database)
            return real_connect(database, **kwargs)

        monkeypatch.setattr(app.sqlite3, "connect", check_readonly)
        provider = app.DashboardServer(db_path=db)
        httpd = stack.enter_context(HTTPServer(("127.0.0.1", 0), app.make_dashboard_handler(provider)))
        thread = Thread(target=httpd.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(httpd.shutdown)

        def get(path):
            with closing(HTTPConnection(*httpd.server_address, timeout=10)) as client:
                client.request("GET", path)
                response = client.getresponse()
                raw = response.read()
                assert b"Traceback" not in raw
                return response.status, raw

        for path in (*app.PAGE_TITLES, "/", "/mission", "/research", "/index.html"):
            status, body = get(path)
            assert status == 200 and b"NO DATA" in body.upper()
        assert get("/../gatekeeper/decision_api.py")[0] == 404
        routes = ["/api/" + name for name in app.LEGACY]
        routes += ["/api/decisions/summary", "/api/session/ses_" + "0"*24, "/api/progress",
                   "/api/gatekeeper/health", "/api/health/gatekeeper", "/api/evidence/index"]
        routes.extend("/api/evidence/" + key for key in evidence.CATALOG)
        for path in routes:
            status, raw = get(path)
            payload = json.loads(raw)
            if path.startswith("/api/session/") or (path.startswith("/api/evidence/") and status == 404):
                assert status == 404 and payload["empty"]
                continue
            assert status == 200
            if path in ("/api/sessions", "/api/decisions"):
                assert payload["status"] == "NO DATA"
                assert payload[path.split("/")[-1]] == []
            if path == "/api/decisions/summary":
                assert payload["empty"] == "NO DATA"
            if path == "/api/stats":
                assert payload["sensor"]["status"] == "NO DATA"
        assert bool(opened) == (state != "missing")
        assert db.exists() == (state != "missing")
