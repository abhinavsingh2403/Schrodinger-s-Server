# HANDOFF.md: Model Handoff & Progress Ledger

## STATUS & PROGRESS ACCOUNTING

Current weighted checklist: [docs/STATUS.md](docs/STATUS.md). Historical checkpoints follow.

## Current audit findings (supersedes earlier performance claims)

| Task | Status | Command | Evidence / limitation |
|---|---|---|---|
| T1 | PARTLY | `python -m analysis.exp0_robustness; python -m analysis.exp0_robustness --supplement; python -m analysis.exp0_family_comparison` | Baseline sensitivity is robust; gradient-boosting family unavailable. See ROBUSTNESS.md. |
| T2 | DONE | `python -m analysis.exp0_bootstrap_diag; python -m analysis.exp0_train --train-models` | Fixed unordered cluster iteration; official results regenerated. Concentration and weighted sensitivities recorded. |
| T3 | PARTLY | `python -m analysis.exp0_artifact_checks; python -m analysis.exp0_event_order` | Shuffle sanity check fails; parameter events observed after commands. Size/var ordering remains unverified. |
| T4 | DONE | `python -m pytest -q analysis/test_exp0_report_hygiene.py` | Generated CSV, JSON and reports explicitly mark aggregate proxies without changing scores. |
| T5 | DONE | `python -m analysis.exp0_audit_ledger` | Tag timestamps, target commits and historical stage rows copied from Git into DECISIONS.md. |
| T6 | DONE | `python -m analysis.progress_accounting` | Weighted completion 40.0% from the required checklist. |
| T7 | PARTLY | `python -m analysis.exp0_audit_report --verify-pins` | Pins match the inspected project environment and index. Human must confirm it was the original run environment. |
| T8 | DONE | `python -m analysis.exp0_audit_report --refresh-reports` | UTC run date; generated root and results reports are identical. |
| T9 | PARTLY | `python -m pytest -q gatekeeper/test_model_inference_parity.py gatekeeper/test_policy.py sensor/test_adaptive_server.py` | Local checks pass; Linux collection fails on missing lark; dashboard truthfulness checks fail. |

### Executed test suite

```text
........................................................................ [ 67%]
...................................                                      [100%]
=========================== short test summary info ====================SKIPPED [1] sensor\test_spike_s1_poc.py:20: Twisted Conch required for Cowrie in-process tests
107 passed, 1 skipped in 4.12s
```

Initial default Python could not import pytest; the project virtual environment was used. Restricted local HTTP access initially failed; the permitted loopback test run succeeded.

### Scientific interpretation

Reporting-only baseline verdict: **robust**. Best test rule: R7_decision_tree; official selection remains validation-based.
Bootstrap verdict: both a reproducibility bug and a strong data-concentration effect. Sorting cluster IDs fixes process-dependent draws; the broad S3 distribution persists.
S3 cluster diagnostics: `{"clusters": 1213, "concentration": {"top_1": {"clusters": 1, "sessions": 31313, "positives": 0, "session_share": 0.31066641532646116, "positive_share": 0.0}, "top_10": {"clusters": 10, "sessions": 83480, "positives": 4572, "session_share": 0.8282321192939985, "positive_share": 0.5304559693699965}, "top_one_percent": {"clusters": 13, "sessions": 84654, "positives": 4572, "session_share": 0.8398797535543143, "positive_share": 0.5304559693699965}}, "full": {"point_delta": 0.1768, "ci": [0.0052, 0.6125], "median": 0.18820693168474606, "draws": 10000, "below_zero": 50, "above_point_three": 3716, "above_point_five": 1761, "exact_zero": 0}, "exclude_top_one_percent": {"point_delta": 0.2802, "ci": [0.1961, 0.3966], "median": 0.2798524396699166, "draws": 10000, "below_zero": 0, "above_point_three": 3161, "above_point_five": 0, "exact_zero": 0}, "weight_cap": 362, "capped": {"point_delta": 0.1768, "ci": [0.2371, 0.5105], "median": 0.35437619002470727, "draws": 10000, "below_zero": 0, "above_point_three": 8449, "above_point_five": 109, "exact_zero": 0, "point_delta_note": "Point delta is the original unweighted point; CI and median use capped cluster weights."}}`
S2 exact-zero bootstrap draws: 1192. Equal capture occurs in these draws; this does not mean the two score vectors are identical.
Shuffle test recall: 0.65053951. This fails the requested near-budget sanity check; it is a leakage/bug signal requiring investigation, not by itself proof of leakage.
Removing session parameters gives recall 0.10256410; removing all channel groups gives 0.10175194.
Transfer-labelled sessions account for almost all captured positives; direct-tcpip-only sessions have no captured positives. This supports transfer-artifact discrimination, not a broad interactive-attacker claim.
Event-order evidence: `{"sampled_day": "../logs_by_day/2025-06-27.json.gz", "sample_events": 679, "order": {"cowrie.client.size": {"before_first_command": 0, "after_first_command": 0, "sessions_with_command_and_feature": 0}, "cowrie.client.var": {"before_first_command": 0, "after_first_command": 0, "sessions_with_command_and_feature": 0}, "cowrie.session.params": {"before_first_command": 37, "after_first_command": 2, "sessions_with_command_and_feature": 37}}, "limitation": "Partial one-day stream; ordering is stored log order, not independently timestamp-validated chronology. It is not a guarantee that whole-session counters are prefix-only. TODO(verify): complete per-session prefix comparison."}`

### Official result and viva-safe statement

Gate 0 Outcome: PASS-ML - ML adds significant early triage signal before any command (Stages: S3).

