# Schrödinger's Server — ML Validation & Remediation Roadmap

**Branch**: `exp-1`  
**Companion Audit**: `docs/ML_VALIDATION_AUDIT.md`  
**Status**: Planned (Do **NOT** implement in this audit sprint; requires explicit sprint authorization and, where touching pre-registered protocols, `eval-v2` / `exp0-v2` logging in `DECISIONS.md`).

---

## Guiding Principles

1. **Preserve Research Integrity**: Never overwrite historical `results/exp0/` or `results/exp1/` records; never fabricate lifts; report negative or null ML findings transparently per `EXPERIMENT0.md §13` ("Reframe, do not abandon").
2. **Prefix Causality Before Complexity**: No classifier may ingest whole-session counts (`cnt_session_params`, `cnt_client_size`) at early stages without strict timestamp/sequence cutoff verification.
3. **Mandatory Null Controls as Gatekeeping Criteria**: Every candidate model must pass **both** (a) label-permutation null control within `[budget - 0.02, budget + 0.02]` **and** (b) beating label-free baselines (`activity`, `-activity`, `elapsed`) before promotion.

---

## Ordered Remediation Roadmap

### Step 1 — Stabilize Live `DEFAULT` Gatekeeper Policy & Fix Schema/UI Mismatches (Urgent Engineering Hygiene)
- **Objective**: Prevent `model_s3.json` from blindly escalating all S3 traffic (`0.0451974 >= 0.045197`) while keeping audit traceability intact.
- **Concrete Actions**:
  1. Remove unsafe scale-mismatched aliases (`s1_ver_len`, `s1_kex_count`, `s1_has_hassh`, `s3_term_width`) from `model_s3.json` loading / `decision_api.py` fallback mapping so `cnt_*` fields can never be silently populated with string lengths or terminal widths.
  2. Wire `self.is_exec` properly in `gatekeeper/feature_extractor.py::SessionFeatureExtractor.ingest_event()`.
  3. Correct `dashboard/templates/page_shell.html:1275` (`'ml_model_s3'`) to describe `LogisticRegression(C=0.01)` rather than `"Trained Decision Tree Model (Stage S3)"`, and surface the validation caveat (`NO VALIDATED ML GAIN`) consistently across Model Observatory and Gatekeeper metadata.
  4. Decide explicitly via `DECISIONS.md` whether `DEFAULT` policy should disable S3 `model_s3.json` escalation in favor of simple-rule gating (`R1`/`R6`/PTY + `SessionBudget`) until a validated model replaces it (`EXPERIMENT0.md §13` `FAIL` contingency).
- **Exit Criterion**: Live `bot_like` captures stay in T1 under `DEFAULT` profile without saturating the 10% budget; parity & dashboard correctness tests pass.

### Step 2 — Replace Synthetic Curve Generation in `analysis/exp0_evaluation_metrics.py`
- **Objective**: Ensure every published Precision, Recall, F1, FPR, PR-AUC, and `curves.png` plot is computed directly from model score vectors over held-out test records.
- **Concrete Actions**:
  1. Refactor `analysis/exp0_evaluation_metrics.py` so it evaluates `PurePythonLogisticRegression`, `R7`, `R6`, and `R0` scores directly on `test.parquet` using `metrics_at_budget()` and `pr_auc_score()` (or reads binned empirical score-distribution tables when parquet is unavailable), eliminating hardcoded `ml_recalls` and 10-point synthetic `ml_rec`/`ml_prec` arrays.
  2. Explicitly label any archived vs. newly recomputed artifacts and verify numerical reconciliation against `results/exp0/table.csv` and `results/exp0/POSTHOC_ML_EVAL.md`.
- **Exit Criterion**: `curves.png` and `evaluation_metrics.json` match exact threshold-by-threshold integration (`pr_auc_score`).

