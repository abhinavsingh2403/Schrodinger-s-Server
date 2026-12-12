"""Run the loopback Compose lab through SSH and its dashboard, then tear it down."""
import argparse
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time

from harness.attackers.interactive import INTERACTIVE_COMMANDS

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "-p", "schrodinger-final", "-f", "infra/docker-compose.yml"]
PS = COMPOSE + ["ps", "--format", "json"]
ROUTES = "/ /mission /session /visitors /deception /ml /evidence /cost /replay /detector /lab /research".split()
SERVICES = {"edge", "gatekeeper", "dashboard", "sensor"}
HOST = "127.0.0.1"


def parse_ps(text):
    """Compose releases emit either an array or one JSON object per line."""
    if text.lstrip().startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def healthy(rows):
    return {r["Service"] for r in rows} == SERVICES and all(
        r["State"] == "running" and r["Health"] == "healthy" for r in rows
    )


def loopback_only(rows):
    ports = set()
    for row in rows:
        for item in row.get("Publishers") or []:
            if item.get("PublishedPort"):
                if row["Service"] != "edge" or item.get("URL") != HOST:
                    return False
                ports.add((int(item["PublishedPort"]), int(item["TargetPort"]), item["Protocol"]))
    return ports == {(2222, 2222, "tcp"), (8080, 8080, "tcp")}


def run(command, timeout=120):
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                          check=True, timeout=timeout).stdout


def get(path):
    with closing(HTTPConnection(HOST, 8080, timeout=5)) as client:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise ValueError(f"{path} returned HTTP {response.status}")
        return response.read()


def sessions():
    return {row["session_id"] for row in json.loads(get("/api/sessions"))["sessions"]}


def wait_ready():
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        rows = parse_ps(run(PS, timeout=max(.1, deadline - time.monotonic())))
        if healthy(rows):
            return rows
        time.sleep(1)
    raise TimeoutError("services did not become healthy within 120 seconds")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-build", action="store_true", help="Start existing images")
    parser.add_argument("--no-up", action="store_true", help="Check a running stack, then tear down")
    parser.add_argument("--purge", action="store_true", help="Remove project volumes on teardown")
    args = parser.parse_args(argv)
    up = COMPOSE + ["up", "-d", "--no-build" if args.no_build else "--build"]
    down = COMPOSE + ["down"] + (["-v"] if args.purge else [])
    ssh = [sys.executable, "-m", "harness.attackers.interactive", "--host", HOST,
           "--port", "2222", "--username", "root"]
    if args.dry_run:
        if not args.no_up:
            print(shlex.join(up))
        print(shlex.join(PS), "(wait for health and check published ports)")
        print("GET /api/sessions")
        print(shlex.join(ssh))
        for path in ROUTES + ["/api/gatekeeper/health", "/api/sessions"]:
            print(f"GET http://{HOST}:8080{path}")
        print(shlex.join(down))
        return 0

    failed = False
    step = "Compose startup"
    try:
        if not args.no_up:
            run(up, timeout=600)
        step = "service health"
        rows = wait_ready()
        print("PASS all services healthy")
        step = "published ports"
        if not loopback_only(rows):
            raise ValueError("unexpected port mapping")
        print("PASS loopback-only ports 2222 and 8080")
        step = "initial sessions"
        before = sessions()
        step = "interactive SSH"
        run(ssh)
        print("PASS interactive SSH")
        step = "dashboard routes"
        for path in ROUTES:
            get(path)
        print(f"PASS {len(ROUTES)} dashboard routes HTTP 200")
        step = "gatekeeper health"
        health = json.loads(get("/api/gatekeeper/health"))
        if health.get("status") != "ONLINE" or health.get("service") != "gatekeeper":
            raise ValueError("dashboard probe did not confirm gatekeeper health")
        print("PASS gatekeeper /health via dashboard ONLINE")
        step = "new sessions"
        created = len(sessions() - before)
        if created < len(INTERACTIVE_COMMANDS):
            raise ValueError(f"only {created} new sessions")
        print(f"PASS {created} new dashboard sessions")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        print(f"FAIL {step}: {exc}")
        failed = True
    finally:
        try:
            run(down)
            print("PASS Compose down")
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"FAIL Compose down: {exc}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