1. The regenerated aggregate-only evaluation reports PASS-ML at S3, with ML recall 0.2919 and baseline recall 0.1151.
2. The fixed day split is a nine-day sample, and source-IP purging introduces survivorship bias.
3. The result followed an exploratory path with test results visible, so it is exploratory-confirmatory.
4. The gain mainly concerns transfer-labelled sessions; shuffled-label and event-order checks undermine a causal pre-command interpretation.
5. Event-level prefix validation and unresolved integration checks are required before stronger scientific or deployment claims.

### Integration audit

- Parity: PASS for the existing handcrafted counter/event fixture and model scores; it does not read a parquet row, compare every feature, or establish one shared extraction module.
- Budget: PASS for the existing exhaustion fixture. The counter is lifetime decisions per policy instance, resets on restart, permits a warmup and memory/current-tier exceptions, and does not count unique sessions. T3 takes another branch.
- Decision scoring: only S3 uses the saved model. Other stages and exception fallbacks use placeholder constants, not fitted rule probabilities. Source-extracted score-return statements:
```python
return 0.05, "rule_r0_random", "R0_random"
return 0.05, "rule_r0_random", "R0_random"
return 0.10, "rule_r7_decision_tree", "R7_decision_tree"
return 0.70, "rule_r1_login_success", "R1_login_success"
return 0.40, "rule_r6_failed_logins", "R6_failed_logins"
return 0.1151, "rule_r6_failed_logins", "R6_failed_logins"
return 0.80, "rule_r2_pty_requested", "R2_pty_requested"
return 0.35, "rule_r6_failed_logins", "R6_failed_logins"
return 0.20, "heuristic_command_base", "HeuristicCommand"
return 0.85, "heuristic_command_chain", "HeuristicCommand"
calibrated_th = float(metadata.get("threshold_10pct_budget", 0.045197))
calibrated_th = float(metadata.get("threshold_10pct_budget", 0.045197))
```
- Model-loading threshold defaults and zero-score exception paths are also constants; see gatekeeper/decision_api.py. They are not empirical probabilities.
- Linux: attempted `wsl -d kali-linux --cd <repo> -- python3 -m pytest -q sensor/test_spike_s1_poc.py sensor/test_adaptive_server.py`; collection failed with `ModuleNotFoundError: No module named lark`. Integration with real Cowrie did not execute successfully in this task. Windows skips Twisted-dependent tests.
- Dashboard: FAIL. JSON and decision-database sources coexist with numeric fallbacks, static fabricated live rows and random simulated updates in dashboard/templates/index.html. Panel labelling is not consistently tied to actual provenance.
- Detector: harness/detector_runner.py correctly says EVAL H4 NOT YET EVALUATED; a visible dashboard notice now repeats that status and identifies synthetic demonstration data. Real held-out replay is NOT DONE: harness/replay/replay_engine.py builds SYNTHETIC command templates from counters.

### TODO(verify) and human next steps

- Investigate shuffled-label ranking and validate all channel counters against complete event-level prefixes; size/var ordering was not observed in the small sample.
- Review tie-bin averaging versus the fixed-random-tie point statistic; no estimator redesign was made.
- Confirm original run environment and exact saved-model identity beyond matching recall; review the omitted gradient-boosting family and ignored grid dimensions without retuning on test.
- Install/reconcile the approved pinned Linux dependencies separately, then rerun real Cowrie integration. No packages were installed in this audit.
- Repair dashboard synthetic/live labelling and session-level budget accounting in separate reviewed work.
- Review the commits, push manually, and only then consider exp0-v3/eval-v3. No tags or remote branches were changed.

### Executed integration-test evidence

Parity tolerance assertion from the executed test:
```python
assert abs(prob_offline - prob_live) < 1e-6, f"Parity mismatch: offline={prob_offline}, live={prob_live}"
```

Budget exhaustion fixture from the executed test:
```python
def test_policy_budget_ceiling_enforcement() -> None:
    policy = EscalationPolicy(threshold_t2=0.50)
    policy.max_escalation_fraction = 0.10
    policy.total_decisions = 200
    policy.escalated_decisions = 25  # 12.5% > 10%
    # With budget exhausted, a fresh session at T1 without memory should damp to T1
    tier = policy.decide_tier(current_tier="T1", model_score=0.60)
    assert tier == "T1"
```

---

### QUESTIONS

- **Docker Compose Networking Suspicion (G8 - Verified via Docker Documentation & Networking Spec)**:
  - In `infra/docker-compose.yml`, `internal_honeypot_net` is declared with `internal: true` while `sensor` publishes port `127.0.0.1:2222:2222`.
  - *Doubt*: Per Docker documentation on `--internal` bridge networks, Docker does not configure a default gateway on internal bridges, preventing any container from communicating outside the bridge. While host DNAT routes incoming packets into the container, return TCP packets to the host interface may be dropped by the kernel when routing tables lack a gateway.
  - *Recommendation for Human Review*: Verify on the target Linux machine whether bidirectional SSH traffic succeeds over `127.0.0.1:2222` with `internal: true`. If TCP resets occur, consider dual-homing the `sensor` (one ingress bridge for the published SSH port, and an internal bridge for unrouted Gatekeeper communication).



## Codex review follow-up — REMAINING

Q1 PARTLY: portable command metadata and historical evidence migration implemented; generated reports no longer contain the prior operator paths. Those paths remain in Git history; no history rewrite was performed.
Evidence: results/exp0/q1_tests.json and q1_initial_tests.json preserve Windows runs; q1_wsl_tests.json preserves the passing WSL run. Windows still fails the existing decision-latency benchmark; documentation checks pass. No timing thresholds were weakened.
REMAINING: resolve Windows latency gate and finish Q1 tracked-file privacy audit; implement Q2 independent-memory live proofs; Q3 evidence-derived statuses/warning/manifest robustness; Q4 concise interactive-demo handoff; optional Q5 package check; mandatory V clean committed-clone installation and live proofs.
TODO(verify): V has NOT RUN; existing WSL validation is not clean-clone validation. Do not describe this follow-up as complete.
Human next steps: review subsequent completed commits before pushing; decide separately whether to rewrite historical path exposure. No tags or push in this follow-up.

