"""
feature_extractor.py: Unified feature extraction with strict offline and live parity.

Per AGENTS.md Rule 10 & EXPERIMENT0.md Section 4:
- Identical code path for live sensor events and offline log batches
- Cumulative stage features (S1 through S5)
- No leakage from future session events
- No raw passwords, raw attacker IPs, or instance identifiers
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import re
import threading
from typing import Any
from gatekeeper.features import EVENT_COUNTERS, stage_counters


def normalize_event_timestamp(event: dict[str, Any]) -> str:
    """Resolve an event timestamp string from Cowrie `timestamp`/`ts` or Twisted `time` float."""
    ev_ts = event.get("timestamp") or event.get("ts")
    if ev_ts is not None and str(ev_ts).strip():
        return str(ev_ts).strip()
    raw_time = event.get("time")
    if raw_time is not None and not isinstance(raw_time, bool):
        try:
            f_time = float(raw_time)
            if math.isfinite(f_time):
                return datetime.fromtimestamp(f_time, tz=timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return ""


class SessionFeatureExtractor:
    """Extracts stage-by-stage cumulative features from a stream of Cowrie events.

    Supports both live Cowrie event streams and raw flat-record events from data_all.zip.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        """Reset internal accumulator for a new session."""
        with self._lock:
            self.client_version: str = ""
            self.hassh: str = ""
            self.kex_algs: list[str] = []
            self.key_algs: list[str] = []
            self.ciphers: list[str] = []
            self.macs: list[str] = []
            self.compressions: list[str] = []
            self.auth_attempts: int = 0
            self.failed_logins: int = 0
            self.auth_success: bool = False
            self.has_pty: bool = False
            self.term_width: int = 0
            self.term_height: int = 0
            self.is_exec: bool = False
            self.commands: list[str] = []
            self.ts_login: str | None = None
            self.ts_cmd1: str | None = None
            self.event_seq: int = 0
            self.last_event_id: str = ""
            self.last_event_ts: str | None = None
            self.external_seq_valid: bool = True
            self._frozen_s3_snapshot: dict[str, Any] | None = None
            self._pending_s3_fallback_snapshot: dict[str, Any] | None = None
            self._missing_s3_reason: str | None = None
            # Strictly post-S3 outcome tracking (populated only after frozen S3 boundary)
            self.post_s3_command_hashes: set[str] = set()
            self.post_s3_cmd_count: int = 0
            self.post_s3_transfer_events: int = 0
            self.post_s3_tcpip_events: int = 0
            self.post_s3_event_count: int = 0
            self.post_s3_duplicate_events_ignored: int = 0
            self.post_s3_last_event_ts: str | None = None
            self._seen_external_seq_pairs: set[tuple[str, int]] = set()
            self._seen_post_s3_event_uids: set[str] = set()
            self._seen_post_s3_signatures: set[tuple[str, str, str]] = set()
            # Aggregate event counters for offline/live parity (STAGE_ALLOWED_FEATURES)
            self.cnt_session_connect: int = 0
            self.cnt_client_version: int = 0
            self.cnt_client_kex: int = 0
            self.cnt_client_fingerprint: int = 0
            self.cnt_client_size: int = 0
            self.cnt_client_var: int = 0
            self.cnt_session_params: int = 0
            self.cnt_file_download: int = 0
            self.cnt_file_upload: int = 0
            self.cnt_direct_tcpip_request: int = 0
            self.counters = {name: 0 for name in EVENT_COUNTERS.values()}

    @staticmethod
    def _to_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x) for x in val]
        if isinstance(val, str) and val.strip():
            return [x.strip() for x in val.split(",") if x.strip()]
        return []

    @staticmethod
    def _parse_bool_flag(val: Any) -> bool:
        """Parse explicit boolean flag without treating string 'false'/'0' as True."""
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes")
        return False

    @staticmethod
    def _safe_nonneg_int(val: Any) -> int:
        if val is None or isinstance(val, bool):
            return int(val) if isinstance(val, bool) else 0
        try:
            return max(0, int(val))
        except (ValueError, TypeError):
            return 0

    def ingest_event(self, event: dict[str, Any]) -> None:
        """Process a single Cowrie event dict and update cumulative state.

        Handles live events and raw data_all.zip flat records.
        """
        if not isinstance(event, dict):
            return
        with self._lock:
            self._ingest_event_unlocked(event)

    def _ingest_event_unlocked(self, event: dict[str, Any]) -> None:
        raw_ev = event.get("eventid", "")
        event_id = str(raw_ev).strip() if raw_ev is not None else ""
        ev_ts_str = normalize_event_timestamp(event)
        ev_ts = ev_ts_str if ev_ts_str else None

        # Deduplicate repeated delivery when explicit external identifiers or
        # exact post-S3 event signatures indicate the same event was replayed.
        raw_seq = event.get("seq")
        valid_ext_seq = (
            raw_seq is not None
            and not isinstance(raw_seq, bool)
            and isinstance(raw_seq, int)
            and raw_seq >= 1
        )
        raw_uid = event.get("event_uid") or event.get("event_uuid") or event.get("uuid")
        uid_str = str(raw_uid).strip() if raw_uid is not None and str(raw_uid).strip() else ""

        if self._frozen_s3_snapshot is not None:
            if valid_ext_seq and (event_id, raw_seq) in self._seen_external_seq_pairs:
                self.post_s3_duplicate_events_ignored += 1
                return
            if uid_str and uid_str in self._seen_post_s3_event_uids:
                self.post_s3_duplicate_events_ignored += 1
                return
            if event_id in (
                "cowrie.command.input",
                "cowrie.session.file_download",
                "cowrie.session.file_upload",
                "cowrie.direct-tcpip.request",
                "cowrie.session.closed",
            ) and ev_ts_str:
                payload_parts = (
                    event.get("input") or event.get("command") or "",
                    event.get("url") or "",
                    event.get("outfile") or event.get("filename") or "",
                    event.get("shasum") or "",
                    event.get("dst_ip") or "",
                    event.get("dst_port") or "",
                )
                payload_key = "|".join(str(p).strip() for p in payload_parts)
                sig = (event_id, payload_key, ev_ts_str)
                # Only rely on timestamp/payload signature deduplication when the event
                # lacks both a unique external sequence and an event UID, so two rapid
                # genuinely distinct events with advancing `seq` in the same second stay kept.
                if not valid_ext_seq and not uid_str and sig in self._seen_post_s3_signatures:
                    self.post_s3_duplicate_events_ignored += 1
                    return
                self._seen_post_s3_signatures.add(sig)
            if uid_str:
                self._seen_post_s3_event_uids.add(uid_str)

        if valid_ext_seq:
            self._seen_external_seq_pairs.add((event_id, raw_seq))

        if "seq" in event and raw_seq is not None:
            if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq < 1 or raw_seq <= self.event_seq:
                self.external_seq_valid = False
        self.event_seq += 1
        self.last_event_id = event_id
        if ev_ts is not None:
            self.last_event_ts = ev_ts_str
            if self._frozen_s3_snapshot is not None:
                self.post_s3_last_event_ts = ev_ts_str
        if event_id in EVENT_COUNTERS:
            self.counters[EVENT_COUNTERS[event_id]] += 1

        # Top-level field ingestion (data_all flat schema compatibility)
        if event.get("version"):
            self.client_version = str(event.get("version", ""))
        if event.get("hassh"):
            self.hassh = str(event.get("hassh", ""))

        if event.get("width") or event.get("height"):
            self.has_pty = True
            try:
                self.term_width = int(event.get("width", 0) or 0)
                self.term_height = int(event.get("height", 0) or 0)
            except (ValueError, TypeError):
                pass

        if event.get("kexAlgs"):
            self.kex_algs = self._to_list(event.get("kexAlgs"))
        if event.get("keyAlgs"):
            self.key_algs = self._to_list(event.get("keyAlgs"))
        if event.get("encCS"):
            self.ciphers = self._to_list(event.get("encCS"))
        if event.get("macCS"):
            self.macs = self._to_list(event.get("macCS"))
        if event.get("compCS"):
            self.compressions = self._to_list(event.get("compCS"))

        # Flat aggregate execution / transfer counters (only when not streaming an eventid)
        if not event_id:
            if (
                self._safe_nonneg_int(event.get("cnt_command_input")) > 0
                or self._safe_nonneg_int(event.get("cnt_command_success")) > 0
                or self._parse_bool_flag(event.get("is_exec"))
                or self._parse_bool_flag(event.get("s3_is_exec"))
            ):
                self.is_exec = True
            self.cnt_file_download += self._safe_nonneg_int(event.get("cnt_file_download"))
            self.cnt_file_upload += self._safe_nonneg_int(event.get("cnt_file_upload"))
            self.cnt_direct_tcpip_request += self._safe_nonneg_int(event.get("cnt_direct_tcpip_request"))

        # Event-specific parsing
        if event_id == "cowrie.session.connect":
            self.cnt_session_connect += 1

        elif event_id == "cowrie.client.version":
            self.cnt_client_version += 1
            if event.get("version"):
                self.client_version = str(event.get("version", ""))

        elif event_id == "cowrie.client.kex":
            self.cnt_client_kex += 1
            if event.get("kexAlgs"):
                self.kex_algs = self._to_list(event.get("kexAlgs"))
            if event.get("keyAlgs"):
                self.key_algs = self._to_list(event.get("keyAlgs"))
            if event.get("encCS"):
                self.ciphers = self._to_list(event.get("encCS"))
            if event.get("macCS"):
                self.macs = self._to_list(event.get("macCS"))
            if event.get("compCS"):
                self.compressions = self._to_list(event.get("compCS"))

        elif event_id == "cowrie.client.fingerprint":
            self.cnt_client_fingerprint += 1
            if event.get("hassh"):
                self.hassh = str(event.get("hassh", ""))

        elif event_id == "cowrie.login.failed":
            self.auth_attempts += 1
            self.failed_logins += 1

        elif event_id == "cowrie.login.success":
            self.auth_attempts += 1
            self.auth_success = True
            if "ts" in event and self.ts_login is None:
                self.ts_login = str(event["ts"])

        elif event_id == "cowrie.client.size":
            self.cnt_client_size += 1
            self.has_pty = True
            try:
                self.term_width = int(event.get("width", 0) or 0)
                self.term_height = int(event.get("height", 0) or 0)
            except (ValueError, TypeError):
                pass
            self._maybe_stage_s3_fallback_unlocked(event_id)

        elif event_id == "cowrie.client.var":
            self.cnt_client_var += 1
            self._maybe_stage_s3_fallback_unlocked(event_id)

        elif event_id == "cowrie.session.params":
            self.cnt_session_params += 1
            channel_mode = str(event.get("channel") or event.get("subsystem") or event.get("mode") or "").strip().lower()
            exec_cmd = event.get("exec") if event.get("exec") is not None else (event.get("command") or event.get("cmd"))
            if (
                channel_mode == "exec"
                or self._parse_bool_flag(event.get("is_exec"))
                or (isinstance(exec_cmd, str) and bool(exec_cmd.strip()))
                or (isinstance(exec_cmd, bool) and exec_cmd)
            ):
                self.is_exec = True

        elif event_id in ("cowrie.session.exec", "cowrie.channel.exec") or event_id.startswith("cowrie.exec"):
            exec_cmd = event.get("input") or event.get("command") or event.get("cmd") or event.get("exec")
            explicit_false = ("is_exec" in event and not self._parse_bool_flag(event.get("is_exec")))
            if not explicit_false and (
                isinstance(exec_cmd, str) and bool(exec_cmd.strip())
                or self._parse_bool_flag(event.get("is_exec"))
                or exec_cmd is None
            ):
                self.is_exec = True

        elif event_id in ("cowrie.command.input", "cowrie.command.failed", "cowrie.command.success"):
            raw_cmd = event.get("input")
            if raw_cmd is None:
                raw_cmd = event.get("command") if event.get("command") is not None else event.get("cmd")
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                self.is_exec = True
            cmd = raw_cmd.strip() if isinstance(raw_cmd, str) else ""
            if event_id in ("cowrie.command.input", "cowrie.command.failed"):
                if not self.commands and "ts" in event:
                    self.ts_cmd1 = str(event["ts"])
                self.commands.append(cmd)
            if event_id == "cowrie.command.input" and self._frozen_s3_snapshot is not None:
                self.post_s3_cmd_count += 1
                self.post_s3_event_count += 1
                if cmd:
                    self.post_s3_command_hashes.add(hashlib.sha256(cmd.encode("utf-8")).hexdigest())

        elif event_id == "cowrie.session.file_download":
            self.cnt_file_download += 1
            if self._frozen_s3_snapshot is not None:
                self.post_s3_transfer_events += 1
                self.post_s3_event_count += 1

        elif event_id == "cowrie.session.file_upload":
            self.cnt_file_upload += 1
            if self._frozen_s3_snapshot is not None:
                self.post_s3_transfer_events += 1
                self.post_s3_event_count += 1

        elif event_id == "cowrie.direct-tcpip.request":
            self.cnt_direct_tcpip_request += 1
            if self._frozen_s3_snapshot is not None:
                self.post_s3_tcpip_events += 1
                self.post_s3_event_count += 1

    def _build_s3_snapshot_unlocked(self, boundary_event: str | None = None) -> dict[str, Any]:
        """Build a frozen Stage S3 snapshot dict from current extractor state (caller holds _lock)."""
        feats = dict(self._extract_stage_features_unlocked("S3"))
        seq = self.event_seq
        post_s3_seen = (
            bool(self.commands)
            or self.cnt_file_download > 0
            or self.cnt_file_upload > 0
            or self.cnt_direct_tcpip_request > 0
        )
        ordering = (
            "INTERNAL_MONOTONIC_SEQ"
            if (seq >= 1 and self.external_seq_valid and not post_s3_seen)
            else "ORDERING_UNVERIFIED"
        )
        return {
            "stage": "S3",
            "event_seq": seq if seq >= 1 else None,
            "boundary_event": boundary_event or self.last_event_id or "UNKNOWN",
            "event_timestamp": self.last_event_ts,
            "ordering_guarantee": ordering,
            "features": dict(feats),
        }

    def _maybe_stage_s3_fallback_unlocked(self, boundary_event: str) -> None:
        """Stage a pre-command post-auth fallback S3 snapshot on auxiliary channel setup events."""
        if (
            self.auth_success
            and self._frozen_s3_snapshot is None
            and not self.commands
            and self.cnt_file_download == 0
            and self.cnt_file_upload == 0
            and self.cnt_direct_tcpip_request == 0
        ):
            self._pending_s3_fallback_snapshot = self._build_s3_snapshot_unlocked(boundary_event=boundary_event)

    def has_frozen_s3_snapshot(self) -> bool:
        """Return whether a canonical Stage S3 snapshot has been captured."""
        with self._lock:
            return self._frozen_s3_snapshot is not None

    def get_missing_s3_reason(self) -> str | None:
        """Return the recorded missing-S3-boundary reason, if any."""
        with self._lock:
            return self._missing_s3_reason

    def mark_missing_s3_boundary(self, reason: str) -> str:
        """Record that no valid pre-command Stage S3 boundary could be established."""
        with self._lock:
            if self._missing_s3_reason is None:
                self._missing_s3_reason = reason
            self._pending_s3_fallback_snapshot = None
            return self._missing_s3_reason

    def consume_s3_fallback_snapshot(self) -> dict[str, Any] | None:
        """Promote and return a pre-command fallback S3 snapshot, if one was staged.

        Refuses to promote an unfrozen fallback after command execution has occurred.
        """
        with self._lock:
            if self._frozen_s3_snapshot is not None:
                snap = self._frozen_s3_snapshot
                return {**snap, "features": dict(snap["features"])}
            if self.commands:
                self._pending_s3_fallback_snapshot = None
                if self._missing_s3_reason is None:
                    self._missing_s3_reason = "post_command_before_s3_boundary"
                return None
            if self._pending_s3_fallback_snapshot is None:
                return None
            snap = self._pending_s3_fallback_snapshot
            self._pending_s3_fallback_snapshot = None
            self._frozen_s3_snapshot = {**snap, "features": dict(snap["features"])}
            return {
                **self._frozen_s3_snapshot,
                "features": dict(self._frozen_s3_snapshot["features"]),
            }

    def capture_s3_snapshot(self, boundary_event: str | None = None) -> dict[str, Any] | None:
        """Atomically capture and freeze the session's first Stage S3 feature snapshot.

        Once captured, subsequent events (including commands, transfers, or repeated
        `cowrie.session.params`) never mutate the frozen Stage S3 snapshot.
        Returns None if command execution or post-S3 transfers already occurred before
        any valid S3 boundary was established.
        """
        with self._lock:
            if self._frozen_s3_snapshot is not None:
                snap = self._frozen_s3_snapshot
                return {
                    **snap,
                    "features": dict(snap["features"]),
                }
            if (
                self.commands
                or self.cnt_file_download > 0
                or self.cnt_file_upload > 0
                or self.cnt_direct_tcpip_request > 0
            ):
                self._pending_s3_fallback_snapshot = None
                if self._missing_s3_reason is None:
                    self._missing_s3_reason = "post_command_before_s3_boundary"
                return None
            frozen = self._build_s3_snapshot_unlocked(boundary_event=boundary_event)
            self._frozen_s3_snapshot = frozen
            self._pending_s3_fallback_snapshot = None
            return {
                **frozen,
                "features": dict(frozen["features"]),
            }

    def get_post_s3_outcome_summary(
        self,
        *,
        closed: bool = False,
        interrupted: bool = False,
    ) -> dict[str, Any]:
        """Summarize post-S3 outcome evidence independently of S3 snapshot features."""
        with self._lock:
            has_frozen = self._frozen_s3_snapshot is not None
            distinct_cmds = len(self.post_s3_command_hashes) if has_frozen else 0
            cmd_cnt = self.post_s3_cmd_count if has_frozen else 0
            has_transfer = int(self.post_s3_transfer_events > 0) if has_frozen else int((self.cnt_file_download + self.cnt_file_upload) > 0)
            has_tcpip = int(self.post_s3_tcpip_events > 0) if has_frozen else int(self.cnt_direct_tcpip_request > 0)
            positive = distinct_cmds >= 5 or bool(has_transfer) or bool(has_tcpip)
            observation_complete = bool(closed and not interrupted and has_frozen)
            if positive:
                value_label: int | None = 1
                outcome_status = "POSITIVE"
            elif observation_complete:
                value_label = 0
                outcome_status = "NEGATIVE"
            elif has_frozen:
                value_label = None
                outcome_status = "INCOMPLETE"
            else:
                # Session never established an eligible S3 snapshot (e.g. MISSING_S3_BOUNDARY or pre-auth).
                if not self.auth_success:
                    value_label = None
                    outcome_status = "INCOMPLETE" if interrupted else "UNKNOWN"
                else:
                    value_label = 1 if (len({c for c in self.commands if c}) >= 5 or bool(has_transfer) or bool(has_tcpip)) else (0 if (closed and not interrupted) else None)
                    outcome_status = "POSITIVE" if value_label == 1 else ("NEGATIVE" if value_label == 0 else "INCOMPLETE")
            return {
                "has_frozen_s3": has_frozen,
                "value_label": value_label,
                "outcome_status": outcome_status,
                "cmd_count": cmd_cnt if has_frozen else len(self.commands),
                "distinct_cmd_count": distinct_cmds if has_frozen else len({c for c in self.commands if c}),
                "has_transfer": has_transfer,
                "has_tcpip": has_tcpip,
                "post_s3_event_count": self.post_s3_event_count if has_frozen else 0,
                "duplicate_events_ignored": self.post_s3_duplicate_events_ignored,
                "observation_complete": 1 if observation_complete else 0,
                "interrupted": 1 if interrupted else 0,
                "event_seq": self.event_seq if self.event_seq >= 1 else None,
                "closed_at_utc": (self.post_s3_last_event_ts or self.last_event_ts) if closed else None,
            }

    def extract_stage_features(self, stage: str) -> dict[str, float | int]:
        """Extract cumulative numeric features for a given stage ('S1', 'S2', 'S3', 'S4', 'S5').

        Stage k features only access information accumulated up to stage k.
        """
        with self._lock:
            return self._extract_stage_features_unlocked(stage)

    def _extract_stage_features_unlocked(self, stage: str) -> dict[str, float | int]:
        ver = self.client_version.lower()

        # S1 Handshake features
        feats: dict[str, float | int] = {
            "s1_ver_len": len(self.client_version),
            "s1_has_hassh": 1 if self.hassh else 0,
            "s1_is_openssh": 1 if "openssh" in ver else 0,
            "s1_is_libssh": 1 if "libssh" in ver else 0,
            "s1_is_paramiko": 1 if "paramiko" in ver else 0,
            "s1_kex_count": len(self.kex_algs),
            "s1_cipher_count": len(self.ciphers),
            "s1_mac_count": len(self.macs),
            "s1_comp_count": len(self.compressions),
            # Model & dataset aggregate feature parity (STAGE_ALLOWED_FEATURES)
            **stage_counters('S1', self.counters),
        }
        if stage == "S1":
            return feats

        # S2 Authentication features
        feats.update({
            "s2_auth_attempts": self.auth_attempts,
            "s2_failed_logins": self.failed_logins,
            "s2_has_success": 1 if self.auth_success else 0,
            **stage_counters('S2', self.counters),
        })
        if stage == "S2":
            return feats

        # S3 Session Start features
        feats.update({
            "s3_has_pty": 1 if self.has_pty else 0,
            "s3_term_width": self.term_width,
            "s3_term_height": self.term_height,
            "s3_is_exec": 1 if self.is_exec else 0,
            **stage_counters('S3', self.counters),
            "has_pty": 1 if self.has_pty else 0,
        })
        if stage == "S3":
            return feats

        # S4 First Command features
        cmd1 = self.commands[0] if self.commands else ""
        feats.update({
            "s4_cmd1_len": len(cmd1),
            "s4_cmd1_has_pipe": 1 if "|" in cmd1 else 0,
            "s4_cmd1_has_redirect": 1 if (">" in cmd1 or "<" in cmd1) else 0,
            "s4_cmd1_has_chain": 1 if ("&&" in cmd1 or ";" in cmd1) else 0,
            "cnt_file_download": self.cnt_file_download,
            "cnt_file_upload": self.cnt_file_upload,
            "cnt_direct_tcpip_request": self.cnt_direct_tcpip_request,
        })
        if stage == "S4":
            return feats

        # S5 First Three Commands features
        cmds_3 = self.commands[:3]
        total_len = sum(len(c) for c in cmds_3)
        unique_cmds = len(set(cmds_3))
        feats.update({
            "s5_cmd_count": len(cmds_3),
            "s5_cmd_mean_len": (total_len / len(cmds_3)) if cmds_3 else 0.0,
            "s5_unique_ratio": (unique_cmds / len(cmds_3)) if cmds_3 else 0.0,
        })
        return feats


def extract_session_features_from_events(
    events: list[dict[str, Any]],
    stage: str,
) -> dict[str, float | int]:
    """Convenience functional extractor for a session event list."""
    extractor = SessionFeatureExtractor()
    for ev in events:
        extractor.ingest_event(ev)
    return extractor.extract_stage_features(stage)
