"""Pre-deployment safety checks and WAL-safe backup helper for LIVE VPS collection."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"
DEFAULT_DEV_SALT = "schrodinger-dev-salt-2026"


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse key=value environment files while ignoring blank lines and comments."""
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#") or "=" not in clean:
            continue
        k, v = clean.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def backup_sqlite_database(src_db: str | Path, backup_dir: str | Path, *, tag: str = "live") -> dict[str, Any]:
    """Create a WAL-consistent online SQLite backup copy and verify SHA-256."""
    src = Path(src_db).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"SQLite source DB missing: {src}")
    out_dir = Path(backup_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"gatekeeper_{tag}_backup.db"

    src_conn = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    # Read-only integrity verification on the backup copy.
    chk_conn = sqlite3.connect(f"{dest.as_uri()}?mode=ro", uri=True)
    try:
        integrity = chk_conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        chk_conn.close()
    if integrity != "ok":
        raise RuntimeError(f"SQLite backup integrity_check failed: {integrity}")
    return {
        "backup_path": str(dest),
        "bytes": dest.stat().st_size,
        "sha256": digest,
        "integrity_check": integrity,
    }


def audit_live_deployment_readiness(
    env: Mapping[str, str] | None = None,
    *,
    compose_base: Path = INFRA_DIR / "docker-compose.yml",
    compose_live: Path = INFRA_DIR / "docker-compose.live.yml",
) -> dict[str, Any]:
    """Verify isolation, provenance lockstep, salt strength, and private dashboard invariants."""
    cfg_env = {k: str(v) for k, v in (env or {}).items()}
    errors: list[str] = []
    warnings: list[str] = []

    if not compose_base.is_file() or not compose_live.is_file():
        errors.append("missing_compose_files")
        return {"passed": False, "errors": errors, "warnings": warnings}

    deploy_mode = cfg_env.get("DEPLOYMENT_MODE", "").strip().upper()
    profile = cfg_env.get("GATEKEEPER_PROFILE", "").strip()
    prov = cfg_env.get("SENSOR_PROVENANCE", "").strip().upper()
    salt = cfg_env.get("VISITOR_SALT", "").strip()
    dash_salt = cfg_env.get("DASHBOARD_MASKING_SALT", "").strip()
    bind_ip = cfg_env.get("LIVE_SSH_BIND_IP", "").strip()
    trusted = cfg_env.get("TRUSTED_PROXIES", "").strip()

    if deploy_mode != "LIVE":
        errors.append(f"DEPLOYMENT_MODE must be 'LIVE' (got {deploy_mode!r})")
    if profile != "DEFAULT":
        errors.append(f"GATEKEEPER_PROFILE must be 'DEFAULT' in LIVE deployment (got {profile!r})")
    if prov != "LIVE":
        errors.append(f"SENSOR_PROVENANCE must be 'LIVE' to isolate from LAB (got {prov!r})")
    if not salt or salt == DEFAULT_DEV_SALT or len(salt) < 16 or "replace-with" in salt.lower():
        errors.append("VISITOR_SALT must be a non-default secret >= 16 characters")
    if not dash_salt or len(dash_salt) < 16 or dash_salt == salt or "replace-with" in dash_salt.lower():
        errors.append("DASHBOARD_MASKING_SALT must be a distinct non-placeholder secret >= 16 characters")
    if not bind_ip:
        errors.append("LIVE_SSH_BIND_IP must be explicitly specified")
    if not trusted:
        warnings.append("TRUSTED_PROXIES unset; default private ranges allow 10/8, 172.16/12, 192.168/16")

    # Verify static safety invariants across infrastructure config.
    cowrie_cfg = (INFRA_DIR / "cowrie.cfg").read_text(encoding="utf-8")
    if "enabled = false" not in cowrie_cfg:
        errors.append("infra/cowrie.cfg must keep telnet disabled")
    egress_sh = (INFRA_DIR / "egress_firewall.sh").read_text(encoding="utf-8")
    if "iptables -P OUTPUT DROP" not in egress_sh or "iptables -P FORWARD DROP" not in egress_sh:
        errors.append("infra/egress_firewall.sh missing default DROP egress/forward policies")
    live_text = compose_live.read_text(encoding="utf-8")
    if "127.0.0.1:8080:8080" not in live_text:
        errors.append("docker-compose.live.yml must keep dashboard port 8080 bound strictly to 127.0.0.1")

    rendered_ok = False
    if shutil.which("docker") and not errors:
        import os
        proc = subprocess.run(
            [
                "docker", "compose",
                "-f", str(compose_base),
                "-f", str(compose_live),
                "config", "--format", "json",
            ],
            env={**os.environ, **cfg_env},
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            rendered_ok = True
            rendered = json.loads(proc.stdout)
            if not rendered.get("networks", {}).get("internal_honeypot_net", {}).get("internal"):
                errors.append("internal_honeypot_net must remain internal=true")
            for svc_name, svc in rendered.get("services", {}).items():
                if svc_name in ("gatekeeper", "dashboard", "sensor") and svc.get("ports"):
                    errors.append(f"Internal service {svc_name} must never publish ports directly")
                if svc_name == "edge":
                    dash_ports = [p for p in svc.get("ports", []) if int(p.get("target", 0)) == 8080]
                    if not dash_ports or any(p.get("host_ip") != "127.0.0.1" for p in dash_ports):
                        errors.append("edge dashboard port 8080 must remain bound exclusively to 127.0.0.1")
        else:
            warnings.append(f"docker_compose_render_unavailable: {proc.stderr.strip()[:160]}")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "compose_rendered": rendered_ok,
        "deployment_mode": deploy_mode,
        "gatekeeper_profile": profile,
        "sensor_provenance": prov,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_chk = sub.add_parser("check", help="Validate LIVE deployment env + Compose safety")
    p_chk.add_argument("--env-file", type=Path, required=True)

    p_bkp = sub.add_parser("backup", help="Run WAL-safe SQLite backup + SHA-256 verification")
    p_bkp.add_argument("--db", type=Path, required=True)
    p_bkp.add_argument("--output-dir", type=Path, required=True)
    p_bkp.add_argument("--tag", default="live")

    args = parser.parse_args(argv)
    if args.command == "check":
        env = parse_env_file(args.env_file)
        res = audit_live_deployment_readiness(env)
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0 if res["passed"] else 1

    res = backup_sqlite_database(args.db, args.output_dir, tag=args.tag)
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