### Codex A/B/C checkpoint — REMAINING
A: repeated portable timing evidence is in results/exp0/live_latency_windows.json and live_latency_linux.json. Windows isolated runs pass but the full suite intermittently fails; its timing benchmark now defaults to an explicit host-sensitivity skip, with SCHRODINGER_RUN_TIMING=1 for opt-in measurement. WSL retains original thresholds. Specific host cause remains TODO(verify); reported maxima are maxima of per-run p99, not worst individual requests.
REMAINING B: inspect historical S2 inputs where available, use the existing separate --db option per scenario, add fresh/remembered/down tests, rerun live_sensor_proof with real score/tier rows and commit after green tests. Do not tune policy.
REMAINING C: add at most ten lines of code-cited interactive demo design after B, then test and commit. No B or C implementation was started in this checkpoint.

### Codex B/C completion and interactive demo design
B: independent scenario databases and score rows implemented in analysis/live_sensor_proof.py; see generated live_sensor_proof.json for decisions and diagnostic replay.
Visitor identity is HMAC-SHA256 of source IP with the configured salt (gatekeeper/visitor_memory.py:28); shared loopback sources share memory within a database.
Remembered highest tier supplies a monotone floor (gatekeeper/policy.py:189); fresh databases isolate memory and reset budget accounting.
S1 runs after NEWKEYS (sensor/run_sensor.py:73); S2 after each auth result and S3 on session.params (sensor/run_sensor.py:38).
Commands trigger S4 then S5 (sensor/adaptive_server.py:261); escalation applies filesystem overlays (sensor/adaptive_server.py:336), including opt/deploy/config.env.
Demo two independent sessions with fresh databases; show actual decisions. A T2 file appears only if unchanged policy and budget admit escalation; fresh sessions may remain T1.
Not demonstrated: concurrent channels, validated ML evidence, or S4/S5 ML; command-stage scoring is heuristic.
TODO(verify): historical first-S2 exact inputs, memory and budget were not preserved in the committed proof; current successful-auth replay explains scoring but cannot reconstruct that historical admission.
Earlier B/C REMAINING entries above are superseded here; broader Q/V work remains outside this A/B/C block.

### Historical first-S2 audit follow-up
Retained historical SQLite evidence and prior-policy replay are generated in results/exp0/live_historical_proof.json by analysis/live_historical_proof.py. The database has no durable budget tables. The prior policy startup allowance reproduces the observed S1-to-S2 escalation using recorded scores with fresh counters and T1 memory. This explains a compatible mechanism; the original running code revision, input features, exact in-memory counters and visitor snapshot were not logged and remain TODO(verify). Current replay must not be presented as historical state recovery.

## Gemini worktree evaluation notes (Tasks M1 & M2)

### Task M1: Decision latency benchmark measurement
- **Test ID**: `gatekeeper/test_model_inference_parity.py::test_decision_latency_benchmark`
- **Thresholds**: Pure ML inference `p50 < 0.05ms` (50 us); Full decision pipeline `p50 < 6.0ms`, `p95 < 12.0ms`.
- **Windows (5 isolated runs)**:
  - Pipeline p50 per run: [3.788, 3.812, 4.167, 4.151, 4.157] ms
  - Pipeline p50 median: 4.151 ms, max: 4.167 ms (Pipeline p95 max: 6.545 ms, p99 max: 15.838 ms; Pure ML p50: 1.60 us)
  - Isolated pass/fail: 5 passed, 0 failed (5/5).
- **WSL (5 isolated runs)**:
  - Pipeline p50 per run: [3.464, 3.096, 2.943, 3.199, 3.928] ms
  - Pipeline p50 median: 3.199 ms, max: 3.928 ms (Pipeline p95 max: 6.701 ms, p99 max: 10.447 ms; Pure ML p50: 1.05 us)
  - Isolated pass/fail: 5 passed, 0 failed (5/5).
- **Diagnosis**: Hypothesis: The intermittent test failure on Windows during full-suite runs (recorded p50=49.309ms vs 6.0ms threshold) is an OS benchmark timing artifact caused by SQLite WAL disk flush and NTFS tempfile I/O contention under concurrent test suite load, rather than an algorithmic or pure ML slowdown (pure ML inference p50 is 1.60 us on Windows and 1.05 us on WSL).

### Task M2: WSL package check
- Output of `python -c "import sklearn; print(sklearn.__version__)"` in WSL `.venv`: `ModuleNotFoundError: No module named 'sklearn'`
- TODO(human): install scikit-learn in the WSL venv

### Task M5: Fresh-memory demo runs and decision table
- **WSL Runbook (Human execution)**:
  Do NOT run `git pull` in `~/schrodinger` (holds uncommitted work). Instead, clone/copy the `gemini-g12` branch into a clean folder `~/schrodinger-verify` (per Task M3 procedure) and execute:
  ```bash
  cd ~/schrodinger-verify
  bash harness/demo/run_lab_demo.sh
  ```
- **Expected vs Bad Outcomes**:
  - **GOOD**: `bot_like` scenario stays at T1 through S1/S2/S3 (low score, within budget); `interactive` and `transfer_like` scenarios escalate to T2 upon reaching trigger thresholds.
  - **BAD**: Every scenario escalates to T2 at S1, or `bot_like` escalates to T2 (if this occurs, report the stage and score; do not alter threshold definitions).
