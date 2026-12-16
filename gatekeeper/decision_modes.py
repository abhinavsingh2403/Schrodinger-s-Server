"""Decision mode configuration and resolution for Schrödinger's Server Gatekeeper.

Supported modes:
- DEFAULT:   Preserves original production/baseline behaviour (application default).
- RULE_ONLY: Uses documented rule-based heuristics without invoking ML models.
- ML_ONLY:   Uses compatible trained ML models at supported stages; retains mandatory
             floor when a stage has no eligible model or the model is unavailable.
- HYBRID:    Stage-aware combination of S1 collection, S2 non-consumptive rule evaluation,
             S3 ML scoring at the validated budget threshold, S4 behavioral command rules,
             and S5 third-command evaluation.

NOTE: LAB_DEMO (via --lab-mode) remains an explicit mechanism-demonstration profile
(`LAB_DEMO_NOT_ML`) separate from ML research modes.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

DECISION_MODE_DEFAULT = "DEFAULT"
DECISION_MODE_RULE_ONLY = "RULE_ONLY"
DECISION_MODE_ML_ONLY = "ML_ONLY"
DECISION_MODE_HYBRID = "HYBRID"

VALID_DECISION_MODES = frozenset({
    DECISION_MODE_DEFAULT,
    DECISION_MODE_RULE_ONLY,
    DECISION_MODE_ML_ONLY,
    DECISION_MODE_HYBRID,
})


def _default_hybrid_config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "hybrid_policy.yaml"


def parse_hybrid_policy_yaml(file_path: Path | str | None = None) -> dict[str, Any]:
    """Pure-Python parser for config/hybrid_policy.yaml with zero external dependencies."""
    p = Path(file_path) if file_path is not None else _default_hybrid_config_path()
    defaults: dict[str, Any] = {
        "version": "1.0.0",
        "decision_mode": DECISION_MODE_DEFAULT,
        "hybrid": {
            "allow_login_success_discretionary_upgrade": False,
            "s3_unavailable_fallback": "rule_fallback",
            "s5_command_boundary": 3,
            "t3_enabled": False,
        },
    }
    if not p.is_file():
        return defaults

    cfg = {
        "version": defaults["version"],
        "decision_mode": defaults["decision_mode"],
        "hybrid": dict(defaults["hybrid"]),
    }
    current_section = ""

    with open(p, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.split("#", 1)[0].rstrip()
            stripped = line.strip()
            if not stripped:
                continue
            if not line[0].isspace():
                if stripped == "hybrid:":
                    current_section = "hybrid"
                    continue
                current_section = ""
                if ":" in stripped:
                    key, val = [part.strip() for part in stripped.split(":", 1)]
                    cfg[key] = val.strip('"').strip("'")
            elif current_section == "hybrid" and ":" in stripped:
                key, val = [part.strip() for part in stripped.split(":", 1)]
                val = val.strip('"').strip("'")
                low = val.lower()
                if low == "true":
                    cfg["hybrid"][key] = True
                elif low == "false":
                    cfg["hybrid"][key] = False
                else:
                    try:
                        cfg["hybrid"][key] = int(val)
                    except ValueError:
                        cfg["hybrid"][key] = val

    return cfg


def resolve_decision_mode(
    decision_mode: str | None = None,
    *,
    config_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve and validate active Gatekeeper decision mode.

    Precedence: explicit argument > DECISION_MODE environment variable > config/hybrid_policy.yaml > DEFAULT.
    """
    env_map = os.environ if env is None else env
    raw = decision_mode
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        env_val = env_map.get("DECISION_MODE", "").strip()
        if env_val:
            raw = env_val
        else:
            cfg = parse_hybrid_policy_yaml(config_path)
            raw = str(cfg.get("decision_mode") or DECISION_MODE_DEFAULT)

    normalized = str(raw).strip().upper()
    if normalized not in VALID_DECISION_MODES:
        raise ValueError(
            f"Invalid decision_mode {raw!r}; must be one of {sorted(VALID_DECISION_MODES)}"
        )
    return normalized
