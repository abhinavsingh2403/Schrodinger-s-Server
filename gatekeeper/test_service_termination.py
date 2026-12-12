"""Verify that acknowledged lab decisions survive termination of both services."""
from contextlib import closing
from http.client import HTTPConnection
import json
import signal
import socket
import sqlite3
import subprocess
import sys
import time


def test_termination_preserves_wal(tmp_path):
    db = tmp_path / "termination.db"
    host = "127.0.0.1"
    processes = []
    try:
        for module, route in (("gatekeeper.decision_api", "/health"), ("dashboard.app", "/")):
            with socket.socket() as sock:
                sock.bind((host, 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen([sys.executable, "-m", module, "--host", host,
                                     "--port", str(port), "--db", str(db)])
            processes.append(proc)
            deadline = time.monotonic() + 15
            while True:
                assert proc.poll() is None
                try:
                    with closing(HTTPConnection(host, port, timeout=1)) as client:
                        client.request("GET", route)
                        assert client.getresponse().status == 200
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            if route == "/health":
                gate_port = port

        # Hold a read snapshot open so the last writer cannot checkpoint the WAL.
        with closing(sqlite3.connect(db)) as snapshot:
            snapshot.execute("BEGIN")
            snapshot.execute("SELECT count(*) FROM decision_log").fetchone()
            for sid in ("alpha", "beta", "gamma"):
                with closing(HTTPConnection(host, gate_port, timeout=3)) as client:
                    client.request("POST", "/decide", json.dumps({"session_id": sid, "provenance": "LAB"}))
                    response = client.getresponse()
                    assert response.status == 200
                    assert not json.loads(response.read())["fail_cheap"]
            assert db.with_name(db.name + "-wal").stat().st_size > 0
            deadline = time.monotonic() + 3
            for proc in processes:
                assert proc.poll() is None
                proc.send_signal(signal.SIGTERM)
            for proc in processes:
                proc.wait(timeout=deadline - time.monotonic())
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as reader:
                assert reader.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                rows = reader.execute("SELECT session_id FROM decision_log ORDER BY id").fetchall()
                assert rows == [("alpha",), ("beta",), ("gamma",)]
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