- **Decision Table Schema & Output**:
  - `decision_log` table columns verified via SQLite: `(id, session_id, visitor_id, stage, score, tier_decided, latency_ms, timestamp)`.
  - Stored: `session_id`, `stage`, `tier_decided`, `score`.
  - Column `threshold` is NOT stored in `decision_log`: labeled `TODO(verify): threshold column not stored in decision_log schema`.

### Task M6: Demo design note
1. **Stage Evaluation Events**: S1 at `ssh_NEWKEYS` (`sensor/run_sensor.py:73`); S2 at `cowrie.login.success/failed` (`sensor/run_sensor.py:38-39`); S3 at `cowrie.session.params` (`sensor/run_sensor.py:40-41`); S4 (first command) and S5 (subsequent commands) at `cowrie.command.input` (`sensor/run_sensor.py:42-43`, `sensor/adaptive_server.py:265,272`).
2. **Escalation & Visibility**: `_evaluate_stage` calls `escalate_to()` (`sensor/adaptive_server.py:303`), firing `_apply_fs_overlay` (`sensor/adaptive_server.py:341-360`) which populates T2 decoys (`/opt/deploy/config.env`, `/var/www/html/index.html`) in Cowrie's active filesystem; visitor sees them on subsequent commands.
3. **Interactive SSH**: Plain `ssh -p 2222` connects to Debian 12 shell (`srv-app-01`); initial `cat /opt/deploy/config.env` returns `No such file`, but returns decoy DB credentials once escalated.
4. **Demo Design**: `harness/demo/run_lab_demo.sh` provisions a fresh `--db` per scenario (M5) to ensure initial T1 visitor memory; live switching demonstrates in-session escalation via sequential commands (`analysis/live_switch_proof.py`, noting lab threshold overrides).
5. **Limitations (NOT Demonstrated)**: Concurrent multiplexed channels on one transport are not demonstrated; live switching uses lab threshold overrides (`S2=1.1, S3=1.1`) rather than pure ML weights; S4/S5 ML was not evaluated on event data.

### Task 1: Debian 12 identity consistency runbook (WSL)
- **Generation & Consistency Verification**:
  ```bash
  python3 -m sensor.build_honeyfs
  python3 -m pytest -q infra/test_identity_consistency.py
  ```
- **Live Cowrie Verification**:
  When Cowrie starts, verify banner and uname match Debian 12:
  ```bash
  ssh -p 2222 admin@127.0.0.1 "uname -a"
  # Expected: Linux srv-app-01 6.1.0-21-amd64 #1 SMP PREEMPT_DYNAMIC Debian 6.1.90-1 (2024-05-03) x86_64 GNU/Linux
  ssh -p 2222 admin@127.0.0.1 "cat /etc/os-release"
  # Expected: PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"
  ```

### Task 2: Attacker script execution and Gatekeeper DB notes
- **Live Attacker Execution (WSL)**:
  Run attacker scenarios with json line output:
  ```bash
  python3 -m harness.attackers.bot_like --host 127.0.0.1 --port 2222
  python3 -m harness.attackers.interactive --host 127.0.0.1 --port 2222
  python3 -m harness.attackers.transfer_like --host 127.0.0.1 --port 2222
  ```
  Each scenario authenticates via `SSH_ASKPASS` without argv password leakage, returns 0 on success, or exits with non-zero code upon SSH returncode 255.
- **Gatekeeper DB Verification**:
  Inspect the Gatekeeper SQLite database after the runs to verify recorded decisions:
  ```bash
  sqlite3 gatekeeper/gatekeeper.db "SELECT session_id, stage, score, tier_decided FROM decision_log ORDER BY id DESC LIMIT 10;"
  ```

### 2026-11-15 lab-profile redesign — REMAINING
A PARTLY: gatekeeper/capture_lab_evidence.py captures unchanged lab-mode scenarios in the clean Linux checkout with temporary state. Generated observations and real fixtures are in results/exp0/lab_policy_evidence.json and harness/demo/fixtures/lab_policy_capture.json. Linux full suite passed; Windows full-suite invocation still requires its final result.
Observed: interactive has PTY at S3; bot_like and transfer_like do not. Command sessions contain only their own command, so no S5 is observed. All scenarios reach T2 under the existing lab profile. Adapter command fields differ from extractor replay; use adapter_replay for actual launcher inputs.
Finish A: add explicit PTY/transfer/direct-tcpip summaries and score_source capture (currently schema limitation is disclosed); S1 NEWKEYS is not reconstructible solely from JSON. Preserve real fixture provenance.
B NOT STARTED: write semantic rule before implementation; PTY can separate interactive, but current adapter fields do not identify transfer semantics. Do not tune command length/token thresholds. Decide and document whether to expose verified semantic command evidence via the shared extractor or report transfer inseparability. Add captured-fixture default-regression/hash tests and fix lab S3 threshold precedence.
C NOT STARTED: migrate policy_profile with UNKNOWN for historical rows, DEFAULT/LAB_DEMO for newly constructed engines, response field and validation/migration tests. Dashboard owner must add policy_profile to decision-log SELECTs and an explicit DEFAULT/LAB_DEMO/UNKNOWN badge.
D NOT RUN: rerun revised LAB_DEMO and DEFAULT on fresh per-scenario state; generate lab_policy_proof.json; capture T2 file evidence only if actually observed.
E NOT STARTED: mark superseded decisions, correct provenance flag claim, fix only README tail log paths. API provenance remains client supplied; presentation wording must say launcher-level enforcement.
Attacker owner: interactive currently opens one connection per command; sustained-session command-count demonstrations require a separate harness change. Do not edit attackers in this block.
No policy change, push, or tags in this checkpoint.
Windows full-suite run was interrupted after it did not finish during this checkpoint; no Windows pass count is claimed. Rerun and collect the tail before completing the remaining tasks.

