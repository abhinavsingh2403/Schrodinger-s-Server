# AI-Driven Hybrid Decision Engine

## 1. Objective

The experimental AI-Driven Hybrid Decision Engine enables the trained Stage S3 Logistic Regression classifier ([`models/model_s3.json`](../models/model_s3.json)) to participate meaningfully in adaptive tier selection (`T1` Lite vs. `T2` Hardened) while preserving the system's 10% discretionary escalation budget, returning-visitor memory obligations, upward-only tier monotonicity, fail-cheap safety guarantees, and opt-in `DEFAULT` compatibility.

## 2. Existing System Limitation (Verified Baseline)

In the unmodified `DEFAULT` policy:
- Stage `S2` (Authentication) executes heuristic rule `R1_login_success`, which returns a score of `0.70` whenever `cnt_login_success > 0`.
- `config/policy.yaml` sets `thresholds.tau_v2.S2 = 0.70`.
- Because `0.70 >= 0.70`, every authenticated session immediately recommends `T2` at `S2`.
- Whenever `SessionBudget` has headroom (`escalated < floor(0.10 * total)`), the session consumes a discretionary `T2` slot at `S2` **before** reaching `S3` ML scoring.

Offline baseline reproduction ([`results/hybrid/baseline.json`](../results/hybrid/baseline.json), `N = 120` synthetic sessions):
- Discretionary slots available (`10%`): `12`
- Discretionary upgrades triggered at `S2`: `10` (plus `2` returning-visitor memory obligations)
- Discretionary upgrades triggered at `S3` ML: `0` (despite `60` `S3` ML scores exceeding `0.045197`)

## 3. Updated Architecture

- **Mode Resolution** ([`gatekeeper/decision_modes.py`](../gatekeeper/decision_modes.py)): Resolves `DEFAULT`, `RULE_ONLY`, `ML_ONLY`, or `HYBRID` cleanly from explicit arguments, `DECISION_MODE` env var, or [`config/hybrid_policy.yaml`](../config/hybrid_policy.yaml). `DEFAULT` stays the application default and `LAB_DEMO` (`--lab-mode`) remains dedicated to mechanism demos (`LAB_DEMO_NOT_ML`).
- **Recommendation Isolation** ([`gatekeeper/hybrid_engine.py`](../gatekeeper/hybrid_engine.py)): Separates pure stage recommendation generation (`HybridDecisionEngine.recommend`) from durable budget admission (`SessionBudget.apply`) and SQLite persistence (`decision_log` + `decision_explanations`).
- **Explainability** ([`gatekeeper/decision_explainer.py`](../gatekeeper/decision_explainer.py)): Emits structured reason codes, policy traceability, and additive LR log-odds feature attributions without external dependencies or causal claims.
- **S5 Third-Command Alignment** ([`sensor/adaptive_server.py`](../sensor/adaptive_server.py), [`sensor/run_sensor.py`](../sensor/run_sensor.py)): Under `HYBRID`, dispatches `S4` on command `1`, defers command `2`, evaluates `S5` at command `3` using strictly `commands[:3]`, and excludes commands `4+`, while leaving `DEFAULT` and `LAB_DEMO` unchanged at command `2`.

## 4. Decision Flow Diagram

```mermaid
flowchart TD
    IN["Session Request: session_id, ip, stage, features, current_tier"] --> MEM["VisitorMemory lookup (HMAC-SHA256)"]
    MEM --> FLOOR["Compute mandatory_floor = max(current_tier, memory.highest_tier_served), capped at T2"]
    FLOOR --> MODE{"Active decision_mode"}
    MODE -->|DEFAULT| DEF["Legacy rule + S3 ML scoring"]
    MODE -->|RULE_ONLY| RULE["Rule heuristics only (S3 threshold 0.65); ML never invoked"]
    MODE -->|ML_ONLY| MLO["S3 ML only at validated threshold 0.045197; T1 floor otherwise"]
    MODE -->|HYBRID| HYB["Stage-aware policy"]
    HYB -->|S1| HS1["Collect features; retain mandatory_floor"]
    HYB -->|S2| HS2["Record R1/R6/R7 auth evidence; do not spend T2 slot on login success alone"]
    HYB -->|S3| HS3["Validate model_s3.json -> extract 9 canonical features -> compare against 0.045197"]
    HYB -->|S4| HS4["Evaluate command chaining heuristics"]
    HYB -->|S5| HS5["Enforce 3rd-command boundary; ignore post-3rd command features"]
    DEF --> BUDGET["SessionBudget.apply (BEGIN IMMEDIATE, 10% cap, unique session ledger)"]
    RULE --> BUDGET
    MLO --> BUDGET
    HS1 --> BUDGET
    HS2 --> BUDGET
    HS3 --> BUDGET
    HS4 --> BUDGET
    HS5 --> BUDGET
    BUDGET --> DB["Atomic commit: decision_log + decision_explanations"]
```

## 5. Mathematical Explanation

