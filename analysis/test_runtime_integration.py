"""Sprint 8 runtime hardening & local HTTP/SQLite/proxy integration tests.

Note: These tests exercise real HTTP ThreadingHTTPServer, SQLite persistence,
PROXY v1 forwarding helpers, and Twisted-style numeric `time` payloads. When
Docker Desktop / Cowrie are stopped on the host, they do not substitute for a
live Cowrie SSH daemon connection test.
"""

from __future__ import annotations

import http.server
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from analysis.prospective_s3_pipeline import export_prospective_dataset, validate_prospective_collection
from gatekeeper.decision_api import DecisionEngine, GatekeeperClient, GatekeeperHTTPHandler
from gatekeeper.feature_extractor import normalize_event_timestamp
from gatekeeper.visitor_memory import get_masked_id, resolve_visitor_identity
from infra.proxy import format_proxy_v1, parse_proxy_v1
from sensor.run_sensor import LifecycleBridge


def test_normalize_event_timestamp_handles_twisted_epoch_time() -> None:
    """Twisted EventDispatcher float `time` values normalize cleanly to UTC ISO strings."""
    assert normalize_event_timestamp({"timestamp": "2026-12-09T10:00:00Z", "time": 1700000000.0}) == "2026-12-09T10:00:00Z"
    assert normalize_event_timestamp({"ts": "2026-12-09T10:00:01Z"}) == "2026-12-09T10:00:01Z"
    iso = normalize_event_timestamp({"time": 1733745600.25})
    assert iso.startswith("2024-12-09T12:00:00.250000+00:00")
    assert normalize_event_timestamp({}) == ""
    assert normalize_event_timestamp({"time": True}) == ""