### 2026-11-15 A–F completion follow-up
Supersedes the prior lab-redesign REMAINING checklist. B/C/D/E/F implemented and verified. A real observations and captured fixtures retained; original decision schema did not store score_source, so historical source remains unavailable rather than invented. New live proof stores actual source/profile per decision. S1 inputs are not reconstructed from Cowrie JSON because NEWKEYS is a transport hook.
Feature interpretation: interactive requests PTY at S3; bot_like and transfer_like do not. S4 command length/token count differ but do not identify transfers semantically; no S5 is reached because attacker commands use separate connections. LAB_DEMO triggers only on PTY; transfer_like remains T1 by design. This demonstrates a mechanism, not ML evidence.
Evidence: lab_policy_proof.json contains fresh-state DEFAULT and LAB_DEMO sessions, actual sources, profiles, provenance and source-file hashes. lab_t2_file.json contains actual SSH stdout plus the Cowrie command-input record (JSON events do not themselves contain terminal stdout). lab_identity_before.json and lab_identity_after.json preserve the real identity check.
Launcher identity is read from config/identity.yaml; runtime-resolved honeyfs path and verified environment overrides apply hostname, kernel, architecture and banner. The launcher maps os-release into the virtual filesystem because contents_path alone only updates existing regular nodes. Infra and honeyfs were not edited.
Dashboard owner: extend DashboardDataProvider decision SELECTs in dashboard/app.py at the get_stats query selecting session_id/tier_decided/latency_ms/provenance and the get_recent_decisions query selecting session_id/visitor_id/stage/score/tier_decided/latency_ms/timestamp/provenance to include policy_profile. Return it per row; add a separate DEFAULT/LAB_DEMO/UNKNOWN policy badge beside decisionsSourceBadge, with mixed-profile handling. Do not replace provenance badges.
Attacker owner: sustained-session S5 demonstrations require commands on one SSH connection; transfer evidence requires a verified semantic feature/event available to the decision call. No attacker change was made here.
API /decide accepts client-supplied valid provenance including LIVE; LIVE exclusion is launcher-level enforcement only, not authenticated provenance. Slides must say launcher-level.
TODO(verify): historical score_source/S1 input reconstruction unavailable; external deployment, dashboard policy badge, and sustained-session attacker changes are outside this block. No tags or push.

### 2026-11-15 — Constant-S3 follow-up completed
A: lab_s3_diagnosis.json records full-precision stored/recomputed DEFAULT scores, canonical live/offline vectors, missing-field checks and the frozen model PTY weight/range effect. Vectors are nonzero and match offline counters; PTY changes cnt_client_size. Four-decimal rendering hides the small score difference. No feature bug or weight change was required. S4 adapter fields differ by command length/tokens but do not prove transfer semantics; separate-command scenarios never reach S5.
B/C: previously implemented lab PTY trigger, calibrated-threshold precedence protection, profile migration/validation and default regression tests remain green. Transfer-like remains T1 by the documented semantic limitation; this is a mechanism demo, not ML evidence.
D: existing lab_policy_proof.json retains the real per-session profile comparison; lab_t2_file.json proves LAB_DEMO readability and new lab_default_file.json proves absence under DEFAULT using scripted SSH stdout and Cowrie command-input evidence.
F: declared kernel_build_string is now read from unified identity; mirrored sensor identity was synchronized to satisfy the existing invariant. lab_identity_declared_build.json contains actual hostname, nonempty os-release and uname output. Existing launcher virtual-file mapping works; no custom pickle or human createfs action is needed.
Validation: full Windows and Linux suites passed after these changes. Linux used the freshly updated verification clone with only scoped working changes copied for validation; runtime state stayed temporary. Prior clone copies were preserved in a stash, not discarded.
P3 owner reminder: earlier DECISIONS supersession/provenance and README log-path corrections already landed; maintain them. /decide provenance remains client supplied, including LIVE: say launcher-level enforcement. Dashboard policy-profile SELECT/badge changes remain assigned as detailed in the preceding A–F handoff. Sustained-session attacker changes remain with their owner.
TODO(verify): historical S1 input and historical unlogged score-source reconstruction remain unavailable; current diagnosis uses captured vectors and frozen scores. No new default-policy, model, infra, honeyfs, dashboard or README edits. No push or tags.

### 2026-11-15 — Dashboard policy badge completed
Dashboard stats and recent-decision queries now read policy_profile, with a read-only fallback for databases predating that column. API responses expose normalized row profiles and aggregate DEFAULT/LAB_DEMO/UNKNOWN/MIXED independently of traffic provenance. The stream badge summarizes only displayed rows; sensor stats summarize all rows. Mixed known/unknown stays MIXED, empty data stays UNKNOWN.
The decision stream shows a separate policy badge and per-row profile below the tier. LAB_DEMO is labelled mechanism demo; tooltip explicitly disclaims ML evidence. Failed or unavailable fetches reset the policy summary to UNKNOWN. Existing provenance labels and filters remain independent.
Validated full Windows pytest suite and inline JavaScript syntax. Browser visual inspection was not run. This closes the dashboard-owner item in preceding handoffs; sustained-session attacker work remains pending. No push.

### 2026-11-16 — S1/S2/S3 live showcase
Source binding and same-connection S5 escalation have real generated proofs under results/demo. S3 checks each scene from the database and prints ALL SCENES PASS only when all predicates pass. Labels are LAB_DEMO_NOT_ML. Run the following from an activated WSL repository environment; use the temporary database printed by the runner for the second terminal.
    bash harness/demo/run_showcase.sh --fast
    python -m harness.demo.ticker --db <temporary-db-printed-by-runner>
Runner owns and cleans up its processes/state, including Ctrl+C. Source IPs are separate loopback visitors. Ticker is read-only and emits UNKNOWN for legacy policy columns.

