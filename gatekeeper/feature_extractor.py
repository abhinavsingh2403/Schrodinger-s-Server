"""
feature_extractor.py: Unified feature extraction with strict offline and live parity.

Per AGENTS.md Rule 10 & EXPERIMENT0.md Section 4:
- Identical code path for live sensor events and offline log batches
- Cumulative stage features (S1 through S5)
- No leakage from future session events
- No raw passwords, raw attacker IPs, or instance identifiers
"""

from __future__ import annotations

import re
from typing import Any
from gatekeeper.features import EVENT_COUNTERS, stage_counters


class SessionFeatureExtractor:
    """Extracts stage-by-stage cumulative features from a stream of Cowrie events.

    Supports both live Cowrie event streams and raw flat-record events from data_all.zip.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Reset internal accumulator for a new session."""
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
        raw_ev = event.get("eventid", "")
        event_id = str(raw_ev).strip() if raw_ev is not None else ""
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

        elif event_id == "cowrie.client.var":
            self.cnt_client_var += 1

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

        elif event_id == "cowrie.session.file_download":
            self.cnt_file_download += 1

        elif event_id == "cowrie.session.file_upload":
            self.cnt_file_upload += 1

        elif event_id == "cowrie.direct-tcpip.request":
            self.cnt_direct_tcpip_request += 1

    def extract_stage_features(self, stage: str) -> dict[str, float | int]:
        """Extract cumulative numeric features for a given stage ('S1', 'S2', 'S3', 'S4', 'S5').

        Stage k features only access information accumulated up to stage k.
        """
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
