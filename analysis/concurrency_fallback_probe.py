"""Measure loopback decision API latency separately from deadline-limited client fallback."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import urlopen

from analysis.concurrency_probe import summary
from gatekeeper.decision_api import GatekeeperClient

HOST = "127.0.0.1"


def deadline():
    path = Path(__file__).resolve().parents[1] / "sensor/run_sensor.py"
    tree = ast.parse(path.read_text(encoding="utf8"))
    values = [ast.literal_eval(arg.value) for call in ast.walk(tree)
              if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "GatekeeperClient"
              for arg in call.keywords if arg.arg == "timeout"]
    value, = values
    return value


def summarize(samples, limit_ms):
    return {**summary(samples), "over_deadline": sum(ms > limit_ms for ms in samples)}


def measure(n):
    limit = deadline()
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    url = f"http://{HOST}:{port}"
    args = ["-m", "gatekeeper.decision_api", "--host", HOST, "--port", str(port), "--lab-mode", "--db", "probe.sqlite"]
    with tempfile.TemporaryDirectory() as tmp:
        import os
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.Popen([sys.executable, *args], cwd=tmp, env={**os.environ, "PYTHONPATH": str(root)},
                                stdout=subprocess.DEVNULL)
        try:
            until = time.monotonic() + 20
            while True:
                try:
                    with urlopen(url + "/health", timeout=1):
                        break
                except OSError:
                    if proc.poll() is not None or time.monotonic() > until:
                        raise
                    time.sleep(.05)
            report = {}
            for mode, timeout in (("round_trip", 5), ("sensor_client", limit)):
                samples = []
                for repeat in range(3):
                    barrier = threading.Barrier(n)
                    def request(i):
                        client = GatekeeperClient(url, timeout=timeout)
                        barrier.wait()
                        start = time.perf_counter()
                        row = client.decide(f"{mode}-{repeat}-{i}", HOST, "S1", provenance="LAB")
                        return {"ms": (time.perf_counter()-start)*1000,
                                "network_fallback": row.get("visitor_id") == "vis_network_fallback",
                                "tier": row["tier"]}
                    with ThreadPoolExecutor(n) as pool:
                        samples.extend(pool.map(request, range(n)))
                good = [s["ms"] for s in samples if not s["network_fallback"]]
                report[mode] = {"requests": samples, "network_fallback_T1": sum(
                    s["network_fallback"] and s["tier"] == "T1" for s in samples)}
                if mode == "round_trip" and good:
                    report[mode].update(summarize(good, limit*1000))
            return dict(host=HOST, clients=n, repeats=3, deadline_ms=limit*1000,
                        command="python " + " ".join(args), scope="Decision API only; separate deadline-limited sensor client calls", **report)
        finally:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.clients < 1:
        parser.error("clients must be positive")
    data = measure(args.clients)
    with args.output.open("x") as stream:
        json.dump(data, stream, indent=2)
    print({k:v for k,v in data["round_trip"].items() if k != "requests"}, data["sensor_client"]["network_fallback_T1"])
