"""Exercise request boundaries and session floors through the real HTTP handler."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import random
from threading import Thread

from gatekeeper import decision_api as api


def test_http_input_boundaries(tmp_path):
    engine = api.DecisionEngine(tmp_path / "http.db", lab_mode=True)
    assert engine.decide("floor", current_tier="T2")["tier"] == "T2"
    rng = random.Random(79)
    with ThreadingHTTPServer(("127.0.0.1", 0), api.GatekeeperHTTPHandler) as server:
        server.decision_engine = engine
        thread = Thread(target=server.serve_forever)
        thread.start()

        def call(body=None, mime="application/json", declared_length=None):
            client = HTTPConnection(*server.server_address, timeout=3)
            try:
                if body is None:
                    client.request("GET", "/health")
                else:
                    headers = {"Content-Type": mime}
                    if declared_length is not None:
                        headers["Content-Length"] = str(declared_length)
                    client.request("POST", "/decide", body, headers)
                response = client.getresponse()
                raw = response.read()
                assert b"Traceback" not in raw
                return response.status, raw
            finally:
                client.close()

        try:
            cases = [(b"{", "application/json"), (b"", "application/json"),
                     (b"{}", "text/plain"), (b"["*1200 + b"]"*1200, "application/json")]
            for stage, value in [("unrecognized", 0), ("S3", float("nan")), ("S3", float("inf")),
                                 ("S3", -1), ("S3", 10**200), ("S3", "nonnumeric"),
                                 ("S3", "x"*12000), ("S3", chr(0x2603))]:
                body = dict(session_id="floor", stage=stage, features={"has_pty": value})
                cases.append((json.dumps(body).encode(), "application/json"))
            rng.shuffle(cases)
            for body, mime in cases:
                status, raw = call(body, mime)
                assert status == 200 or 400 <= status < 500
                if status == 200:
                    decision = json.loads(raw)
                    if decision["session_id"] == "floor":
                        assert decision["tier"] >= "T2"
            # The largest allowed body is read in full. For an oversized declaration,
            # wait for the early rejection before attempting to upload any bytes.
            at_limit = b"{}" + b" " * (api.MAX_REQUEST_BYTES - 2)
            assert call(at_limit)[0] == 200
            status, _ = call(b"", declared_length=api.MAX_REQUEST_BYTES + 1)
            assert status == 413
            assert json.loads(call()[1])["status"] == "ok"
            assert call(b"{}")[0] == 200
        finally:
            server.shutdown()
            thread.join()


def test_malformed_burst_and_partial_body(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import socket
    import time

    engine = api.DecisionEngine(tmp_path / "requests.db", lab_mode=True)
    cases = [
        b'{"stage":"S3","features":{"has_pty":1}}',
        b'{"session_id":"x","features":[]}',
        b'{"session_id":"x","stage":"S3","features":{"has_pty":"yes"}}',
        b'{"session_id":null}',
        b'{"session_id":"x","session_id":"y"}',
        b'{"session_id":"a\\u0000b"}',
        b'{"session_id":"x","features":{"a":1,"a":2}}',
        json.dumps({"session_id": "x" * 32000}).encode(),
        b'{"session_id":"x","stage":"S3","features":{"has_pty":NaN}}',
        b'{"session_id":"x","features":{"has_pty":1e999}}',
    ]
    with api.GatekeeperHTTPServer(("127.0.0.1", 0), api.GatekeeperHTTPHandler) as server:
        server.decision_engine = engine
        thread = Thread(target=server.serve_forever)
        thread.start()
        barrier = Barrier(100, timeout=10)

        def call(i):
            client = HTTPConnection(*server.server_address, timeout=2)
            try:
                barrier.wait()
                start = time.monotonic()
                client.request("POST", "/decide", cases[i % len(cases)])
                response = client.getresponse()
                assert b"Traceback" not in response.read()
                return response.status, time.monotonic() - start
            finally:
                client.close()

        try:
            with ThreadPoolExecutor(100) as workers:
                results = list(workers.map(call, range(100)))
            print("statuses", {code for code, _ in results}, "max seconds", max(t for _, t in results))
            assert all(400 <= code < 500 for code, _ in results)
            # The production sensor uses a separate fail-cheap network deadline.
            host, port = server.server_address
            sensor = api.GatekeeperClient(f"http://{host}:{port}", timeout=.2)
            with ThreadPoolExecutor(100) as workers:
                fallbacks = list(workers.map(lambda i: sensor.decide(str(i), features={"has_pty": "bad"}), range(100)))
            assert all(r["fail_cheap"] and r["tier"] == "T1" for r in fallbacks)
            with socket.create_connection(server.server_address, timeout=1) as client:
                start = time.monotonic()
                client.sendall(b"POST /decide HTTP/1.0\r\nContent-Length: 10\r\n\r\n{")
                assert b"408" in client.recv(512)
                print("partial seconds", time.monotonic() - start)
            with engine._connection() as conn:
                assert conn.execute("SELECT count(*) FROM decision_log").fetchone()[0] == 0
        finally:
            server.shutdown()
            thread.join()


def test_health_counts_disjoint_rejections_without_payloads(tmp_path):
    from contextlib import closing

    with api.GatekeeperHTTPServer(("127.0.0.1", 0), api.GatekeeperHTTPHandler) as server:
        server.decision_engine = api.DecisionEngine(tmp_path / "health.db")
        thread = Thread(target=server.serve_forever)
        thread.start()

        def request(body=None, length=None):
            with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                if body is None:
                    client.request("GET", "/health")
                else:
                    headers = {} if length is None else {"Content-Length": str(length)}
                    client.request("POST", "/decide", body, headers)
                response = client.getresponse()
                raw = response.read()
                assert b"private-marker" not in raw
                return response.status, raw

        try:
            initial = json.loads(request()[1])
            assert initial["rejected"] == dict.fromkeys(("400", "408", "413", "invalid_provenance"), 0)
            assert request(b"{")[0] == 400
            assert request(b"{", 5)[0] == 408
            assert request(b"", api.MAX_REQUEST_BYTES + 1)[0] == 413
            assert request(b'{"session_id":"sample","provenance":"private-marker"}')[0] == 400
            status, raw = request()
            health = json.loads(raw)
            assert status == 200
            assert health.pop("rejected") == dict.fromkeys(initial["rejected"], 1)
            assert health == {"status": "ok", "service": "gatekeeper", "version": "1.0.0",
                              "policy_profile": "DEFAULT"}
        finally:
            server.shutdown()
            thread.join()
