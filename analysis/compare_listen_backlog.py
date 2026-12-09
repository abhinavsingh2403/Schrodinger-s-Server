"""Compare TCP connect time on identical loopback bursts with two listen queues."""
import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory

from analysis.concurrency_fallback_probe import HOST, deadline
from analysis.gatekeeper_latency_profile import profile


def condense(report):
    slow = report["over_deadline"]
    return {"connect_ms": report["phases"]["connect"], "round_trip_ms": report["phases"]["total"],
            "connect_over_deadline": sum(row["connect"] > deadline()*1000 for row in slow),
            "round_trip_over_deadline": len(slow)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("condition", choices=("before", "after"))
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.condition == "before":
        runs = []
        for _ in range(3):
            raw = subprocess.check_output([sys.executable, "-m", "analysis.gatekeeper_latency_profile"])
            runs.append(condense(json.loads(raw)))
        data = {"os": platform.platform(), "host": HOST, "clients": 8, "repeats_per_run": 3,
                "deadline_ms": deadline()*1000, "commands": [
                    "python -m analysis.compare_listen_backlog before baseline.json",
                    "python -m analysis.compare_listen_backlog after baseline.json --output results/cost/concurrency_backlog_compare.json"],
                "before": {"queue": ThreadingHTTPServer.request_queue_size, "runs": runs}}
        target = args.baseline
    else:
        from gatekeeper.decision_api import GatekeeperHTTPServer
        if args.output is None:
            parser.error("--output is required for after")
        data = json.loads(args.baseline.read_text())
        with TemporaryDirectory() as tmp:
            runs = [condense(profile(Path(tmp)/f"{i}.sqlite", GatekeeperHTTPServer)) for i in range(3)]
        data["after"] = {"queue": GatekeeperHTTPServer.request_queue_size, "runs": runs}
        target = args.output
    with target.open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")
    print(json.dumps(data[args.condition]))


if __name__ == "__main__":
    main()
