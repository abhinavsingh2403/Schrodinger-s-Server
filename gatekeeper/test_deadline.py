"""Bound sequential HTTP latency independently of burst capacity."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from threading import Thread
from time import perf_counter

from gatekeeper.decision_api import DecisionEngine, GatekeeperHTTPHandler, GatekeeperHTTPServer


def test_local_decision_p99(tmp_path):
    engine = DecisionEngine(tmp_path / "deadline.db")
    samples = []
    with GatekeeperHTTPServer(("127.0.0.1", 0), GatekeeperHTTPHandler) as server:
        server.decision_engine = engine
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            for i in range(500):
                payload = dict(session_id=f"sample-{i}", source_ip="127.0.0.1", stage="S3",
                               features={"s3_has_pty": 1, "cnt_session_params": 1},
                               current_tier="T1", provenance="SYNTHETIC")
                start = perf_counter()
                with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                    client.request("POST", "/decide", json.dumps(payload),
                                   {"Content-Type": "application/json"})
                    response = client.getresponse()
                    assert response.status == 200
                    assert not json.loads(response.read())["fail_cheap"]
                samples.append((perf_counter() - start) * 1000)
        finally:
            server.shutdown()
            thread.join()
    with engine._connection() as conn:
        assert conn.execute("SELECT count(*), count(DISTINCT session_id) FROM decision_log").fetchone()[:] == (500, 500)
    # Regression guard from 2,000 sequential requests on Windows and Linux Docker.
    reference_ms = 92.523 if os.name == "nt" else 9.684
    p99 = sorted(samples)[494]
    print("sequential p99 ms", round(p99, 3), "limit", 3 * reference_ms)
    assert p99 < 3 * reference_ms
