"""Canonical stage counter vectors shared by offline training and live inference.

All counters correspond to verified Cowrie events. Aggregate replay checks counts,
not whether historical whole-session counters were available at a live prefix.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

S3_PRECMD_SCHEMA_VERSION = "s3_precmd_v2"

S3_PRECMD_CUTOFF_EVENTS: frozenset[str] = frozenset({
    "cowrie.command.input",
    "cowrie.command.failed",
    "cowrie.command.success",
    "cowrie.session.file_download",
    "cowrie.session.file_upload",
    "cowrie.direct-tcpip.request",
})

S3_PRECMD_FEATURES: tuple[str, ...] = (
    "s1_ver_len",
    "s1_has_hassh",
    "s1_is_openssh",
    "s1_is_libssh",
    "s1_is_paramiko",
    "s1_is_go",
    "s1_kex_count",
    "s1_cipher_count",
    "s1_mac_count",
    "s1_comp_count",
    "s2_failed_logins",
    "pre_pty",
)

S3_PRECMD_FEATURE_SPECS: dict[str, dict[str, Any]] = {
    "s1_ver_len": {
        "source_event": "cowrie.client.version",
        "extraction_rule": "len(str(version).strip()) clipped >= 0 from pre-cutoff handshake event",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.version is absent or empty",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_hassh": {
        "source_event": "cowrie.client.kex / cowrie.client.fingerprint",
        "extraction_rule": "1 if non-empty hassh fingerprint string observed pre-cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when hassh is absent or empty",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_is_openssh": {
        "source_event": "cowrie.client.version",
        "extraction_rule": "1 if 'openssh' in version.lower() pre-cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.version is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_is_libssh": {
        "source_event": "cowrie.client.version",
        "extraction_rule": "1 if 'libssh' in version.lower() pre-cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.version is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_is_paramiko": {
        "source_event": "cowrie.client.version",
        "extraction_rule": "1 if 'paramiko' in version.lower() pre-cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.version is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_is_go": {
        "source_event": "cowrie.client.version",
        "extraction_rule": "1 if Go SSH client banner (ssh-2.0-go / golang) observed pre-cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.version is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_kex_count": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "len(kexAlgs) parsed from list or JSON/CSV list string pre-cutoff",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or kexAlgs is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_cipher_count": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "len(encCS) parsed from list or JSON/CSV list string pre-cutoff",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or encCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_mac_count": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "len(macCS) parsed from list or JSON/CSV list string pre-cutoff",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or macCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_comp_count": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "len(compCS) parsed from list or JSON/CSV list string pre-cutoff",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or compCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s2_failed_logins": {
        "source_event": "cowrie.login.failed",
        "extraction_rule": "count of deduplicated cowrie.login.failed events strictly before cutoff",
        "dtype": "int",
        "missing_behavior": "0 when no failed login events occur before cutoff",
        "availability_boundary": "AUTH_PHASE_S2_PRE_CUTOFF",
        "prospective_safe": True,
    },
    "pre_pty": {
        "source_event": "cowrie.client.size",
        "extraction_rule": "1 if cowrie.client.size occurs strictly before first command/transfer/direct-tcpip else 0",
        "dtype": "int",
        "missing_behavior": "0 when absent or only observed at/after cutoff (never uses whole-session PTY)",
        "availability_boundary": "PRE_COMMAND_S3_CHANNEL",
        "prospective_safe": True,
    },
}

S3_PRECMD_V3_SCHEMA_VERSION = "s3_precmd_v3"

S3_PRECMD_V3_FEATURES: tuple[str, ...] = (
    # Negotiated SSH handshake KEX counts & cryptographic capabilities (no client banner strings)
    "s1_kex_count",
    "s1_cipher_count",
    "s1_mac_count",
    "s1_comp_count",
    "s1_algo_sum",
    "s1_key_alg_count",
    "s1_has_aead",
    "s1_has_legacy_cipher",
    "s1_has_curve25519",
    "s1_has_etm_mac",
    "s1_has_zlib",
    # Pre-command authentication & session behavior strictly before cutoff
    "s2_failed_logins",
    "s2_empty_password",
    "s2_pw_len",
    "pre_pty",
    "s3_has_client_var",
)

S3_PRECMD_V3_FEATURE_SPECS: dict[str, dict[str, Any]] = {
    "s1_kex_count": S3_PRECMD_FEATURE_SPECS["s1_kex_count"],
    "s1_cipher_count": S3_PRECMD_FEATURE_SPECS["s1_cipher_count"],
    "s1_mac_count": S3_PRECMD_FEATURE_SPECS["s1_mac_count"],
    "s1_comp_count": S3_PRECMD_FEATURE_SPECS["s1_comp_count"],
    "s1_algo_sum": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "s1_kex_count + s1_cipher_count + s1_mac_count + s1_comp_count from pre-cutoff kex",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_key_alg_count": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "len(keyAlgs) parsed from list or JSON/CSV list string pre-cutoff",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or keyAlgs is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_aead": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "1 if any pre-cutoff encCS contains 'gcm' or 'chacha20' else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or encCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_legacy_cipher": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "1 if any pre-cutoff encCS contains 'cbc', '3des', or 'arcfour' else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or encCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_curve25519": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "1 if any pre-cutoff kexAlgs contains 'curve25519' else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or kexAlgs is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_etm_mac": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "1 if any pre-cutoff macCS contains '-etm' else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or macCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s1_has_zlib": {
        "source_event": "cowrie.client.kex",
        "extraction_rule": "1 if any pre-cutoff compCS contains 'zlib' else 0",
        "dtype": "int",
        "missing_behavior": "0 when cowrie.client.kex or compCS is absent",
        "availability_boundary": "PRE_AUTH_S1_HANDSHAKE",
        "prospective_safe": True,
    },
    "s2_failed_logins": S3_PRECMD_FEATURE_SPECS["s2_failed_logins"],
    "s2_empty_password": {
        "source_event": "cowrie.login.success",
        "extraction_rule": "1 if pre-cutoff cowrie.login.success carried empty string password '' else 0",
        "dtype": "int",
        "missing_behavior": "0 when password field is missing, None, or non-empty",
        "availability_boundary": "AUTH_PHASE_S2_PRE_CUTOFF",
        "prospective_safe": True,
    },
    "s2_pw_len": {
        "source_event": "cowrie.login.success",
        "extraction_rule": "min(len(str(password)), 64) from pre-cutoff cowrie.login.success (never stores password text)",
        "dtype": "int",
        "missing_behavior": "0 when password field is absent or None",
        "availability_boundary": "AUTH_PHASE_S2_PRE_CUTOFF",
        "prospective_safe": True,
    },
    "pre_pty": S3_PRECMD_FEATURE_SPECS["pre_pty"],
    "s3_has_client_var": {
        "source_event": "cowrie.client.var",
        "extraction_rule": "1 if cowrie.client.var occurs strictly before cutoff else 0",
        "dtype": "int",
        "missing_behavior": "0 when absent or only observed at/after cutoff",
        "availability_boundary": "PRE_COMMAND_S3_CHANNEL",
        "prospective_safe": True,
    },
}

S3_PRECMD_V4_SCHEMA_VERSION = "s3_precmd_v4"

S3_PRECMD_V4_FEATURES: tuple[str, ...] = (
    # Protocol negotiation counts & capabilities (zero client banner strings)
    "s1_kex_count",
    "s1_cipher_count",
    "s1_mac_count",
    "s1_comp_count",
    "s1_algo_sum",
    "s1_key_alg_count",
    "s1_has_aead",
    "s1_has_legacy_cipher",
    "s1_has_curve25519",
    "s1_has_etm_mac",
    "s1_has_zlib",
    "s1_has_ext_info",
    "s1_has_kex_strict",
    "s1_has_rsa_sha2",
    "s1_prefers_curve25519",
    "s1_prefers_ctr",
    "s1_prefers_gcm",
    "s1_prefers_chacha",
    "s1_aead_ratio_pct",
    "s1_etm_ratio_pct",
    "s1_modern_key_ratio_pct",
    # Pre-command authentication, structural credential signals & session behavior
    "s2_failed_logins",
    "s2_has_failed",
    "s2_empty_password",
    "s2_pw_classes",
    "s2_pw_digits_only",
    "s2_pw_alpha_lower_only",
    "s2_pw_has_upper",
    "s2_pw_has_digit",
    "s2_pw_has_sym",
    "s2_pw_len_bin",
    "s2_pw_ge_12",
    "pre_pty",
    "s3_has_client_var",
)


def _v4_spec(source_event: str, extraction_rule: str, missing_behavior: str, availability_boundary: str) -> dict[str, Any]:
    return {
        "source_event": source_event,
        "extraction_rule": extraction_rule,
        "dtype": "int",
        "missing_behavior": missing_behavior,
        "availability_boundary": availability_boundary,
        "prospective_safe": True,
    }


S3_PRECMD_V4_FEATURE_SPECS: dict[str, dict[str, Any]] = {
    **{k: S3_PRECMD_V3_FEATURE_SPECS[k] for k in (
        "s1_kex_count", "s1_cipher_count", "s1_mac_count", "s1_comp_count", "s1_algo_sum",
        "s1_key_alg_count", "s1_has_aead", "s1_has_legacy_cipher", "s1_has_curve25519",
        "s1_has_etm_mac", "s1_has_zlib", "s2_failed_logins", "s2_empty_password",
        "pre_pty", "s3_has_client_var",
    )},
    "s1_has_ext_info": _v4_spec("cowrie.client.kex", "1 if 'ext-info-c' in pre-cutoff kexAlgs else 0", "0 when kexAlgs absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_has_kex_strict": _v4_spec("cowrie.client.kex", "1 if 'kex-strict' substring in pre-cutoff kexAlgs else 0", "0 when kexAlgs absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_has_rsa_sha2": _v4_spec("cowrie.client.kex", "1 if 'rsa-sha2-' substring in pre-cutoff keyAlgs else 0", "0 when keyAlgs absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_prefers_curve25519": _v4_spec("cowrie.client.kex", "1 if 'curve25519' in kexAlgs[0] pre-cutoff else 0", "0 when kexAlgs absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_prefers_ctr": _v4_spec("cowrie.client.kex", "1 if '-ctr' in encCS[0] pre-cutoff else 0", "0 when encCS absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_prefers_gcm": _v4_spec("cowrie.client.kex", "1 if 'gcm' in encCS[0] pre-cutoff else 0", "0 when encCS absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_prefers_chacha": _v4_spec("cowrie.client.kex", "1 if 'chacha20' in encCS[0] pre-cutoff else 0", "0 when encCS absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_aead_ratio_pct": _v4_spec("cowrie.client.kex", "integer pct (0..100) of gcm/chacha20 algorithms in pre-cutoff encCS", "0 when encCS absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_etm_ratio_pct": _v4_spec("cowrie.client.kex", "integer pct (0..100) of '-etm' algorithms in pre-cutoff macCS", "0 when macCS absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s1_modern_key_ratio_pct": _v4_spec("cowrie.client.kex", "integer pct (0..100) of ed25519/rsa-sha2 algorithms in pre-cutoff keyAlgs", "0 when keyAlgs absent", "PRE_AUTH_S1_HANDSHAKE"),
    "s2_has_failed": _v4_spec("cowrie.login.failed", "1 if s2_failed_logins > 0 pre-cutoff else 0", "0 when no failed login pre-cutoff", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_classes": _v4_spec("cowrie.login.success", "count (0..4) of lower/upper/digit/symbol character classes in pre-cutoff password (no plaintext stored)", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_digits_only": _v4_spec("cowrie.login.success", "1 if non-empty pre-cutoff password consists only of ASCII digits else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_alpha_lower_only": _v4_spec("cowrie.login.success", "1 if non-empty pre-cutoff password consists only of ASCII lowercase letters else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_has_upper": _v4_spec("cowrie.login.success", "1 if pre-cutoff password contains ASCII uppercase else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_has_digit": _v4_spec("cowrie.login.success", "1 if pre-cutoff password contains ASCII digit else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_has_sym": _v4_spec("cowrie.login.success", "1 if pre-cutoff password contains non-alphanumeric ASCII char else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_len_bin": _v4_spec("cowrie.login.success", "coarse length bin: 0=empty/missing, 1=1..6, 2=7..9, 3=10..12, 4=>=13", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
    "s2_pw_ge_12": _v4_spec("cowrie.login.success", "1 if len(password) >= 12 pre-cutoff else 0", "0 when password absent/empty", "AUTH_PHASE_S2_PRE_CUTOFF"),
}

S3_PRECMD_SCHEMAS: dict[str, tuple[str, ...]] = {
    S3_PRECMD_SCHEMA_VERSION: S3_PRECMD_FEATURES,
    S3_PRECMD_V3_SCHEMA_VERSION: S3_PRECMD_V3_FEATURES,
    S3_PRECMD_V4_SCHEMA_VERSION: S3_PRECMD_V4_FEATURES,
}

S3_PRECMD_SCHEMA_SPECS: dict[str, dict[str, dict[str, Any]]] = {
    S3_PRECMD_SCHEMA_VERSION: S3_PRECMD_FEATURE_SPECS,
    S3_PRECMD_V3_SCHEMA_VERSION: S3_PRECMD_V3_FEATURE_SPECS,
    S3_PRECMD_V4_SCHEMA_VERSION: S3_PRECMD_V4_FEATURE_SPECS,
}

STAGE_ALLOWED_FEATURES = {
    'S1': ['cnt_session_connect', 'cnt_client_version', 'cnt_client_kex'],
    'S2': ['cnt_session_connect', 'cnt_client_version', 'cnt_client_kex',
           'cnt_client_fingerprint', 'cnt_login_failed', 'cnt_login_success'],
    'S3': ['cnt_session_connect', 'cnt_client_version', 'cnt_client_kex',
           'cnt_client_fingerprint', 'cnt_login_failed', 'cnt_login_success',
           'cnt_client_size', 'cnt_client_var', 'cnt_session_params'],
    'S4': [], 'S5': [],
}
EVENT_COUNTERS = {
    'cowrie.session.connect': 'cnt_session_connect',
    'cowrie.client.version': 'cnt_client_version',
    'cowrie.client.kex': 'cnt_client_kex',
    'cowrie.client.fingerprint': 'cnt_client_fingerprint',
    'cowrie.login.failed': 'cnt_login_failed',
    'cowrie.login.success': 'cnt_login_success',
    'cowrie.client.size': 'cnt_client_size',
    'cowrie.client.var': 'cnt_client_var',
    'cowrie.session.params': 'cnt_session_params',
}


def classify_ssh_client_family(version: Any) -> dict[str, int]:
    """Derive deterministic S1 banner length and client-family indicator flags."""
    raw = str(version or "")
    ver = raw.strip().lower()
    is_go = int(
        ver == "ssh-2.0-go"
        or ver.startswith(("ssh-2.0-go_", "ssh-2.0-go-", "ssh-2.0-go "))
        or "golang" in ver
    )
    return {
        "s1_ver_len": len(raw),
        "s1_is_openssh": 1 if "openssh" in ver else 0,
        "s1_is_libssh": 1 if "libssh" in ver else 0,
        "s1_is_paramiko": 1 if "paramiko" in ver else 0,
        "s1_is_go": is_go,
    }


def validate_s3_precmd_schema(schema_version: str) -> None:
    """Validate explicit Sprint 12/17 S3 pre-command schema version string."""
    if schema_version not in S3_PRECMD_SCHEMAS:
        supported = ", ".join(sorted(S3_PRECMD_SCHEMAS))
        raise ValueError(
            f"Unsupported S3 pre-command schema version {schema_version!r}; "
            f"expected one of ({supported})"
        )


def get_s3_precmd_features(schema_version: str = S3_PRECMD_SCHEMA_VERSION) -> tuple[str, ...]:
    """Return ordered canonical feature tuple for an approved S3 pre-command schema."""
    validate_s3_precmd_schema(schema_version)
    return S3_PRECMD_SCHEMAS[schema_version]


def _safe_nonneg_int_feature(val: Any) -> int:
    if isinstance(val, bool):
        return 1 if val else 0
    if val is None:
        return 0
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(fval):
        return 0
    return max(0, int(fval))


def s3_precmd_vector(
    features: Mapping[str, Any],
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> list[int]:
    """Return ordered canonical integer vector for an approved S3 pre-command schema."""
    names = get_s3_precmd_features(schema_version)
    return [_safe_nonneg_int_feature(features.get(name, 0)) for name in names]


def s3_precmd_dict(
    features: Mapping[str, Any],
    *,
    schema_version: str = S3_PRECMD_SCHEMA_VERSION,
) -> dict[str, int]:
    """Return canonical ordered feature dictionary for an approved S3 pre-command schema."""
    names = get_s3_precmd_features(schema_version)
    vec = s3_precmd_vector(features, schema_version=schema_version)
    return dict(zip(names, vec))


def stage_vector(stage, counters):
    """Return ordered finite numeric counters, zero for absent or invalid input."""
    values = []
    for name in STAGE_ALLOWED_FEATURES[stage]:
        try:
            value = float(counters.get(name, 0) or 0)
        except (TypeError, ValueError):
            value = 0.0
        values.append(value if math.isfinite(value) else 0.0)
    return values


def stage_counters(stage, counters):
    """Expose the same canonical vector by feature name for the decision API."""
    return dict(zip(STAGE_ALLOWED_FEATURES[stage], stage_vector(stage, counters)))