### Step 3 — Instrument Exact Prefix Telemetry & Rebuild Clean Event-Level Dataset (`S1`–`S5`)
- **Objective**: Close the `PRECOMMAND_NOT_VERIFIABLE.md` gap (`0` verified S3 boundaries) and replace whole-session aggregate counters with causal prefix features.
- **Concrete Actions**:
  1. For new lab/live Cowrie captures (`sensor/run_sensor.py` / `sensor/prefix_log.py`), record monotonic per-session event sequence numbers (`seq`), microsecond timestamps, and exact stage decision snapshots atomically at `S1`, `S2`, `S3`, `S4`, and `S5`.
  2. For offline D1 (`data_all.zip`), expand `analysis/experiment1_dataset.py` across a larger pre-declared multi-day sample (beyond 3 days) to resolve `S5` statistical power (`>= 500` test positives required; currently `85`).
  3. Exclude `cnt_session_params` and unbounded `cnt_client_size` from S3 training; retain only strictly pre-anchor features (e.g., `has_pty_at_s3`, `kex_algs_count`, normalized SSH banner category, HASSH category, auth counts/timing strictly `ts < anchor`).
  4. Apply `prefix_resolved` exclusion uniformly across **all** stages (`S1`–`S5`) and use strictly future-only targets (`ts > anchor` with distinct command hashes).
- **Exit Criterion**: Unit tests and data assertions verify 0 post-anchor events in any stage feature vector, and `>= 500` positives in held-out test splits for every evaluated stage.

### Step 4 — Execute Full Model-Family Comparison & Convergence-Fixed Controls
- **Objective**: Satisfy `EXPERIMENT0.md §8` and `results/exp0/grid.json` without optimizer or family-omission artifacts.
- **Concrete Actions**:
  1. Provision a reproducible Python environment (or Docker/WSL analysis image) with pinned `scikit-learn` (and optionally `lightgbm`).
  2. Fix `exp0_train.py` so `HistGradientBoostingClassifier` passes `max_leaf_nodes` and `min_samples_leaf` from `grid.json`.
  3. Ensure Logistic Regression uses converged balanced optimization (`lbfgs` or `posthoc_ml_eval.py` tolerance `1e-8` with `class_weight="balanced"`) and expand the lower `C` grid (`[1e-4, 1e-3, 0.01, ...]` with a logged `eval-v2` decision) since `C=0.01` hit the lower boundary.
  4. Calibrate escalation-budget thresholds (`1%`, `5%`, `10%`, `20%`) strictly on **stage-filtered** validation cohorts (`val_reached`), never unfiltered cohorts.
- **Exit Criterion**: Candidate grid completes across both LR and GBDT families with zero ignored grid hyperparameters and non-boundary convergence.

### Step 5 — Stratify by Configuration `group` and Validate Robustness Controls
- **Objective**: Address label dependence on honeypot persona, `direct-tcpip` failure mode, and IP cluster concentration.
- **Concrete Actions**:
  1. Add `group` stratification (`Baseline` vs. `Hardened` vs. `Persistence`) from `data_all.zip` per `EXPERIMENT0.md §3`.
  2. Compute disaggregated metrics across positive outcome subtypes (`commands`-only, `transfer`-only, `direct-tcpip`-only) so file-transfer shortcuts cannot mask `0%` recall on interactive/tunneling attackers.
  3. Run mandatory validation gates before any model promotion:
     - Multi-seed training-label permutation test (`mean ± SD` inside `[0.08, 0.12]` at 10% budget).
     - Label-free activity baseline comparison (`activity`, `-activity`, `elapsed`).
     - Paired source-cluster bootstrap + capped-cluster sensitivity (`exp0_bootstrap_diag.py`).
- **Exit Criterion**: Formal Gate decision (`PASS-ML`, `PASS-LATE-ONLY`, or `FAIL`) issued cleanly. If `FAIL` persists under clean prefix controls, formally pivot deployment & paper framing to **rule-based gating + visitor memory** per `EXPERIMENT0.md §13`.

### Step 6 — Final Promotion Gate to Adaptive Gatekeeper
- **Objective**: Only promote an ML model into `models/model_s3.json` (or `S2`/`S4`/`S5` equivalents) if Step 5 achieves a statistically significant, subtype-balanced, non-leaky gain over `R0–R7` and passes live loopback discrimination tests (`bot_like` vs. `interactive` vs. `transfer_like` score separation across the calibrated budget threshold).