def test_gatekeeper_restart_persistence_and_duplicate_close_over_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Snapshots & outcomes survive Gatekeeper HTTP server restart without losing or corrupting state."""
    db_path = tmp_path / "gatekeeper_restart.db"
    salt = b"sprint8-restart-salt"

    # Parse PROXY v1 ingress payload just like sensor.run_sensor.proxy_aware_data_received
    proxy_bytes = format_proxy_v1("198.51.100.45", "127.0.0.1", 55123, 2222) + b"SSH-2.0-OpenSSH_9.2\r\n"
    parsed = parse_proxy_v1(proxy_bytes)
    assert parsed is not None
    client_ip, _, remainder = parsed
    assert client_ip == "198.51.100.45"
    assert remainder == b"SSH-2.0-OpenSSH_9.2\r\n"

    monkeypatch_prefix = tmp_path / "prefix_events.jsonl"
    monkeypatch.setenv("SENSOR_PREFIX_LOG", str(monkeypatch_prefix))
    monkeypatch.setenv("SENSOR_PREFIX_JOIN_KEY", "sprint8-join-key")

    # Server Run 1: handle SSH session using Twisted-style numeric `time` fields (no `timestamp` key)
    engine1 = DecisionEngine(db_path=db_path, salt=salt)
    srv1 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GatekeeperHTTPHandler)
    srv1.decision_engine = engine1  # type: ignore[attr-defined]
    t1 = threading.Thread(target=srv1.serve_forever, daemon=True)
    t1.start()
    try:
        client1 = GatekeeperClient(base_url=f"http://127.0.0.1:{srv1.server_port}", timeout=0.2)
        bridge1 = LifecycleBridge(client=client1, provenance="LAB")
        base_epoch = 1765280000.0
        events = [
            {"eventid": "cowrie.session.connect", "session": "s8-r1", "src_ip": client_ip, "seq": 1, "time": base_epoch},
            {"eventid": "cowrie.client.version", "session": "s8-r1", "version": "SSH-2.0-OpenSSH_9.2", "seq": 2, "time": base_epoch + 1},
            {"eventid": "cowrie.client.kex", "session": "s8-r1", "kexAlgs": ["curve25519-sha256"], "seq": 3, "time": base_epoch + 2},
            {"eventid": "cowrie.login.success", "session": "s8-r1", "username": "root", "seq": 4, "time": base_epoch + 3},
            {"eventid": "cowrie.client.size", "session": "s8-r1", "width": 80, "height": 24, "seq": 5, "time": base_epoch + 4},
            {"eventid": "cowrie.session.params", "session": "s8-r1", "channel": "session", "seq": 6, "time": base_epoch + 5},
            {"eventid": "cowrie.command.input", "session": "s8-r1", "input": "whoami", "seq": 7, "time": base_epoch + 6},
            {"eventid": "cowrie.session.closed", "session": "s8-r1", "seq": 8, "time": base_epoch + 7},
        ]
        for ev in events:
            bridge1.event(ev)
        # Duplicate closed event on same session after teardown is a clean no-op
        bridge1.event({"eventid": "cowrie.session.closed", "session": "s8-r1", "seq": 8, "time": base_epoch + 7})
    except urllib.error.URLError as exc:
        if "10013" in str(exc) or "forbidden by its access permissions" in str(exc):
            pytest.skip(f"Ephemeral HTTP loopback restricted: {exc}")
        raise
    finally:
        srv1.shutdown()
        srv1.server_close()
        t1.join()

    # PrefixLog captured UTC ISO timestamps normalized from Twisted float `time`.
    prefix_lines = [json.loads(line) for line in monkeypatch_prefix.read_text(encoding="utf-8").splitlines() if line.strip()]
    event_times = [row["event_time"] for row in prefix_lines if "event" in row]
    assert event_times and all(isinstance(et, str) and et.startswith("2025-12-09") for et in event_times)

    # Server Run 2: restart DecisionEngine + HTTP server against the exact same SQLite DB
    engine2 = DecisionEngine(db_path=db_path, salt=salt)
    srv2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GatekeeperHTTPHandler)
    srv2.decision_engine = engine2  # type: ignore[attr-defined]
    t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
    t2.start()
    try:
        client2 = GatekeeperClient(base_url=f"http://127.0.0.1:{srv2.server_port}", timeout=0.2)
        # Replaying stale close / outcome to restarted Gatekeeper must not overwrite or corrupt session 1.
        dup = client2.record_s3_outcome(
            session_id="s8-r1",
            source_ip=client_ip,
            value_label=1,
            cmd_count=99,
            outcome_source="session_closed",
            outcome_event_seq=8,
            provenance="LAB",
        )
        assert dup["cmd_count"] == 1
        assert dup["outcome_status"] == "NEGATIVE"
        assert dup["value_label"] == 0
        assert dup["duplicate_events_ignored"] >= 1

        # Malformed non-dict JSON payload returns HTTP 400 cleanly instead of unhandled 500
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv2.server_port}/decide",
            data=b"[]",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as http_err:
            urllib.request.urlopen(req, timeout=2.0)
        assert http_err.value.code == 400
    finally:
        srv2.shutdown()
        srv2.server_close()
        t2.join()

    snap = engine2.get_s3_snapshot("s8-r1", include_outcome=True)
    assert snap is not None
    assert snap["decision_timestamp"]
    assert snap["features"]["cnt_session_params"] == 1
    assert "cnt_command_input" not in snap["features"]
    assert client_ip not in json.dumps(snap)

    manifest = export_prospective_dataset(db_path, tmp_path / "export_s8")
    assert manifest["eligible_rows"] == 1
    assert manifest["validation"]["passed"] is True


def test_sensor_shutdown_flushes_open_sessions_and_http_retries_outcomes(tmp_path: Path) -> None:
    """Sensor shutdown records open S3/auth sessions safely; GatekeeperClient retries transient outcome HTTP failures."""
    db_path = tmp_path / "shutdown_flush.db"
    engine = DecisionEngine(db_path=db_path, salt=b"sprint8-flush")

    bridge = LifecycleBridge(client=engine, provenance="LAB")
    # Active session 1: reached S3 snapshot + 1 command, still open at sensor shutdown
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "open-s3", "src_ip": "198.51.100.60", "seq": 1},
        {"eventid": "cowrie.login.success", "session": "open-s3", "username": "root", "seq": 2},
        {"eventid": "cowrie.session.params", "session": "open-s3", "channel": "session", "seq": 3},
        {"eventid": "cowrie.command.input", "session": "open-s3", "input": "pwd", "seq": 4},
    ):
        bridge.event(ev)

    # Active session 2: authenticated without S3 boundary yet at shutdown
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "open-auth", "src_ip": "198.51.100.61", "seq": 1},
        {"eventid": "cowrie.login.success", "session": "open-auth", "username": "root", "seq": 2},
    ):
        bridge.event(ev)

    flushed = bridge.flush_interrupted_sessions(reason="sensor_shutdown")
    assert flushed == 2
    assert len(bridge.sessions) == 0

    out_s3 = engine.get_s3_outcome("open-s3")
    assert out_s3 is not None
    assert out_s3["outcome_status"] == "INCOMPLETE"
    assert out_s3["value_label"] is None
    assert out_s3["interrupted"] == 1
    assert out_s3["observation_complete"] == 0

    out_auth = engine.get_s3_outcome("open-auth")
    assert out_auth is not None
    assert out_auth["s3_snapshot_status"] == "MISSING_S3_BOUNDARY"
    assert out_auth["missing_reason"] == "sensor_shutdown"

    rep = validate_prospective_collection(db_path)
    assert rep["passed"] is True
    assert rep["eligible_for_evaluation"] == 0
    assert rep["outcomes"]["interrupted_sessions"] == 1
    assert rep["missing_boundary_reasons"] == {"sensor_shutdown": 1}

    # Transient HTTP outage: first outcome POST fails with 503/HTTPError, retry succeeds.
    attempts = {"count": 0}

    class FlakyOnceHandler(GatekeeperHTTPHandler):
        def do_POST(self) -> None:
            attempts["count"] += 1
            if attempts["count"] == 1 and self.path == "/record_s3_outcome":
                self.send_response(503)
                self.end_headers()
                return
            super().do_POST()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FlakyOnceHandler)
    srv.decision_engine = engine  # type: ignore[attr-defined]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        client = GatekeeperClient(base_url=f"http://127.0.0.1:{srv.server_port}", timeout=0.2)
        res = client.record_s3_outcome(
            session_id="retry-sess",
            source_ip="198.51.100.70",
            value_label=0,
            cmd_count=1,
            distinct_cmd_count=1,
            outcome_source="session_closed",
            provenance="LAB",
        )
        assert attempts["count"] == 2
        assert res["outcome_status"] == "NEGATIVE"
    except urllib.error.URLError as exc:
        if "10013" in str(exc) or "forbidden by its access permissions" in str(exc):
            pytest.skip(f"Ephemeral HTTP loopback restricted: {exc}")
        raise
    finally:
        srv.shutdown()
        srv.server_close()
        th.join()

    # When Gatekeeper is completely unreachable, decide() stays fail-cheap at current/T1.
    down_client = GatekeeperClient(base_url="http://127.0.0.1:1", timeout=0.2)
    fail_resp = down_client.decide(session_id="down-sess", source_ip="198.51.100.71", stage="S3", provenance="LAB")
    assert fail_resp["fail_cheap"] is True
    assert fail_resp["tier"] == "T1"


def test_missing_source_ip_isolated_from_localhost_and_other_sessions(tmp_path: Path) -> None:
    """Missing or blank src_ip gets session-scoped identity, never aliases 127.0.0.1 or shares visitor memory."""
    db_path = tmp_path / "identity_isolation.db"
    salt = b"sprint81-id-salt"
    engine = DecisionEngine(db_path=db_path, salt=salt, lab_mode=False)
    # Seed budget slots so discretionary escalation could trigger if memory leaked.
    for i in range(15):
        engine.decide(session_id=f"seed_{i}", source_ip=f"192.0.2.{i + 1}", stage="S1")

    localhost_mask = get_masked_id("127.0.0.1", salt)

    # Direct helper checks for None, empty, whitespace, missing prefix, and valid/PROXY IPs
    k_none, attr_none = resolve_visitor_identity(None, "s-none")
    k_empty, attr_empty = resolve_visitor_identity("", "s-empty")
    k_space, attr_space = resolve_visitor_identity("   ", "s-space")
    assert (attr_none, attr_empty, attr_space) == (False, False, False)
    assert len({k_none, k_empty, k_space, "127.0.0.1"}) == 4

    k_local, attr_local = resolve_visitor_identity("127.0.0.1", "s-local")
    assert (k_local, attr_local) == ("127.0.0.1", True)

    bridge = LifecycleBridge(client=engine, provenance="LAB")

    # Session 1: missing src_ip completely, PTY -> escalates to T2 via S3 corroboration, closes cleanly.
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "missing-ip-1", "seq": 1},
        {"eventid": "cowrie.login.success", "session": "missing-ip-1", "username": "root", "seq": 2},
        {"eventid": "cowrie.client.size", "session": "missing-ip-1", "width": 80, "height": 24, "seq": 3},
        {"eventid": "cowrie.session.params", "session": "missing-ip-1", "channel": "session", "seq": 4},
        {"eventid": "cowrie.session.closed", "session": "missing-ip-1", "seq": 5},
    ):
        bridge.event(ev)

    # Session 2: empty/whitespace src_ip -> must NOT inherit T2 or share visitor_id with Session 1.
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "missing-ip-2", "src_ip": "   ", "seq": 1},
        {"eventid": "cowrie.login.success", "session": "missing-ip-2", "username": "root", "seq": 2},
        {"eventid": "cowrie.session.params", "session": "missing-ip-2", "channel": "session", "seq": 3},
        {"eventid": "cowrie.session.closed", "session": "missing-ip-2", "seq": 4},
    ):
        bridge.event(ev)

    snap1 = engine.get_s3_snapshot("missing-ip-1", include_outcome=True)
    snap2 = engine.get_s3_snapshot("missing-ip-2", include_outcome=True)
    assert snap1 is not None and snap2 is not None
    assert snap1["identity_status"] == "MISSING_SOURCE_IP"
    assert snap2["identity_status"] == "MISSING_SOURCE_IP"
    assert snap1["visitor_id"] != localhost_mask
    assert snap2["visitor_id"] != localhost_mask
    assert snap1["visitor_id"] != snap2["visitor_id"]
    assert snap2["selected_tier"] == "T1"  # Never inherited T2 from Session 1!

    # Persistent visitors table must remain completely uncontaminated for 127.0.0.1 and missing-ip sentinels.
    local_profile = engine.memory.get_visitor("127.0.0.1")
    assert local_profile["n_sessions"] == 0
    assert local_profile["highest_tier_served"] == "T1"

    # Valid explicit localhost & PROXY-forwarded IPv4/IPv6 sessions remain ATTRIBUTED and eligible.
    proxy6 = parse_proxy_v1(format_proxy_v1("2001:db8::10", "::1", 50000, 2222) + b"SSH-2.0-Test\r\n")
    assert proxy6 is not None
    v6_ip = proxy6[0]
    for ev in (
        {"eventid": "cowrie.session.connect", "session": "valid-proxy-v6", "src_ip": v6_ip, "seq": 1},
        {"eventid": "cowrie.login.success", "session": "valid-proxy-v6", "username": "root", "seq": 2},
        {"eventid": "cowrie.session.params", "session": "valid-proxy-v6", "channel": "session", "seq": 3},
        {"eventid": "cowrie.session.closed", "session": "valid-proxy-v6", "seq": 4},
    ):
        bridge.event(ev)

    snap_v6 = engine.get_s3_snapshot("valid-proxy-v6", include_outcome=True)
    assert snap_v6 is not None
    assert snap_v6["identity_status"] == "ATTRIBUTED"
    assert snap_v6["visitor_id"] == get_masked_id(v6_ip, salt)

    manifest = export_prospective_dataset(db_path, tmp_path / "export_s81")
    assert manifest["eligible_rows"] == 1
    assert manifest["excluded_reasons"]["unattributed_identity:MISSING_SOURCE_IP"] == 2
    assert manifest["validation"]["unattributed_identity_count"] == 2
    assert manifest["validation"]["passed"] is True
