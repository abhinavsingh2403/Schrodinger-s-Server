# Native WSL demo · LAB_DEMO_NOT_ML

Use a WSL-native checkout with the project's Cowrie environment active. All visitors are scripted lab clients.

| Minutes | Action |
|---|---|
| 0–2 | From the repo root run `bash harness/demo/start_live_demo.sh`. Save its DEMO_DIR and printed stop command. Open http://127.0.0.1:8080 and show the LAB_DEMO warning. |
| 2–4 | Run the printed bot_like command. Read the observed T1 stage chips. |
| 4–6 | Run interactive from the second loopback address. Inspect the PTY-triggered stage and policy badge. |
| 6–8 | Run slow_recon and follow decisions for the same session. Show the declared command-count transition if recorded. |
| 8–10 | Repeat interactive from the same address. Show the returning visitor badge and run the printed stop command. |

| Symptom | Action |
|---|---|
| Occupied port | Identify the owner with `ss -ltnp`. Retry when all three ports are free. |
| Startup times out | Inspect the named log in DEMO_DIR. Verify the active Python environment includes the pinned Cowrie installation. |
| Empty dashboard | Run one printed client command, then check the gatekeeper and sensor logs and the dashboard's database path. |
| Expected transition absent | Show the stored decisions and report the discrepancy. |

**Claim limits.** This demonstration shows declared lab rules and simulated visitors. ML validation, monetary savings, superiority over other tools and a 200 ms deadline guarantee are unsupported. The dashboard reports engine compute time.

## Populated dashboard on loopback

From the repository root, run this Python block in the project interpreter. It creates a fresh scratch database and prints its path.

```python
from pathlib import Path
from tempfile import mkdtemp
from gatekeeper.decision_api import DecisionEngine

db = Path(mkdtemp(prefix="dashboard-demo-")) / "decisions.db"
engine = DecisionEngine(db_path=db, lab_mode=True)
for name, address, pty in [
    ("batch", "127.0.0.2", False),
    ("terminal", "127.0.0.3", True),
    ("return", "127.0.0.3", False),
]:
    for stage in ("S1", "S2", "S3"):
        engine.decide(name, stage=stage, source_ip=address,
                      features={"has_pty": int(pty and stage == "S3")},
                      provenance="SYNTHETIC")
print(db)
```

Use the printed path for DB_PATH:

```sh
python -m dashboard.app --db "DB_PATH" --mode LAB --host 127.0.0.1 --port 8105
```

Open http://127.0.0.1:8105/ and select Mission Control. The decision engine assigns tiers using its LAB_DEMO policy. All inputs carry SYNTHETIC provenance.

## Dashboard navigation

Dashboard (/), Mission Control (/mission), Session Forensics (/session), Visitor Atlas (/visitors), Deception Engine (/deception) and Model & Research (/ml). The Evidence & Proof footer links to Evidence Vault, Resource Observatory, Replay, Detector and Lab Console.

Without DASHBOARD_MASKING_SALT, the dashboard uses an unsalted SHA-256 visitor mask. Set a fresh demo key before starting the dashboard to use HMAC-SHA256 (dashboard/decision_views.py).
PowerShell: `$env:DASHBOARD_MASKING_SALT = python -c "import secrets; print(secrets.token_hex(32))"`
Bash: `export DASHBOARD_MASKING_SALT="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"`