### 2026-11-16 — T1 concurrency measurement complete
Run python -m analysis.concurrency_probe --production in the WSL verification checkout. Results/cost/concurrency_probe_before.json preserves serial and isolated-threaded measurements; results/cost/concurrency_probe.json contains the production-after measurement. Each records raw round-trip samples separately from persisted engine-compute summaries, observation deadline, exceedances, errors and BrokenPipe counts.
The comparison supports single-threaded handling as a contributing cause; production now uses ThreadingHTTPServer. ConnectionResetError was observed in the serial peak-concurrency run and absent in the threaded comparison/after run. Atomic SQLite admission, unique-session counting and restart persistence pass concurrent HTTP tests. The sensor timeout remains unchanged.
TODO(verify): residual peak-concurrency round trips still exceed the sensor timeout. No claim of a universal deadline guarantee, no attribution of the residual to an unmeasured cause. This probe uses simulated HTTP requests and a longer client observation deadline; its exceedances are not measured sensor fail-cheap counts. Engine-compute time excludes request queuing and transport.
S1/S2/S3 and T1 are completed and committed separately. All real Cowrie/probe runs used the native Linux verification checkout with scoped copies of pending changes and temporary state; recorded commit identifies its base, not an assertion that the working tree was pristine. Prior verification work was preserved in a stash. Full Windows and Linux suites passed. Skipped tasks remain S4/S5 and T2–T6. No push or tags.
### 2026-11-15 — gemini-ui live session view
Scope: dashboard only; isolated gemini-ui worktree. Original checkout files were not edited. The app-managed worktree location differs from the requested sibling location.
Design decision: serve a dedicated dependency-free live template at / while preserving the existing research template and truthfulness contracts at /research. The live view has no cost metrics. /api/sessions summarizes all database decisions, not only the recent-row limit; this ensures older LAB_DEMO rows keep the warning visible.
Sessions use first observed decision order for returning-visitor detection. S1–S5 show the last observed tier at each stage; transition markers retain observed tier changes. Missing stages are explicitly absent, not inferred. Counts and escalation fraction use unique sessions; median compute time uses returned decision latency values. These are engine compute times, not end-to-end latency. Search/tier filters affect displayed sessions, not global KPIs or the LAB_DEMO warning.
UI polling is serialized with a two-second delay between completed requests; unchanged rows retain their DOM nodes, filters and scroll container. Offline/error states clear metrics to NO DATA and retain the prior LAB_DEMO warning conservatively. Session details render untrusted values using textContent, with per-decision provenance, policy and score source.
Validation: full pytest suite passed; original truthfulness/provenance tests unchanged. Added database-backed metric, returning visitor, empty/default/lab render and older-LAB-row warning tests. Inline JavaScript syntax checked. TODO(human): projector/browser visual review at 1280x720; automated render tests do not substitute for a browser screenshot.
Human live check: in WSL run `python3 dashboard/app.py --host 127.0.0.1 --port 8080 --db /tmp/<the demo db>` then open http://127.0.0.1:8080 while `harness/demo/run_showcase.sh` (Astra) runs. Confirm warning, stage transitions, returning visitor labels, filtering during refresh, and empty/default/LAB_DEMO states. Use a checkout containing the gemini-ui commits.
No dependencies, tags or push. Integrate gemini-ui separately; do not overwrite another agent's checkout.

Final integration: plotting pin pending approval. WSL system matplotlib is 3.10.9+dfsg1. Windows project venv lacks it.

Docker: NOT operational. Docker Desktop Linux engine pipe was unavailable. Automatic review blocked the requested publish_net and container-wide listener. No Docker deployment changes landed.
REMAINING: implement and review Docker topology before running these commands. Docker alone does not block publish_net egress. Launcher Twisted restrictions and host egress_firewall.sh are separate controls (firewall NOT RUN).
After implementation: `docker compose -f infra/docker-compose.yml --env-file infra/.env.example up -d --build`; verify login/hostname, DB rows and /api/sessions.
Cost NOT RUN: `python -m analysis.measure_cost --tier T1 --sessions 20 --host 127.0.0.1 --port 2222 --container schrodinger-sensor`; then `docker compose -f infra/docker-compose.yml down`.
T1 and T2 are in-process personas. This bot_like scenario measures one container. No T2 measurement or monetary extrapolation.
Safety and reproducibility scripts deferred by Task 3 prerequisite. After implementation: `python -m analysis.safety_check` and `python -m analysis.repro_check`.
Showcase snapshot: `python -m harness.demo.showcase --fast --keep-db demo.db`; open with `python -m dashboard.app --db demo.db --mode LAB`.

Docker: NOT operational. Edge startup failed at host port 8080 (occupied by wslrelay). The final retry emitted these three lines:
 Container schrodinger-final-edge-1 Starting
 Container schrodinger-final-edge-1 Error response from daemon: ports are not available: exposing port TCP 127.0.0.1:8080 -> 127.0.0.1:0: listen tcp4 127.0.0.1:8080: bind: Only one usage of each socket address (protocol/network address/port) is normally permitted.