For Stage `S3`, `PurePythonLogisticRegression` maps the canonical 9-element feature vector `x` using training-set min-max normalization parameters `(mins, ranges)`, weights `w`, and intercept `b` from [`models/model_s3.json`](../models/model_s3.json):

```text
x_norm[j] = (x[j] - mins[j]) / ranges[j]
z = b + sum_j (w[j] * x_norm[j])
z_clipped = min(20.0, max(-20.0, z))
P(value=1 | x) = 1 / (1 + exp(-z_clipped))
```

In `HYBRID` and `ML_ONLY`, the session recommends `T2` at `S3` iff `P(value=1 | x) >= 0.045197` (`threshold_10pct_budget` calibrated on Experiment 0 validation data). Arbitrary weighted score blending (e.g., linear combinations of heterogeneous heuristic and ML probabilities) is avoided because rule scores (`0.70`, `0.80`) are heuristic constants rather than calibrated probabilities.

## 6. Decision Modes

| Mode | Opt-In Mechanism | S2 Auth | S3 Decision | Unusable/Missing Model |
|---|---|---|---|---|
| `DEFAULT` | Default | `R1_login_success = 0.70 -> T2` | `model_s3.json` (`0.045197`) or rule fallback | Rule fallback |
| `RULE_ONLY` | `DECISION_MODE=RULE_ONLY` | Rule heuristics | `R2_pty_requested` / `R6` (`0.65`) — ML never called | N/A |
| `ML_ONLY` | `DECISION_MODE=ML_ONLY` | T1 + mandatory floor | `model_s3.json` (`0.045197`) | Safe fallback to T1 / floor + `MODEL_UNAVAILABLE` |
| `HYBRID` | `DECISION_MODE=HYBRID` | Evaluates R1/R6/R7; defers discretionary upgrade to S3 | `model_s3.json` (`0.045197`) | Configured safe fallback (`rule_fallback` or `fail_cheap_t1`) |

## 7. Feature Extraction & Leakage Prevention

Canonical S3 features (`STAGE_ALLOWED_FEATURES["S3"]` in [`gatekeeper/features.py`](../gatekeeper/features.py)) enforce identical ordering across offline extraction, runtime scoring, and explanations:
`cnt_session_connect`, `cnt_client_version`, `cnt_client_kex`, `cnt_client_fingerprint`, `cnt_login_failed`, `cnt_login_success`, `cnt_client_size`, `cnt_client_var`, `cnt_session_params`.

`extract_canonical_s3_vector` ignores post-decision counters (`cnt_command_input`, `cnt_file_upload`, `cnt_file_download`, `cnt_direct_tcpip_request`, `s4_*`, `s5_*`). Under `HYBRID`, experimental `S5` evaluation excludes commands after index `3`.

## 8. Model Integration & `exp-1` V4 Inspection

- **Live S3 Model**: [`models/model_s3.json`](../models/model_s3.json) (`PurePythonLogisticRegression`, `C=0.01`, `threshold_10pct_budget = 0.045197`). `validate_s3_model_artifact` verifies stage `'S3'`, exact feature list/order, positive scaling ranges, finite parameters, and valid `(0, 1)` threshold; mismatches reject the artifact and trigger safe fallback (`MODEL_SCHEMA_MISMATCH` / `MODEL_UNAVAILABLE`).
- **`exp-1` V4 Shadow Audit**: Inspecting `exp-1` (`models/candidates/s3_precmd_v4/selected_candidate.json`, `V4_Hybrid_TriBlend`, 34-feature schema `s3_precmd_v4`) confirmed V4 is **not live-compatible** on this `landing-page`-based branch because the 25 additional SSH capability and password-class features (`s1_algo_sum`, `s1_has_aead`, `s2_pw_classes`, etc.) and Sprint 18/19 ensemble loaders (`MultiComponentV4Ensemble`, `SchemaGradientBoostingModel`, `SchemaRandomForestModel`) are not present in this branch's runtime extractor. `inspect_v4_shadow_compatibility()` exposes this assessment read-only without modifying `models/model_s3.json` or live tiers.

## 9. Budget Enforcement

`DecisionEngine` delegates final admission exclusively to `SessionBudget.apply(...)` in [`gatekeeper/policy.py`](../gatekeeper/policy.py):
- `floor(0.10 * unique_sessions)` discretionary `T2` ceiling since ledger inception.
- Single SQLite `BEGIN IMMEDIATE` transaction per decision serializing admission, `decision_log`, and `decision_explanations`.
- One session ID consumes at most one slot regardless of repeated stage queries.
- Returning-visitor memory and already-earned `T2` states are mandatory floors (`mandatory_over_cap` tracked separately).
- `T3` remains disabled (`t3_enabled = False`).

## 10. Explainability

