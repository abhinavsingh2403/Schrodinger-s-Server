"""Loopback-only Cowrie launcher with real lifecycle hooks; upstream stays untouched.

Run in the pinned WSL environment with --state-dir pointing to Cowrie state.
S1 follows NEWKEYS, S2 follows each logged auth result, S3 follows session.params.
The synchronous local decision timeout is 200 ms; unavailable service stays cheap.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import sys
import threading
from urllib.parse import urlparse
from gatekeeper.decision_api import GatekeeperClient
from gatekeeper.feature_extractor import SessionFeatureExtractor, normalize_event_timestamp
from gatekeeper.visitor_memory import resolve_visitor_identity


class LifecycleBridge:
    """Keep one decision state per SSH transport, including pre-authentication events."""
    def __init__(self, client, personas=None, provenance='LAB'):
        from sensor.adaptive_server import PersonaManager
        self.client = client
        self.personas = personas or PersonaManager()
        self.provenance = provenance
        from sensor.prefix_log import PrefixLog
        self.prefix = PrefixLog(os.getenv("SENSOR_PREFIX_LOG"))
        self.sessions = {}
        self._interrupted_transports = {}
        self._lock = threading.RLock()

    def mark_transport_interrupted(self, sid: str, reason: str) -> None:
        """Record an abrupt or timed-out Twisted transport disconnect for sid."""
        if not sid:
            return
        with self._lock:
            self._interrupted_transports[str(sid)] = str(reason or "connection_lost")

    def _notify_missing_s3(self, adapter, sid: str, reason: str) -> None:
        engine = getattr(adapter, 'decision_engine', None) or self.client
        recorder = getattr(engine, 'record_s3_missing_snapshot', None)
        if callable(recorder):
            try:
                recorder(
                    session_id=str(sid),
                    source_ip=adapter.visitor_ip,
                    reason=reason,
                    tier_served=adapter.current_tier,
                    provenance=getattr(adapter, 'provenance', self.provenance),
                )
            except Exception:
                pass

    def _notify_post_s3_outcome(self, adapter, sid: str, summary: dict) -> None:
        engine = getattr(adapter, 'decision_engine', None) or self.client
        recorder = getattr(engine, 'record_s3_outcome', None)
        if callable(recorder):
            try:
                recorder(
                    session_id=str(sid),
                    source_ip=adapter.visitor_ip,
                    value_label=summary['value_label'],
                    tier_served=adapter.current_tier,
                    cmd_count=summary['cmd_count'],
                    has_transfer=summary['has_transfer'],
                    has_tcpip=summary['has_tcpip'],
                    outcome_source='post_s3_event',
                    distinct_cmd_count=summary['distinct_cmd_count'],
                    post_s3_event_count=summary['post_s3_event_count'],
                    observation_complete=summary['observation_complete'],
                    interrupted=summary['interrupted'],
                    provenance=adapter.provenance,
                    outcome_event_seq=summary['event_seq'],
                    duplicate_events_ignored=summary['duplicate_events_ignored'],
                    closed_at_utc=None,
                    outcome_status=summary['outcome_status'],
                )
            except Exception:
                pass

    @staticmethod
    def _is_interrupted_close(event: dict) -> bool:
        if bool(event.get('interrupted')) or bool(event.get('premature')):
            return True
        if event.get('clean_close') is False:
            return True
        reason = str(event.get('reason') or event.get('close_reason') or '').strip().lower()
        return reason in (
            'timeout',
            'aborted',
            'error',
            'killed',
            'connection_lost',
            'eof_before_close',
            'interrupted',
        )

    def event(self, event):
        from sensor.adaptive_server import AdaptiveSessionAdapter
        sid = event.get('session')
        if not sid:
            return
        name = event.get('eventid')
        cmd_input = None
        close_payload = None
        eval_payload = None
        pre_s3_eval = None
        missing_s3_notify = None
        post_s3_outcome_payload = None
        with self._lock:
            if name == 'cowrie.session.connect' and sid not in self.sessions:
                resolved_ip, _ = resolve_visitor_identity(event.get('src_ip'), str(sid))
                self.sessions[sid] = (AdaptiveSessionAdapter(resolved_ip, str(sid),
                    self.client, self.personas, provenance=self.provenance), SessionFeatureExtractor())
            if sid not in self.sessions:
                return
            adapter, extractor = self.sessions[sid]
            if name == 'cowrie.command.input' and not extractor.has_frozen_s3_snapshot():
                fallback_snap = extractor.consume_s3_fallback_snapshot()
                if fallback_snap is not None:
                    pre_s3_eval = (
                        adapter,
                        'S3',
                        fallback_snap['features'],
                        fallback_snap['event_seq'],
                        fallback_snap['boundary_event'],
                        fallback_snap['ordering_guarantee'],
                    )
                else:
                    missing_reason = extractor.mark_missing_s3_boundary('command_before_s3_boundary')
                    missing_s3_notify = (adapter, str(sid), missing_reason)
            elif name in ('cowrie.session.file_download', 'cowrie.session.file_upload', 'cowrie.direct-tcpip.request') and not extractor.has_frozen_s3_snapshot():
                fallback_snap = extractor.consume_s3_fallback_snapshot()
                if fallback_snap is not None:
                    pre_s3_eval = (
                        adapter,
                        'S3',
                        fallback_snap['features'],
                        fallback_snap['event_seq'],
                        fallback_snap['boundary_event'],
                        fallback_snap['ordering_guarantee'],
                    )
            self.prefix.append(sid, event=name, event_time=normalize_event_timestamp(event) or None)
            adapter.prefix_log = self.prefix
            prev_post_events = extractor.post_s3_event_count
            prev_dups = extractor.post_s3_duplicate_events_ignored
            extractor.ingest_event(event)
            is_dup_post_event = extractor.post_s3_duplicate_events_ignored > prev_dups and extractor.post_s3_event_count == prev_post_events
            if name in ('cowrie.login.success', 'cowrie.login.failed'):
                eval_payload = (
                    adapter,
                    'S2',
                    extractor.extract_stage_features('S2'),
                    extractor.event_seq,
                    name,
                    'INTERNAL_MONOTONIC_SEQ' if extractor.external_seq_valid else 'ORDERING_UNVERIFIED',
                )
            elif name == 'cowrie.session.params':
                snap = extractor.capture_s3_snapshot(boundary_event=name)
                if snap is not None:
                    eval_payload = (
                        adapter,
                        'S3',
                        snap['features'],
                        snap['event_seq'],
                        snap['boundary_event'],
                        snap['ordering_guarantee'],
                    )
                else:
                    missing_reason = extractor.get_missing_s3_reason() or 'post_command_before_s3_boundary'
                    missing_s3_notify = (adapter, str(sid), missing_reason)
            elif name == 'cowrie.command.input':
                if not is_dup_post_event:
                    cmd_input = str(event.get('input', ''))
                if extractor.has_frozen_s3_snapshot():
                    post_s3_outcome_payload = (
                        adapter,
                        str(sid),
                        extractor.get_post_s3_outcome_summary(closed=False, interrupted=False),
                    )
            elif name in ('cowrie.session.file_download', 'cowrie.session.file_upload', 'cowrie.direct-tcpip.request'):
                if extractor.has_frozen_s3_snapshot():
                    post_s3_outcome_payload = (
                        adapter,
                        str(sid),
                        extractor.get_post_s3_outcome_summary(closed=False, interrupted=False),
                    )
            elif name == 'cowrie.session.closed':
                if not extractor.has_frozen_s3_snapshot():
                    fallback_snap = extractor.consume_s3_fallback_snapshot()
                    if fallback_snap is not None:
                        pre_s3_eval = (
                            adapter,
                            'S3',
                            fallback_snap['features'],
                            fallback_snap['event_seq'],
                            fallback_snap['boundary_event'],
                            fallback_snap['ordering_guarantee'],
                        )
                    elif extractor.auth_success:
                        missing_reason = extractor.mark_missing_s3_boundary('no_s3_boundary_before_close')
                        missing_s3_notify = (adapter, str(sid), missing_reason)
                transport_interrupt_reason = self._interrupted_transports.pop(str(sid), None)
                interrupted = self._is_interrupted_close(event) or (transport_interrupt_reason is not None)
                close_payload = (
                    adapter,
                    extractor.get_post_s3_outcome_summary(closed=True, interrupted=interrupted),
                )
                del self.sessions[sid]

        if pre_s3_eval is not None:
            tgt_adapter, stage, features, event_seq, boundary, ordering = pre_s3_eval
            tgt_adapter._evaluate_stage(
                stage,
                features,
                event_seq=event_seq,
                boundary_event=boundary,
                ordering_guarantee=ordering,
            )
        if missing_s3_notify is not None:
            self._notify_missing_s3(*missing_s3_notify)
        if eval_payload is not None:
            tgt_adapter, stage, features, event_seq, boundary, ordering = eval_payload
            tgt_adapter._evaluate_stage(
                stage,
                features,
                event_seq=event_seq,
                boundary_event=boundary,
                ordering_guarantee=ordering,
            )
        if cmd_input is not None:
            adapter.on_command_received(cmd_input)
        if post_s3_outcome_payload is not None:
            self._notify_post_s3_outcome(*post_s3_outcome_payload)
        if close_payload is not None:
            closed_adapter, close_summary = close_payload
            closed_adapter.on_session_closed(
                value_label=close_summary['value_label'],
                has_transfer=close_summary['has_transfer'],
                has_tcpip=close_summary['has_tcpip'],
                distinct_cmd_count=close_summary['distinct_cmd_count'],
                cmd_count=close_summary['cmd_count'],
                post_s3_event_count=close_summary['post_s3_event_count'],
                observation_complete=close_summary['observation_complete'],
                interrupted=close_summary['interrupted'],
                outcome_event_seq=close_summary['event_seq'],
                duplicate_events_ignored=close_summary['duplicate_events_ignored'],
                closed_at_utc=None,
                outcome_status=close_summary['outcome_status'],
            )

    def flush_interrupted_sessions(self, reason: str = 'sensor_shutdown') -> int:
        """Persist open post-S3 sessions as INCOMPLETE (or MISSING_S3_BOUNDARY) on shutdown."""
        with self._lock:
            pending = list(self.sessions.items())
            self.sessions.clear()
        flushed = 0
        for sid, (adapter, extractor) in pending:
            if extractor.has_frozen_s3_snapshot():
                summary = extractor.get_post_s3_outcome_summary(closed=False, interrupted=True)
                self._notify_post_s3_outcome(
                    adapter,
                    str(sid),
                    {**summary, 'outcome_status': 'INCOMPLETE', 'interrupted': 1, 'observation_complete': 0},
                )
                flushed += 1
            elif extractor.auth_success:
                missing_reason = extractor.mark_missing_s3_boundary(reason)
                self._notify_missing_s3(adapter, str(sid), missing_reason)
                flushed += 1
        return flushed

    def stage(self, sid, stage, boundary_event=None):
        missing_s3_notify = None
        with self._lock:
            if sid not in self.sessions:
                return
            adapter, extractor = self.sessions[sid]
            if stage == 'S3':
                snap = extractor.capture_s3_snapshot(boundary_event=boundary_event or 'cowrie.session.params')
                if snap is None:
                    missing_reason = extractor.get_missing_s3_reason() or 'post_command_before_s3_boundary'
                    missing_s3_notify = (adapter, str(sid), missing_reason)
                else:
                    features = snap['features']
                    event_seq = snap['event_seq']
                    boundary = snap['boundary_event']
                    ordering = snap['ordering_guarantee']
            else:
                features = extractor.extract_stage_features(stage)
                event_seq = extractor.event_seq if extractor.event_seq >= 1 else None
                boundary = boundary_event or extractor.last_event_id or stage
                ordering = (
                    'INTERNAL_MONOTONIC_SEQ'
                    if (event_seq is not None and extractor.external_seq_valid)
                    else 'ORDERING_UNVERIFIED'
                )
        if missing_s3_notify is not None:
            self._notify_missing_s3(*missing_s3_notify)
            return
        adapter._evaluate_stage(
            stage,
            features,
            event_seq=event_seq,
            boundary_event=boundary,
            ordering_guarantee=ordering,
        )


def install(bridge):
    """Wrap verified pinned entry points before Twisted constructs its service."""
    from cowrie.core.events import EventDispatcher
    from cowrie.ssh.transport import HoneyPotSSHTransport
    from sensor import adaptive_server
    original_dispatch = EventDispatcher.dispatch
    original_newkeys = HoneyPotSSHTransport.ssh_NEWKEYS
    original_data_received = getattr(HoneyPotSSHTransport, "dataReceived", None)
    original_connection_made = getattr(HoneyPotSSHTransport, "connectionMade", None)
    original_emit_connect = getattr(HoneyPotSSHTransport, "_emit_connect", None)
    original_connection_lost = getattr(HoneyPotSSHTransport, "connectionLost", None)
    original_timeout_connection = getattr(HoneyPotSSHTransport, "timeoutConnection", None)
    original_send_disconnect = getattr(HoneyPotSSHTransport, "sendDisconnect", None)
    original_receive_error = getattr(HoneyPotSSHTransport, "receiveError", None)

    def proxy_aware_emit_connect(self, *args, **kwargs):
        if getattr(self, "_suppress_connect_once", False):
            self._suppress_connect_once = False
            return None
        if original_emit_connect is not None:
            return original_emit_connect(self, *args, **kwargs)
        return None

    def proxy_aware_connection_made(self, *args, **kwargs):
        self._deferred_proxy_connect = False
        self._suppress_connect_once = False
        try:
            peer = getattr(self.transport, "getPeer", lambda: None)()
            peer_ip = getattr(peer, "host", "")
            from infra.proxy import is_trusted_proxy
            if is_trusted_proxy(peer_ip) and original_emit_connect is not None and original_data_received is not None:
                self._suppress_connect_once = True
                self._deferred_proxy_connect = True
        except Exception:
            adaptive_server.logger.exception("Error inspecting peer in connectionMade")
        if original_connection_made is not None:
            return original_connection_made(self, *args, **kwargs)
        return None

    def proxy_aware_data_received(self, data):
        # On first incoming bytes from a trusted proxy, parse PROXY v1 BEFORE
        # emitting cowrie.session.connect so the real client IP binds to the session.
        if not getattr(self, "_proxy_checked", False):
            try:
                peer = getattr(self.transport, "getPeer", lambda: None)()
                peer_ip = getattr(peer, "host", "")
                from infra.proxy import is_trusted_proxy, parse_proxy_v1
                if is_trusted_proxy(peer_ip):
                    buf = getattr(self, "_proxy_buf", b"") + data
                    if (
                        (b"PROXY ".startswith(buf) or buf.startswith(b"PROXY "))
                        and b"\r\n" not in buf
                        and len(buf) < 128
                    ):
                        self._proxy_buf = buf
                        return None
                    self._proxy_checked = True
                    self._proxy_buf = b""
                    parsed = parse_proxy_v1(buf)
                    remainder = buf
                    if parsed:
                        real_ip, real_port, remainder = parsed
                        from twisted.internet.address import IPv4Address, IPv6Address
                        addr_cls = IPv6Address if ":" in real_ip else IPv4Address
                        self.transport.getPeer = lambda rip=real_ip, rport=real_port, cls=addr_cls: cls("TCP", rip, rport)
                    if getattr(self, "_deferred_proxy_connect", False):
                        self._deferred_proxy_connect = False
                        if original_emit_connect is not None:
                            original_emit_connect(self)
                    if remainder and original_data_received:
                        return original_data_received(self, remainder)
                    return None
                self._proxy_checked = True
            except Exception:
                self._proxy_checked = True
                adaptive_server.logger.exception("Error parsing proxy protocol header")
                if getattr(self, "_deferred_proxy_connect", False):
                    self._deferred_proxy_connect = False
                    if original_emit_connect is not None:
                        original_emit_connect(self)
        if original_data_received:
            return original_data_received(self, data)

    def proxy_aware_timeout_connection(self, *args, **kwargs):
        self._interrupted_close_reason = "timeout"
        if original_timeout_connection is not None:
            return original_timeout_connection(self, *args, **kwargs)
        return None

    def proxy_aware_send_disconnect(self, reason, desc, *args, **kwargs):
        if reason != 11:  # SSH_DISCONNECT_BY_APPLICATION
            self._interrupted_close_reason = "aborted"
        if original_send_disconnect is not None:
            return original_send_disconnect(self, reason, desc, *args, **kwargs)
        return None

    def proxy_aware_receive_error(self, reasonCode, description, *args, **kwargs):
        if reasonCode == 11:  # SSH_DISCONNECT_BY_APPLICATION
            self._clean_disconnect_received = True
        if original_receive_error is not None:
            return original_receive_error(self, reasonCode, description, *args, **kwargs)
        return None

    def proxy_aware_connection_lost(self, reason=None, *args, **kwargs):
        if getattr(self, "_deferred_proxy_connect", False):
            self._deferred_proxy_connect = False
            if original_emit_connect is not None and getattr(self, "transport", None) is not None:
                try:
                    original_emit_connect(self)
                except Exception:
                    adaptive_server.logger.exception("Error flushing deferred proxy connect on close")
        close_reason = getattr(self, "_interrupted_close_reason", None)
        if close_reason is None and reason is not None:
            try:
                from twisted.internet.error import ConnectionDone
                if hasattr(reason, "check") and not reason.check(ConnectionDone):
                    close_reason = "connection_lost"
            except Exception:
                pass
        if close_reason is None and not getattr(self, "_clean_disconnect_received", False):
            service = getattr(self, "service", None)
            channels = getattr(service, "channels", None)
            if isinstance(channels, dict) and any(
                not getattr(ch, "localClosed", False) for ch in channels.values()
            ):
                close_reason = "eof_before_close"
        tid = getattr(self, "transportId", None)
        if close_reason is not None and tid:
            bridge.mark_transport_interrupted(str(tid), close_reason)
        if original_connection_lost is not None:
            if args or kwargs or reason is not None:
                return original_connection_lost(self, reason, *args, **kwargs)
            return original_connection_lost(self)
        return None

    if original_connection_made is not None and original_emit_connect is not None:
        HoneyPotSSHTransport.connectionMade = proxy_aware_connection_made
        HoneyPotSSHTransport._emit_connect = proxy_aware_emit_connect
    if original_connection_lost is not None:
        HoneyPotSSHTransport.connectionLost = proxy_aware_connection_lost
    if original_timeout_connection is not None:
        HoneyPotSSHTransport.timeoutConnection = proxy_aware_timeout_connection
    if original_send_disconnect is not None:
        HoneyPotSSHTransport.sendDisconnect = proxy_aware_send_disconnect
    if original_receive_error is not None:
        HoneyPotSSHTransport.receiveError = proxy_aware_receive_error
    if original_data_received is not None:
        HoneyPotSSHTransport.dataReceived = proxy_aware_data_received

    def dispatch(self, event):
        # Feature/decision failures must never suppress Cowrie's own event sinks.
        try:
            bridge.event(event)
        except Exception:
            adaptive_server.logger.exception('Adaptive event processing failed')
        return original_dispatch(self, event)

    def newkeys(self, packet):
        result = original_newkeys(self, packet)
        if packet == b'':
            bridge.stage(self.transportId, 'S1')
        return result

    if not adaptive_server.register_cowrie_session_adapter(bridge.client, bridge):
        raise RuntimeError('Adaptive session registration failed; refusing vanilla startup')
    EventDispatcher.dispatch = dispatch
    HoneyPotSSHTransport.ssh_NEWKEYS = newkeys


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--gatekeeper-url', default='http://127.0.0.1:5000')
    parser.add_argument('--port', type=int, default=2222)
    parser.add_argument('--listen-interface', choices=('127.0.0.1', '0.0.0.0'), default='127.0.0.1')
    parser.add_argument('--provenance', default=os.environ.get('SENSOR_PROVENANCE', 'LAB'),
                        choices=['LAB', 'LIVE'],
                        help='Decision provenance label (default: LAB; set LIVE only in isolated VPS deployment)')
    return parser


def main():
    parser = make_parser()
    args = parser.parse_args()
    if args.provenance == 'LIVE' and os.environ.get('DEPLOYMENT_MODE', 'LAB').strip().upper() != 'LIVE':
        parser.error('LIVE provenance requires DEPLOYMENT_MODE=LIVE')
    gk_host = urlparse(args.gatekeeper_url).hostname
    if gk_host not in ('127.0.0.1', 'localhost', 'gatekeeper'):
        parser.error('This lab launcher only permits loopback (127.0.0.1/localhost) or gatekeeper container')
    args.state_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(args.state_dir)
    os.environ.update(identity_overrides())
    # Verified EnvironmentConfigParser overrides.
    os.environ.update(COWRIE_SSH_LISTEN_ENDPOINTS=f'tcp:{args.port}:interface={args.listen_interface}',
        COWRIE_SSH_FORWARDING='false', COWRIE_TELNET_ENABLED='false',
        COWRIE_HONEYPOT_BACKEND='shell')
    from cowrie.scripts.cowrie import check_initialized, first_time_use, cowrie_init
    if not Path('etc/cowrie.cfg').exists():
        cowrie_init()
    check_initialized()
    first_time_use()
    from twisted.internet import reactor, defer
    install_identity_file()
    # All Twisted-originated outbound traffic is disabled in this lab process.
    # The loopback GatekeeperClient uses urllib with the separately checked URL.
    def blocked(*args, **kwargs):
        raise PermissionError('Outbound connections disabled in adaptive lab launcher')
    reactor.connectTCP = blocked
    reactor.connectSSL = blocked
    reactor.listenUDP = blocked
    reactor.resolve = lambda *a, **kw: defer.fail(PermissionError('DNS disabled in adaptive lab launcher'))
    bridge = LifecycleBridge(GatekeeperClient(base_url=args.gatekeeper_url, timeout=.2), provenance=args.provenance)
    install(bridge)
    reactor.addSystemEventTrigger('before', 'shutdown', bridge.flush_interrupted_sessions)
    from twisted.scripts import twistd
    sys.argv = ['twistd', '-n', '--umask=0022', '--pidfile', 'var/run/adaptive.pid',
                '--logger', 'cowrie.python.logfile.stdoutLogger', 'cowrie']
    twistd.run()


def identity_overrides():
    """Resolve declared scalar identity fields into pinned Cowrie environment keys."""
    root = Path(__file__).resolve().parents[1]
    values = {}
    for line in (root / 'config/identity.yaml').read_text().splitlines():
        if line and not line[0].isspace() and not line.startswith('#') and ':' in line:
            key, value = line.split(':', 1)
            values[key] = value.strip().strip('"').strip("'")
    return {
        'COWRIE_HONEYPOT_HOSTNAME': values['hostname'],
        'COWRIE_HONEYPOT_CONTENTS_PATH': str((root / 'sensor/honeyfs').resolve()),
        'COWRIE_SHELL_KERNEL_VERSION': values['kernel'],
        'COWRIE_SHELL_KERNEL_BUILD_STRING': values['kernel_build_string'],
        'COWRIE_SHELL_HARDWARE_PLATFORM': values['arch'],
        'COWRIE_SSH_VERSION': values['banner'],
    }


def install_identity_file():
    """Map os-release even when the stock virtual tree lacks a regular entry."""
    from cowrie.shell import fs
    original = fs.HoneyPotFilesystem.init_honeyfs

    def initialize(filesystem, contents_path):
        original(filesystem, contents_path)
        source = Path(contents_path) / 'etc/os-release'
        if source.is_file():
            filesystem.mkfile('/etc/os-release', 0, 0, source.stat().st_size, 0o100644)
            filesystem.update_realfile(filesystem.getfile('/etc/os-release'), str(source))

    fs.HoneyPotFilesystem.init_honeyfs = initialize


if __name__ == '__main__':
    main()