Error response from daemon: ports are not available: exposing port TCP 127.0.0.1:8080 -> 127.0.0.1:0: listen tcp4 127.0.0.1:8080: bind: Only one usage of each socket address (protocol/network address/port) is normally permitted.
Cowrie reached SSH-ready. Sensor example.com:80 failed in DNS resolution. Direct-IP egress unverified. Only edge joins both networks. Compose down completed.
After freeing port 8080: docker compose -p schrodinger-final -f infra/docker-compose.yml --env-file infra/.env.example up -d --build
WSL: python -m harness.attackers.interactive --host 127.0.0.1 --port 2222 --username root --source-ip 127.0.0.3
Verify hostname: ssh -p 2222 root@127.0.0.1 hostname
Compare: docker compose -p schrodinger-final -f infra/docker-compose.yml exec gatekeeper python -c "import sqlite3;print(sqlite3.connect('/app/data/gatekeeper.db').execute('select distinct session_id from decision_log').fetchall())" and curl http://127.0.0.1:8080/api/sessions
Cost NOT RUN. Only after acceptance: python -m analysis.measure_cost --tier T1 --sessions 20 --host 127.0.0.1 --port 2222 --container schrodinger-sensor
Cleanup: docker compose -p schrodinger-final -f infra/docker-compose.yml down
Audit and reproduction: python -m analysis.safety_check and python -m analysis.repro_check (fresh clone of f1d2aa6 passed; inspect redacted audit findings).
Docker operational. WSL interactive SSH uname showed srv-app-01; decision_log and /api/sessions had identical nonempty session sets. Numeric egress: OSError [Errno 101] Network is unreachable. Named egress: socket.gaierror [Errno -3] Temporary failure in name resolution. LAB_DEMO_NOT_ML.
Measured bot_like (T1 behaviour) in one sensor container. T1/T2 are in-process personas. All decisions logged during this run were T2. No separate T2 workload measurement, rupee figures or extrapolation. Samples were collected after each bot_like run.
Hash-like 32/40/64-hex tokens are counted for information; a hash match alone does not confirm a secret.
Private key headers and other long hex candidates remain failing findings. No secrets confirmed by this triage.
IPv4 literals in test fixtures are allowed, along with the specific declared decoy value in its two files.
Other unexpected addresses remain individually listed for review.

Docker lab stack operational. Only the edge publishes ports on host loopback. Sensor and gatekeeper use the internal network only. Both direct-IP and named sensor egress failed in the observed check. The edge hides the client source address. Docker visitors share one masked ID, so visitor memory merges them even with --source-ip. Multi-visitor and returning-visitor scenes are demonstrated only in native WSL.
The original results/cost_model.json is not a clean T1 measurement. Visitor memory was shared and all 400 decisions were T2. CPU samples taken after each run while idle are not meaningful. Only one-container memory may be quoted, without a tier claim: mean 116.84 MB, peak 122.4 MB.
The current cost_model.json samples the mixed DEFAULT bot_like run during activity. Tier counts and interpretation were added from a read-only copy of the stopped volume database.
results/cost/cost_model_confounded_T2.json preserves the earlier LAB_DEMO run with idle samples and all decisions T2.
Neither run measures a clean T1-only or T2-only workload. Both personas share one sensor process.
Quote only descriptive container memory without a tier claim. CPU is timing-sensitive, earlier CPU samples were idle, and neither run supports savings or extrapolation.
Null control reproduced from frozen parquets: see results/exp0/NULL_DIAGNOSIS.md. Run python -m analysis.null_diagnosis --splits results/exp0. Exact prefix recall NOT RUN: no verified runtime boundary in archived events.
Native demo scripts: bash -n and dry-run checked. Real services NOT RUN: bash harness/demo/start_live_demo.sh then bash harness/demo/stop_live_demo.sh "$DEMO_DIR" with the printed directory. Follow docs/DEMO_RUNBOOK.md.
Current accounting preserves the historical weights. See docs/STATUS.md, results/progress.json and the audit findings in results/safety_check.json.
Done: S3 fallback and label-free ablations in results/exp0/NULL_ROOT_CAUSE.md; weighting sensitivity in POSTHOC_CORRECTED.md. Reproduce with python -m analysis.null_root_cause --splits results/exp0 after restoring frozen parquets. Exact decision-time attribution remains unverified.
Docker source preservation: NOT DONE. Cowrie 3.1.6 / Twisted accepted haproxy:tcp:2222 in the installed image, but distinct WSL loopback clients reached the disposable published listener as one peer. A header derived there would repeat that peer. Other internal services also share the sensor network. No PROXY listener enabled.
Repeat on Windows with the built edge image: python -m analysis.docker_peer_check (nonzero means distinct peers were not verified). Native WSL remains the multi-visitor demonstration.
End-to-end PROXY SSH check: NOT RUN because the edge prerequisite failed. After a verified ingress redesign, repeat the interactive harness with each source: python -m harness.attackers.interactive --host 127.0.0.1 --port 2222 --username root --source-ip 127.0.0.2 then repeat with --source-ip 127.0.0.3 and compare masked IDs in /api/sessions.
Done: post-hoc balanced convergence, ablations, shuffle controls and transfer/source-day breakdown. Run python -m analysis.posthoc_ml_eval --splits results/exp0 with frozen parquets. Pre-command-only evaluation NOT RUN pending verified feature timing; after certifying the columns, rerun that command with the verified ladder row.
Done: archived S3 boundary audit in results/exp0/PRECOMMAND_NOT_VERIFIABLE.md. Strict S3 prefix fit and controls NOT RUN. Capture an ordered, session-linked decision marker, implement the verified prefix row and run python -m analysis.posthoc_ml_eval --splits results/exp0 on matching splits.
DONE: opt-in sensor prefix log and native loopback consistency check. WSL in pinned Cowrie venv: python -m analysis.marker_consistency. See docs/EVENT_LOG.md.
Earlier workload attempt: persisted decisions mixed tiers in both Docker workloads. Full cost repeats NOT RUN. WSL: python -m analysis.tier_cost_study --tier T1 and python -m analysis.tier_cost_study --tier T2. Each invocation cleans up its volumes.
DONE: SYNTHETIC prefix mechanism check, shuffle INVALID. Reproduction and human-study NOT RUN commands are in docs/EVENT_LOG.md. Two bot connections lacked S3 markers in the all-session coverage check.
DONE: fresh WSL python -m analysis.marker_consistency reconciled missing markers with the decision database.
DONE: docs/STUDY_PROTOCOL.md, masked label join and participant-disjoint evaluation. Human data NOT RUN: python -m analysis.study_export --events events.jsonl --db decisions.db --labels labels.csv then python -m analysis.prefix_s3_eval --study-export results/study/study_sessions.csv --output human-prefix-report.md.
Historical DEFAULT/PTY workload: final-T2 repeats completed. That comparison did not finish: both fresh attempts ended mixed. Historical session rows unavailable after volume cleanup. See results/cost/COST_PER_TIER.md. WSL: python -m analysis.tier_cost_study --tier T1 and python -m analysis.tier_cost_study --tier T2 then python -m analysis.render_tier_cost.