Every decision builds a structured explanation ([`gatekeeper/decision_explainer.py`](../gatekeeper/decision_explainer.py)) using reason codes (`ML_ABOVE_THRESHOLD`, `ML_BELOW_THRESHOLD`, `RULE_RECOMMENDATION`, `S2_AUTH_DEFERRED_TO_S3`, `S5_AWAITING_THIRD_COMMAND`, `VISITOR_MEMORY_RETAINED`, `BUDGET_BLOCKED`, `MODEL_UNAVAILABLE`, `MODEL_SCHEMA_MISMATCH`, `MANDATORY_TIER_RETAINED`, `NO_ELIGIBLE_MODEL`, `FALLBACK`) and exact additive log-odds contributions `w_j * (x_j - min_j) / range_j` for LR scoring. Attacker IPs are never stored in explanations or dashboard responses.

## 11. ML Influence Measurement

[`analysis/ml_influence.py`](../analysis/ml_influence.py) computes paired counterfactual evaluation on identical session features, visitor profiles, current tier, and remaining budget headroom comparing ML-enabled vs. non-ML fallback decisions **read-only** (no SQLite writes, no budget consumption, no visitor updates).

## 12. Database Schema Changes

- Added backward-compatible `decision_mode TEXT NOT NULL DEFAULT 'DEFAULT'` column to `decision_log`.
- Added `decision_explanations` table linked via `decision_id` to `decision_log.id` (no duplicate raw `session_id` or raw IP storage) with indexes `idx_expl_decision_id` and `idx_expl_mode`.
- Kept `PRAGMA user_version = 1` and `policy_profile CHECK(policy_profile IN ('UNKNOWN','DEFAULT','LAB_DEMO'))` intact so legacy databases and older dashboard binaries remain readable.

## 13. Experimental Evaluation Summary

Full script output is stored in [`results/hybrid/EVALUATION_REPORT.md`](../results/hybrid/EVALUATION_REPORT.md):
- **Operational Replay (SYNTHETIC, `N = 120`)**: `DEFAULT` and `RULE_ONLY` spent `10/10` discretionary upgrades at `S2` and `0` at `S3`; `HYBRID` and `ML_ONLY` spent `0` at `S2` and `11` at `S3` (`9.17%` budget utilization under `10%` cap), with `41.33%` final-tier counterfactual ML influence and `p50` latency `12.243 ms` (`HYBRID`, `0` timeouts > `200 ms`).
- **Held-Out Historical S3 (`results/exp0/test.parquet`, `N = 100,793`, `P = 8,619`)**: Whole-session retrospective `HYBRID` / `ML_ONLY` achieved `PR-AUC = 0.3483` and `Recall@10% = 0.2920` vs. `RULE_ONLY` (`0.0959`, `0.1128`), `DEFAULT` (`0.0855`, `0.1000`), and `R0_random` (`0.0864`, `0.1030`). Caveat: historical `test.parquet` contains whole-session aggregate counters (`cnt_session_params`, `cnt_client_size`).
- **Prospective Event-Prefix S3 Verification**: **NOT RUN** (historical daily S3 traces lack verified pre-command boundary logs per `EXPERIMENT1.md`).

## 14. Configuration Instructions

```powershell
# Default backward-compatible mode (application default)
.\.venv\Scripts\python.exe -m gatekeeper.decision_api --host 127.0.0.1 --port 5000

# Opt into experimental HYBRID mode
$env:DECISION_MODE = "HYBRID"
.\.venv\Scripts\python.exe -m gatekeeper.decision_api --host 127.0.0.1 --port 5000

# Dashboard (read-only)
.\.venv\Scripts\python.exe -m dashboard.app --host 127.0.0.1 --port 8080 --db gatekeeper/gatekeeper.db --mode LAB
```

## 15. Reproduction Commands

```powershell
.\.venv\Scripts\python.exe -m analysis.baseline_diagnosis --output results/hybrid/baseline.json
.\.venv\Scripts\python.exe -m analysis.evaluate_hybrid --output-dir results/hybrid
$env:NO_PROXY = "127.0.0.1,localhost"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest -q landing
```

## 16. Known Limitations

1. [`models/model_s3.json`](../models/model_s3.json) was trained on whole-session historical counters (`cnt_session_params`, `cnt_client_size`), which showed sensitivity to post-decision leakage in Experiment 0/1 diagnostics ([`POSTHOC_ML_EVAL.md`](../results/exp0/POSTHOC_ML_EVAL.md)).
2. Synthetic operational replay verifies budget allocation, stage deferral, latency, and explainability, **not** real-world detection accuracy.
3. Prospective live Cowrie S3 collection under `DECISION_MODE=HYBRID` was not run against a live SSH deployment in this offline task (`NOT RUN`).
4. `exp-1` V4 candidate requires 25 features absent from this branch and remains shadow-incompatible live.

## 17. Rollback Procedure

1. Unset `DECISION_MODE` (or set `DECISION_MODE=DEFAULT`) and restart Gatekeeper — `DEFAULT` is already the default in code and [`config/hybrid_policy.yaml`](../config/hybrid_policy.yaml).
2. Existing `decision_log` and `session_budget` tables remain backward-compatible; dropping `decision_explanations` is safe and non-destructive if reverting schema additions.
