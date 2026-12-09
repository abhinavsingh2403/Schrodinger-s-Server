"""Attribute loopback decision latency using same-clock client and handler timestamps."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread, local
from time import perf_counter
from unittest.mock import patch

from analysis.concurrency_fallback_probe import HOST, deadline
from analysis.concurrency_probe import summary
from gatekeeper.decision_api import DecisionEngine, GatekeeperHTTPHandler


def profile(db, server_type=ThreadingHTTPServer):
    engine = DecisionEngine(db_path=db, lab_mode=True)
    state = local()
    traces = {}

    class Handler(GatekeeperHTTPHandler):
        def handle_one_request(self):
            state.row = {"handler_start": perf_counter()}
            super().handle_one_request()

    def timed(method, name):
        def call(*args, **kwargs):
            start = perf_counter()
            try:
                return method(*args, **kwargs)
            finally:
                state.row[name] = (perf_counter() - start) * 1000
        return call

    connect = engine._connection
    decide = engine.decide

    @contextmanager
    def transaction():
        start = perf_counter()
        with connect() as conn:
            yield conn
        state.row["log_and_connection"] = (perf_counter() - start) * 1000 - state.row["budget"]

    def decision(**kwargs):
        row = state.row
        row["parse"] = (perf_counter() - row["handler_start"]) * 1000
        result = decide(**kwargs)
        if result["fail_cheap"]:
            raise RuntimeError("engine fallback during profile")
        row["decision_end"] = perf_counter()
        traces[kwargs["session_id"]] = row
        return result

    with server_type((HOST, 0), Handler) as server:
        server.decision_engine = engine
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with (patch.object(engine, "decide", decision),
                  patch.object(engine, "_connection", transaction),
                  patch.object(engine.memory, "get_visitor", timed(engine.memory.get_visitor, "memory_read")),
                  patch.object(engine.budget, "apply", timed(engine.budget.apply, "budget"))):
                rows = []
                for repeat in range(3):
                    barrier = Barrier(8)

                    def request(i):
                        sid = f"{repeat}-{i}"
                        body = json.dumps(dict(session_id=sid, source_ip=HOST, stage="S1", provenance="LAB"))
                        client = HTTPConnection(*server.server_address, timeout=5)
                        try:
                            barrier.wait()
                            start = perf_counter()
                            client.connect()
                            connected = perf_counter()
                            client.request("POST", "/decide", body, {"Content-Type": "application/json"})
                            result = json.loads(client.getresponse().read())
                            end = perf_counter()
                        finally:
                            client.close()
                        assert result["session_id"] == sid
                        trace = traces[sid]
                        return dict(connect=(connected-start)*1000,
                                    pre_handler=(trace["handler_start"]-start)*1000,
                                    response=(end-trace["decision_end"])*1000,
                                    total=(end-start)*1000,
                                    **{k: trace[k] for k in ("parse", "memory_read", "budget", "log_and_connection")})
                    with ThreadPoolExecutor(8) as pool:
                        rows.extend(pool.map(request, range(8)))
        finally:
            server.shutdown()
            thread.join()
    return {"phases": {key: summary([r[key] for r in rows]) for key in rows[0]},
            "over_deadline": [r for r in rows if r["total"] > deadline()*1000],
            "memory_writes": 0}


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        print(json.dumps(profile(Path(folder)/"profile.db"), indent=2))