### Final-tier workloads and offline event feasibility
DONE: The DEFAULT trace identified successful authentication at the first available budget slot. Reproduce in WSL: `python -m analysis.t1_cost_trace`.
DONE: The matched LAB_DEMO runs passed final-tier purity. See results/cost/COST_PER_TIER.md. WSL: `python -m analysis.tier_cost_study --tier T1 && python -m analysis.tier_cost_study --tier T2 && python -m analysis.render_tier_cost`.
DONE: The local event probe supports first auth, first command and third command; S1/S3 boundaries remain unavailable. See results/exp0/EXPERIMENT1_FEASIBILITY.md. Run `python -m analysis.experiment1_feasibility --cache data/event_prefix_study`.
DONE: Fresh clone, disposable environment, install and tests succeeded (`python -m analysis.repro_check`). Safety audit (`python -m analysis.safety_check`): ipv4 FAIL with 30 findings previously triaged as benign fixtures. See results/repro_check.txt and results/safety_check.json.

### Experiment 1
DONE: Protocol, masked tables and evaluation. See docs/EXPERIMENT1.md and results/exp1/EXPERIMENT1_RESULT.md.
Reproduce: `python -m analysis.experiment1_dataset --cache data/event_prefix_study` then `python -m analysis.experiment1_eval`.
Fixtures: `python -m pytest -q analysis/experiment1_dataset_test.py analysis/experiment1_eval_test.py`.
NOT RUN: S1/S3 lack historical boundaries. Optional boosting families require approval; training commands are in docs/EXPERIMENT1.md.

DONE: S4 cutoff diagnosis. Run `python -m analysis.experiment1_root_cause` with the local Experiment 1 tables.
NOT RUN: H4 and Docker replay. Docker Desktop Linux engine unavailable. No detector scores, replay metrics or filter counts. T3 unimplemented.
Retry prerequisite: `docker version` (Server required), then `docker compose -p schrodinger-final -f infra/docker-compose.yml up -d --build`. Detector and replay protocols remain pending.
Cleanup attempted: `docker compose -p schrodinger-final -f infra/docker-compose.yml down -v`; engine unreachable, no stack started in this task.

DONE: Docker replay completed and volumes removed. Select with `python -m analysis.replay_selection data/event_prefix_study`; run `python -m analysis.lab_trace_replay` in the pinned WSL environment. See results/replay/REPLAY_RESULT.md.
H4 INCONCLUSIVE: isolated detector environment and installed scoring weights recorded. Deep tier comparison NOT RUN; the detector controls its own probe sessions. T3 unavailable. Inspect installed options with `honeypot-auditor --help`.

### Dashboard data contract
DONE — Read-only evidence, progress, summary and session APIs; examples and page shells in docs/FRONTEND_CONTRACT.md.
Start from repo root: `python -m dashboard.app --db gatekeeper/gatekeeper.db`. Point --db at the active lab database for decisions.
Bash: `base=http://127.0.0.1:8080; for p in evidence/index evidence/metrics progress decisions/summary sessions decisions stats arms model exp0 natural_experiment detector; do curl -sS "$base/api/$p"; done`.
Timeline: `sid=$(curl -sS "$base/api/sessions" | python -c "import json,sys; print(json.load(sys.stdin)['sessions'][0]['session_id'])"); curl -sS "$base/api/session/$sid"` requires a recorded session.
Front-end page rendering is pending. Optional event-log API omitted; the timeline uses decision rows.

### Viva evidence review
DONE — Selected viva claims corrected (docs/DOCS_CLAIMS_AUDIT.md). REMAINING — exhaustive statement-by-statement review of all six documents.
NOT RUN — detector comparison. Port occupied; check `docker version` and `Get-NetTCPConnection -State Listen -LocalPort 8080`. Review isolated CLI with `honeypot-auditor --help`.
REMAINING — implement per-command byte capture, latency, paired hash comparison and expanded selection. Existing `python -m analysis.lab_trace_replay` checks input receipt only.

### Completed viva documentation follow-up
DONE — Remaining documentation inventory and scoped descriptions recorded in docs/DOCS_CLAIMS_AUDIT.md.
DONE — Q15 now answers its heading. UTF-8 and mojibake checks cover the reviewed documents.
NOT RUN — Detector preflight awaits confirmation that port is free. Then use the isolated environment: `honeypot-auditor --help` (docs/DETECTOR_PROTOCOL.md).
Verification command: `python -m pytest -q`.

Verification follow-up: withdrew edit-based audit totals, corrected the S2/S3 comparisons against results/exp0/table.csv and the README command bins against results/base_rates.json. External reference metadata remains unverified.
### Frontend corrections
DONE — Corrected rule and ML descriptions, audited persona and deployment claims, added replay/detector evidence and configurable loopback health.
DONE — Windows suite, loopback HTTP smoke and Edge viewport checks recorded in docs/FINAL_FRONTEND_VERIFICATION.md. Audit retained IPv4 findings.
Run `python -m pytest -q` and `python -m dashboard.app --mode LAB --port 8093 --db demo.sqlite`.
Optional static-file service omitted. Native SSH NOT RUN in this frontend check: `bash harness/demo/run_showcase.sh`.
