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
