# Schrödinger's Server — ML Validation Audit & Data Leakage Investigation

**Audit Date**: December 8, 2026  
**Working Branch**: `exp-1`  
**Audit Scope**: Inspection-only scientific and engineering validation of the ML pipeline, feature availability, data leakage controls, Experiment 0/1 reconciliation, and Gatekeeper inference integration.  
**Core Verdict**: **NOT SCIENTIFICALLY VALIDATED FOR ADAPTIVE ESCALATION.** While the exported Stage S3 artifact (`models/model_s3.json`) is technically functional and integrated into `gatekeeper/decision_api.py` with verified offline/live counter parity, **it is NOT free from temporal/volume leakage**, **fails permutation-null and label-free activity controls**, **was not compared against the pre-registered Gradient Boosting family**, and **fails to discriminate bot-like vs. interactive SSH sessions in live `DEFAULT` mode**.

---

## 1. Executive Summary

An exhaustive code-and-evidence audit of the existing ML pipeline establishes six critical conclusions:

1. **Trained Artifact Exists & Runs Cleanly (`VERIFIED`)**: `models/model_s3.json` (SHA-256 `7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd`, identical copy at `results/exp0/model_s3.json`) is an already-trained `PurePythonLogisticRegression(C=0.01)` model over 9 Stage S3 event-counter features. `DecisionEngine` loads it automatically and achieves `< 1e-6` offline/live numerical parity (`gatekeeper/test_model_inference_parity.py`).
2. **Severe Post-Decision Temporal & Volume Leakage at S3 (`FAILED`)**: `model_s3.json` was trained on whole-session aggregate counters from `session_aggregation.jsonl.gz` rather than pre-decision event prefixes. The three-day event-prefix audit (`results/exp0/EVENT_PREFIX_STUDY.md`) proves that `cowrie.session.params` and `cowrie.client.size` frequently occur **after** the attacker's first command (`2025-08-03`: 85,008 `session.params` events after first command vs. 50,690 before; 15,237 of 50,608 complete command sessions contain S3 counters at or after command 1). Ablating `cnt_session_params` collapses S3 test recall from `0.2920` to `0.0996` (below the `0.1000` random baseline and below `R6` `0.1118` / `R7` `0.1128`).
3. **Null Controls & Label-Free Ranking Failures (`FAILED`)**: Under training-label permutation (`results/exp0/PERMUTATION_NULL.md`), 200/200 shuffled fits achieve `0.6490–0.6495` recall vs. `0.2920` for the saved model. Root-cause analysis (`analysis/null_root_cause.py`, `analysis/posthoc_ml_eval.py`) proves this stems from unweighted, unconverged (`max_iter=60`) zero-initialized gradient descent under 2.57% positive prevalence, combined with negative-activity ranking (`-sum(x)` recall `0.6490`, PR-AUC `0.3983` — beating every learned fit). Even with converged class-balanced optimization (`analysis/posthoc_ml_eval.py`), removing volume counters (`cnt_session_params`, `cnt_client_size`, `cnt_client_var`) yields `0.1118` recall, tying the shuffled control (`0.1118`) and trailing `R7` (`0.1128`).
4. **Methodological Gaps in Experiment 0 & Synthetic Curves (`FAILED` / `PARTIALLY VERIFIED`)**:
   - `scikit-learn`, `lightgbm`, `catboost`, and `pandas` are absent from `.venv`; `HistGradientBoostingClassifier` was never run (`results/exp0/family_comparison.json`).
   - `PurePythonLogisticRegression` ignores `class_weight="balanced"`, `solver="lbfgs"`, and `max_iter=1000` from `results/exp0/grid.json`, and `C=0.01` lies on the lower grid boundary with identical validation recall (`0.4480`) across all `C` values (`[0.01, 0.1, 1.0, 10.0]`).
   - `analysis/exp0_evaluation_metrics.py` computes multi-budget metrics and renders `results/exp0/curves.png` from **hardcoded scalar recalls** and **hand-authored 10-point synthetic arrays**, not from evaluating `model_s3.json` over test scores (`pr_auc` hardcoded as `0.258410`, whereas `posthoc_ml_eval.py` reports `0.350910`–`0.357605` for balanced LR and `0.398257` for label-free negative activity).
5. **Post-Hoc Event-Prefix Experiment 1 Confirms No Validated ML Gain (`FAILED` / `INCONCLUSIVE`)**: Re-evaluating on strict timestamp-ordered future-only prefixes across three cached days (`analysis/experiment1_eval.py`, `results/exp1/EXPERIMENT1_RESULT.md`) leaves `S1` and `S3` `NOT IDENTIFIABLE` (missing anchor boundaries), `S2` `INVALID` (shuffle `0.0656`, learned `0.0636` < random `0.1000`), `S4` `INVALID` (learned `0.3563` ties shuffle `0.3563` and label-free `activity_sum` `0.3563`, driven by `elapsed`), and `S5` `INCONCLUSIVE` (`85` test positives < 500 minimum).
6. **Live Gatekeeper Integration Is Mechanically Sound but Semantically Non-Discriminative (`PARTIALLY VERIFIED`)**: Under `DEFAULT` policy, `model_s3.json` assigns `0.045197406` to captured `bot_like` and `transfer_like` sessions and `0.045198730` to `interactive` sessions (`results/exp0/lab_s3_diagnosis.json`), all exceeding `threshold_10pct_budget = 0.045197`. Thus every S3 session is routed to T2 until the 10% `SessionBudget` saturates. Meanwhile, stages `S0`, `S1`, `S2`, `S4`, and `S5` use hardcoded placeholder constants (`gatekeeper/decision_api.py:238-264`), and `--lab-mode` bypasses ML altogether (`lab_pty_mechanism`).

---

## 2. Existing ML Pipeline Architecture

The repository implements two distinct ML workflows: (A) the **Experiment 0 aggregate pipeline** that produced the deployed `model_s3.json`, and (B) the **post-hoc Experiment 1 event-prefix pipeline** used to audit temporal validity.

### A. Experiment 0 Aggregate Pipeline (Deployed Model Source)

```text
data/session_aggregation.jsonl.gz (38,126,048 sessions; absent from git checkout)
   │
   ▼ analysis/exp0_train.py::extract_split_features() [DuckDB + results/exp0/splits.json]
results/exp0/{train,val,test}.parquet  (Disjoint src_ip purging across splits)
   │
   ├──► analysis/export_s3_model.py::export_s3_model()
   │       ├─ Samples 50,000 rows from train.parquet (USING SAMPLE 50000 (reservoir, 42))
   │       ├─ Extracts 9 S3 event counters via gatekeeper/features.py::stage_vector("S3", r)
   │       ├─ Target: v_full = (cnt_command_input >= 5 OR file_transfer > 0 OR direct_tcpip > 0)
   │       ├─ Fits PurePythonLogisticRegression(C=0.01, max_iter=60, lr=0.5) [unweighted]
   │       ├─ Calibrates threshold_10pct_budget on unfiltered val.parquet (0.045197)
   │       └─ Saves models/model_s3.json & results/exp0/model_s3.json
   │
   └──► analysis/exp0_train.py::train_and_evaluate_ml_candidates()
           ├─ Filters val/test by stage reachability & S4/S5 prefix exclusions
           ├─ Checks for sklearn -> ImportError -> PurePythonLogisticRegression fallback
           ├─ Evaluates S1, S2, S3 (S4/S5 marked NOT_EVALUABLE_ON_AGGREGATE)
           └─ Paired cluster bootstrap (10,000 resamples by src_ip) -> table.csv, EXP0_RESULT.md

Live Serving:
Cowrie / LifecycleBridge -> SessionFeatureExtractor -> GatekeeperClient / DecisionEngine
   └─► DecisionEngine.score_features("S3", feats) -> models/model_s3.json -> T1/T2 via Policy + SessionBudget
```

### B. Training-Time vs. Live Inference Preprocessing Comparison

| Dimension | Training-Time (`export_s3_model.py` / `exp0_train.py`) | Live Inference (`SessionFeatureExtractor` -> `DecisionEngine`) | Parity Verdict |
|---|---|---|---|
| **Feature Names** | `STAGE_ALLOWED_FEATURES['S3']` (9 `cnt_*` fields) | `stage_counters('S3', self.counters)` emits identical 9 `cnt_*` keys | **Exact Match** when called via `SessionFeatureExtractor` |
| **Feature Extraction Logic** | Reads pre-aggregated whole-session counts per row | Increments `self.counters[EVENT_COUNTERS[event_id]]` incrementally per event | **Count Parity Only** (live stops at S3; offline sums whole session) |
| **Normalization** | Min-max `(x - min) / max(1e-6, max - min)` fitted on `50,000` train sample | Uses stored `mins` and `ranges` inside `models/model_s3.json` | **Exact Match** (`< 1e-6`, verified in `test_model_inference_parity.py`) |
| **Alias Resolution** | Not used during training | `decision_api.py:198-202` resolves `feature_aliases` if `cnt_*` is missing | **Risky Mismatch** if `cnt_*` absent (see Section 8) |
| **Decision Trigger** | Evaluated once per reached S3 session | `LifecycleBridge` fires `S3` on each `cowrie.session.params` (`run_sensor.py:45-46`) | **Multiple S3 calls possible** if multiple `session.params` arrive |

---

## 3. Model and Artifact Inventory

| Artifact Path | Exists in Checkout? | Type / Role | Details / Integrity Status |
|---|---|---|---|
| `models/model_s3.json` | **Yes** | Deployed S3 model | `PurePythonLogisticRegression`, `C=0.01, max_iter=60, lr=0.5`, 9 weights, `bias=-1.697269`, `threshold_10pct_budget=0.045197`. SHA-256 matches `results/exp0/model_s3.json`. |
| `results/exp0/model_s3.json` | **Yes** | Mirror of S3 model | Identical SHA-256 (`7128b0ab...df0306cd`). Embedded metadata mixes unfiltered `export_s3_model.py` metrics (`val=0.4765`, `test=0.2984`) with hardcoded `best_rule_test_recall=0.1151`, `delta_k=0.1768`. |
| `results/exp0/ml.json` | **No** | Required by `EXPERIMENT0.md §14` | Missing from repository. |
| `results/exp0/splits.json` | **Yes** | Temporal day split config | Seed `20261111`; 5 train days (`2025-07-07..26`), 2 val (`2025-08-03, 08-06`), 2 test (`2025-08-09, 08-15`) from 52 available days (`2025-06-27..2025-08-17`). |
| `results/exp0/grid.json` | **Yes** | Hyperparameter grid | Declares LR (`C=[0.01,0.1,1.0,10.0]`, L2, `lbfgs`, `max_iter=1000`, `class_weight="balanced"`) and HistGB (`max_iter`, `learning_rate`, `max_leaf_nodes`, `min_samples_leaf`, `class_weight="balanced"`). |
| `results/exp0/{train,val,test}.parquet` | **No** | Extracted Exp 0 datasets | Gitignored/absent locally (`data/` also absent locally). Prevents local re-execution of Exp 0 without external download. |
| `data/session_aggregation.jsonl.gz` | **No** | Raw D1 aggregate dataset | Gitignored/absent locally (`38,126,048` rows summarized in `results/base_rates.json`). |
| `results/exp0/rules_summary.json` | **Yes** | Gate 0 official summary | Records `PASS-ML` at S3, `counts`, and rule validation/test recalls across S1–S3 (S4–S5 `NOT_EVALUABLE`). |
| `results/exp0/evaluation_metrics.json` | **Yes** | Multi-budget S3 metrics | Contains 1%/5%/10%/20% metrics generated by `exp0_evaluation_metrics.py` from hardcoded recalls and synthetic curve points. |
| `results/exp0/curves.png` | **Yes** | PR curve plot | Generated by `exp0_evaluation_metrics.py` from 10-point synthetic arrays, **not** empirical test scores. |
| `results/exp0/family_comparison.json` | **Yes** | Model-family audit | Confirms fallback LR only (`C=0.01` boundary tie); `HistGradientBoosting` marked `NOT RUN`. |
| `results/exp0/permutation_null.json` | **Yes** | 200-seed label permutation | Mean null recall `0.649098` (range `0.649042–0.649494`) vs. observed `0.291966` (exceedance `1.0`). |
| `results/exp0/event_prefix_study.json` | **Yes** | 3-day event-order check | Measures `cowrie.client.size`, `var`, `session.params` relative to first command across `12,380,945` events. |
| `results/exp1/metrics.json` & `cohorts.json` | **Yes** | Experiment 1 offline results | Future-only prefix evaluation on S2, S4, S5 (`2025-07-07`, `08-03`, `08-09`); verdict `NO VALIDATED ML GAIN`. |

---

## 4. Feature Availability Matrix for S1–S5

### A. Canonical Features Used by `model_s3.json` & `exp0_train.py` (`gatekeeper/features.py`)

| Feature Name | Calculation (`exp0_train.py` / `feature_extractor.py`) | Real-Time Availability | Trained Weight (`model_s3.json`) | S1 | S2 | S3 | S4 | S5 | Leakage Risk & Recommendation |
|---|---|---|---|---|---|---|---|---|---|
| `cnt_session_connect` | Total `cowrie.session.connect` events in session | At TCP accept / S1 | `0.0` (`min=1, range=1e-6`) | Valid | Valid | Valid | Valid | Valid | Zero variance in complete sessions; no leakage; safe to drop. |
| `cnt_client_version` | Total `cowrie.client.version` events (count, **not** string) | At S1 (SSH banner exchange) | `-1.429471` (`min=0, range=1`) | Valid | Valid | Valid | Valid | Valid | No temporal leakage at S1+, but only measures count (0/1), missing SPEC §7.3 version-string identity. |
| `cnt_client_kex` | Total `cowrie.client.kex` events (count, **not** alg count) | At S1 (`ssh_NEWKEYS`) | `-0.669419` (`min=0, range=2`) | Valid | Valid | Valid | Valid | Valid | No temporal leakage at S1+ (though >1 KEX indicates rekeying later in session). |
| `cnt_client_fingerprint` | Total `cowrie.client.fingerprint` events (count, **not** HASSH) | At S1/S2 (post-KEX) | `-0.003457` (`min=0, range=2`) | N/A in `S1` vector | Valid | Valid | Valid | Valid | Minor proxy mismatch; zero semantic HASSH information. |
| `cnt_login_failed` | Total `cowrie.login.failed` events in session | Cumulative at S2 (auth phase) | `-0.071617` (`min=0, range=21`) | Leakage | Valid* | Valid* | Valid* | Valid* | Valid at S2/S3 assuming single auth phase before channel setup. |
| `cnt_login_success` | Total `cowrie.login.success` events in session | At S2 (auth success) | `+0.410888` (`min=0, range=1`) | Leakage | Valid | Valid | Valid | Valid | Valid from S2+; clean causal prerequisite for interactive sessions. |
| `cnt_client_size` | Total `cowrie.client.size` (PTY/window-change) events | First at S3 PTY; **repeats later during shell** | `+0.000123` (`min=0, range=4`) | Leakage | Leakage | **Partial Leakage (Offline)** | Valid | Valid | **Direct offline temporal leakage**: 5.9%–33.0% of events occur after command 1 (`EVENT_PREFIX_STUDY.md`). Convert to boolean `has_pty_before_cmd1` or cap at S3 anchor. |
| `cnt_client_var` | Total `cowrie.client.var` (forwarded env vars) events | At S3 channel env setup | `0.0` (`min=0, range=1e-6`) | Leakage | Leakage | Valid (aggregate caveat) | Valid | Valid | Zero non-zero samples in 50k training draw (`weight=0.0`). |
| `cnt_session_params` | Total `cowrie.session.params` events in whole session | Fires repeatedly across session | `+0.014059` (`min=0, range=146`) | Leakage | Leakage | **SEVERE LEAKAGE** | Valid | Valid | **Severe post-decision volume leakage**: up to 62.6% of events occur after first command (`2025-08-03`: 85,008 after vs. 50,690 before). Must **not** be used as whole-session counter at S3. |

### B. Unmodeled Live Behavioral Features (`SessionFeatureExtractor` & `SPEC.md §7.3`)

- **S0 (`visitor_memory.py`)**: `n_sessions`, `highest_tier_served`, `last_value_label`, `last_agent_score`. Available at TCP accept; used by `EscalationPolicy` (not by `model_s3.json`).
- **S1–S3 Rich Features (`feature_extractor.py:164-198`)**: `s1_ver_len`, `s1_has_hassh`, `s1_is_openssh`, `s1_is_libssh`, `s1_is_paramiko`, `s1_kex_count`, `s1_cipher_count`, `s1_mac_count`, `s1_comp_count`, `s2_auth_attempts`, `s3_has_pty`, `s3_term_width`, `s3_term_height`, `s3_is_exec` (note: `self.is_exec` is initialized to `False` on line 42 and **never updated** anywhere in `ingest_event()`!). **None of these rich features are used by `model_s3.json`**.
- **S4–S5 Features (`feature_extractor.py:203-222`, `experiment1_dataset.py:14`)**: `s4_cmd1_len`, `s4_cmd1_has_pipe`, `s4_cmd1_has_redirect`, `s4_cmd1_has_chain`, `s5_cmd_count`, `s5_cmd_mean_len`, `s5_unique_ratio` (Exp 1 adds `elapsed`, `activity`, `attempts`, `failures`, `successes`, `usernames`, `commands`, `length`, `tokens`, `bucket`, `gap`). Live `DecisionEngine` evaluates S4/S5 using placeholder heuristics (`0.85` / `0.20`), not ML.

---

## 5. Data Leakage Findings

### Finding 1 — Severe Temporal Look-Ahead in `cnt_session_params` and `cnt_client_size` (Direct Leakage)
- **Mechanism**: `session_aggregation.jsonl.gz` stores whole-session event sums without stage cutoff timestamps. In `exp0_train.py`, `export_s3_model.py`, and `exp0_robustness.py`, the S3 classifier receives final whole-session counts (`cnt_session_params` up to 146, `cnt_client_size` up to 4) while claiming to predict **pre-command** Stage S3 decisions.
- **Empirical Proof (`analysis/event_prefix_study.py`, `results/exp0/EVENT_PREFIX_STUDY.md`)**: Across 3 audited daily files (`12,380,945` events):
  - `2025-07-07`: `16,172` `cowrie.session.params` and `18` `cowrie.client.size` events occurred **after** `cowrie.command.input`; `2,196 / 48,645` (`4.5%`) complete command sessions had late S3 counters.
  - `2025-08-03`: `85,008` `cowrie.session.params` (62.6%) and `21` `cowrie.client.size` events occurred **after** first command; `15,237 / 50,608` (`30.1%`) complete command sessions had late S3 counters.
  - `2025-08-09`: `68,214` `cowrie.session.params` (44.5%) and `33` `cowrie.client.size` events occurred **after** first command; `13,063 / 85,130` (`15.3%`) complete command sessions had late S3 counters.
- **Impact (`results/exp0/ROBUSTNESS.md`, `analysis/exp0_artifact_checks.py`)**: Ablating `cnt_session_params` drops `model_s3.json`'s S3 test recall from `0.2920` to `0.0996` (worse than uniform random `0.1000`). Ablating all three channel features (`cnt_client_size`, `cnt_client_var`, `cnt_session_params`) drops recall to `0.0987`.

### Finding 2 — Prefix-Determined Exclusions Missing at S3 (`exp0_train.py:311`)
- **Mechanism**: `EXPERIMENT0.md §5` and `EVAL.md §2.1` require dropping sessions at stage $k$ whose events up to stage $k$ already satisfy $V_{\text{full}} = 1$. `filter_prefix_determined_exclusions()` only applies this check at `S4` and `S5`, setting `dropped_prefix = 0` at `S3`.
- **Evidence**: `EVENT_PREFIX_STUDY.md` shows `102` (2025-07-07), `97` (2025-08-03), and `93` (2025-08-09) sessions were already prefix-positive before S3 (`session.params`) and should have been excluded.

### Finding 3 — Whole-Session Label Approximation vs. Future-Only Label
- **Mechanism**: Experiment 0 defines `v_full` using `cnt_command_input >= 5` (total input events, including duplicates/empty lines, not distinct commands) across the **entire session**, rather than `>= 5` distinct commands strictly **after** the decision anchor (`ts > anchor` in `experiment1_dataset.py:26`).

### Finding 4 — Target-Independent Sparsity / Negative-Activity Shortcut & Optimizer Defect
- **Mechanism (`analysis/null_root_cause.py`, `results/exp0/NULL_ROOT_CAUSE.md`)**:
  - `PurePythonLogisticRegression.fit()` initializes `weights = 0, bias = 0` ($P = 0.50$), uses unweighted log-loss despite extreme positive scarcity ($q = 0.0257$ in 50k train sample), and halts after 60 full-batch steps without convergence.
  - Because $0.50 - q > 0$, step 1 moves all weights negatively proportional to mean scaled feature values (`-0.5 * (0.5 - 0.0257) * mean(x_norm)`). Even with constant targets (`y = q`) or randomly permuted labels (`200/200` seeds), common pre-command counters get strong negative weights (`cnt_client_version=-1.418`, `cnt_client_kex=-0.675`, `cnt_session_params=-0.0017`), pushing sessions with `cnt_session_params=0` (where `5,797 / 10,466` reached test rows are positive!) into the top 10% budget and producing **`0.6490` recall without any real training labels**.
  - Notice `model_s3.json` inherits this exact negative baseline (`cnt_client_version=-1.4295`, `cnt_client_kex=-0.6694`, `bias=-1.6973`), explaining why an **empty** feature vector `{}` scores **`0.1548`** (`> 0.045197` T2 threshold!).

### Finding 5 — Target Subtype Confounding (`direct-tcpip` Blindness)
- **Evidence (`results/exp0/ROBUSTNESS.md`)**: In the S3 test cohort (`8,619` positives), `5,759` (`66.8%`) are `direct-tcpip` only, `1,745` (`20.2%`) are `transfer` only, `1,027` (`11.9%`) are `commands+transfer`, and `88` (`1.0%`) are `commands` only. `model_s3.json` achieves **`0.0%` recall (`0 / 5,759`)** on `direct-tcpip` and **`5.7%` recall (`5 / 88`)** on `commands`-only (worse than `R6`'s `94.9%`), capturing positives solely on `transfer` (`87.1%`) and `commands+transfer` (`96.5%`).

### Finding 6 — Survivorship / Cross-Split IP Purging Bias & Extreme Cluster Concentration
- **Mechanism**: Purging returning `src_ip`s from validation (`879,561` purged out of `1,705,382`, i.e., `51.6%` removed) and test (`1,022,940` purged out of `1,621,587`, i.e., `63.1%` removed) creates an artificial distribution of transient/single-period IPs. Meanwhile, `results/exp0/ROBUSTNESS.md` shows the largest **13 IP clusters (1% of 1,213 S3 clusters)** account for **83.99% of test sessions (`84,654 / 100,793`)** and **53.05% of positives (`4,572 / 8,619`)**, inflating the cluster bootstrap CI to `[0.0052, 0.6125]`.
- **Clean Controls Confirmed**: No feature-scaler leakage (`mins`/`ranges` fitted on `X_tr` only in `exp0_rules.py:198-199`); zero `src_ip` overlap across train/val/test splits (`exp0_train.py:175,192-193`); zero `session_id` overlap confirmed.

---

## 6. Dataset Splitting and Evaluation Audit

Checking the evaluation methodology against `EXPERIMENT0.md` and `EVAL.md`:

| Criterion | Code Reality | Audit Status |
|---|---|---|
| **Temporal & Disjoint IP Splits** | `exp0_splits.py` (seed `20261111`, 5 train / 2 val / 2 test days) + DuckDB `src_ip NOT IN` purging enforces disjoint source IPs across splits. | **VERIFIED** (with extreme survivorship purging caveat) |
| **Configuration Stratification (`group` field)** | `EXPERIMENT0.md §3` requires primary analysis on Enhanced+persistence vs. Baseline. `session_aggregation.jsonl.gz` lacks `group`, so `exp0_train.py` pools all 4 configs unstratified. | **FAILED** (Missing requirement) |
| **Identical Session Population (ML vs. Rules)** | `exp0_train.py` evaluates ML and `R0..R7` on identical `test_reached` per stage. However, `export_s3_model.py` calibrates `threshold_10pct_budget` on **unfiltered** `val.parquet` (`825,821` rows) rather than S3-reached `val_reached`. | **PARTIALLY VERIFIED** |
| **Stage-Appropriate Prefix Reconstruction** | S1/S2/S3 in Exp 0 use whole-session counters (leaking post-S3 `session.params` & `client.size`). S4/S5 cannot be reconstructed from aggregates (`NOT_EVALUABLE`). Exp 1 reconstructs strict `ts < anchor` prefixes for S2/S4/S5, leaving S1/S3 `NOT IDENTIFIABLE`. | **FAILED** |
| **Train/Val/Test Separation in Hyperparameter Tuning** | `export_s3_model.py` only fits 50k of 3.87M train rows (`1.29%`) and hardcodes test summary metrics into `model_s3.json` metadata. `exp0_train.py` tunes `C` on `val_reached` (though `PurePythonLogisticRegression` produces identical `val_recall=0.4480` across all `C`). | **PARTIALLY VERIFIED** |
| **Multi-Budget & Full-Curve PR-AUC Computation** | `analysis/exp0_evaluation_metrics.py` does **not** run `model_s3.json` or call `metrics_at_budget`/`pr_auc_score` on test sessions; it uses hardcoded discrete recalls and synthetic 10-point curves (`curves.png`, `evaluation_metrics.json`). Only `posthoc_ml_eval.py` and `experiment1_eval.py` compute exact full-curve metrics (`pr_auc_score`). | **FAILED** (`exp0_evaluation_metrics.py` is non-empirical) |
| **Model Family Completeness (`grid.json`)** | `HistGradientBoostingClassifier` never executed (`scikit-learn` missing); `max_leaf_nodes` and `min_samples_leaf` in `grid.json` are ignored even in the `sklearn` branch (`exp0_train.py:841-846`). | **FAILED** |
| **Bootstrap Reproducibility** | Initial cluster iteration order bug fixed by sorting `unique_clusters` (`exp0_train.py:577`); `test_bootstrap_determinism.py` verifies determinism. | **VERIFIED** |

---

## 7. Previous Experiment Reconciliation

Because the repository contains multiple overlapping runs, the table below reconciles every experiment cleanly:

| Experiment / Script | Model / Optimizer | Dataset & Scope | Headline Result | Scientific Status |
|---|---|---|---|---|
| **Official Exp 0 (`analysis/exp0_train.py`)** | `PurePythonLogisticRegression(C=0.01)` (unweighted, 60 steps; `sklearn` skipped) | 9 days of `session_aggregation.jsonl.gz` (aggregate counters; S3 `N=100,793, P=8,619`) | S1: `0.0596` (`Δ=-0.0374`); S2: `0.5477` (`Δ=-0.0132`); **S3: `0.2920` vs `R6` `0.1118` (`Δ=0.1802`, CI `[0.0052, 0.6125]`)**; S4/S5: `NOT_EVALUABLE` | **COMPLETED MECHANICALLY / INVALID SCIENTIFICALLY** (fails shuffle, relies on post-command `cnt_session_params`, no HistGB) |
| **Deployed Artifact (`analysis/export_s3_model.py` -> `models/model_s3.json`)** | Same `PurePythonLogisticRegression(C=0.01, max_iter=60, lr=0.5)` on 50k train sample | Calibrated on unfiltered `val.parquet` (`0.4765` @ 10%, `th=0.045197`); metadata records unfiltered `test=0.2984` & hardcoded `R6=0.1151` | When evaluated on S3-filtered test (`exp0_robustness.py`), reproduces `0.291966` (within `3.4e-5` of `exp0_train.py`) | **COMPLETED TRAINING / SAME LEAKY FEATURE SET** (calibrated on wrong unfiltered S3 denominator) |
| **Multi-Budget & PR Curves (`analysis/exp0_evaluation_metrics.py`)** | Claims S3 `LogisticRegression(C=0.01)` vs `R7`, `R6`, `R0` | Hardcoded constants for `N=100,793, P=8,619` (`results/exp0/evaluation_metrics.json`, `curves.png`) | Reports 1%/5%/10%/20% metrics & `PR-AUC=0.2584` from synthetic curve points | **INVALID ARTIFACT** (hardcoded recalls & synthetic curves; ignores actual score bins) |
| **Permutation Null & Root Cause (`exp0_permutation_null.py`, `null_diagnosis.py`, `null_root_cause.py`)** | Same 60-step unweighted LR + constant-target control | Frozen S3 splits (`test N=100,793`) | Shuffled labels: mean `0.649098` (200/200 >= observed `0.2920`); constant target `y=q`: `0.649042`; `-sum(x)`: `0.648992` | **COMPLETED DIAGNOSTIC** (proves optimizer + sparsity artifact invalidates Exp 0 null test) |
| **Post-Hoc Balanced Converged Evaluation (`analysis/posthoc_ml_eval.py`, `POSTHOC_ML_EVAL.md`)** | Balanced log-loss LR converged to `tol=1e-8` (up to 5,532 steps) | Frozen Exp 0 S3 splits (`All` vs `Volume removed`) | **All cols**: Real `0.3067` (PR-AUC `0.3528`), Shuffle `0.3056` (**INVALID**), Neg-Activity **`0.6490`** (PR-AUC `0.3983`). **Volume removed**: Real `0.1118` ties Shuffle `0.1118` (< `R7` `0.1128`) -> **REJECTED** | **COMPLETED DIAGNOSTIC** (confirms zero genuine signal once leakage/volume & optimizer artifacts are controlled) |
| **Experiment 1 Event-Prefix Study (`analysis/experiment1_dataset.py`, `experiment1_eval.py`)** | Converged balanced `PurePythonLogisticRegression(C=0.01)` on strict `ts < anchor` prefixes & future-only labels (`ts > anchor`) | 3 cached `data_all.zip` days (`2025-07-07` train, `08-03` val, `08-09` test); S2, S4, S5 | **S2**: `INVALID` (learned `0.0636` < random `0.1000`, shuffle `0.0656`). **S4**: `INVALID` (learned `0.3563` ties shuffle `0.3563` & `activity_sum` `0.3563`). **S5**: `INCONCLUSIVE` (`85` positives < 500). S1/S3 `NOT IDENTIFIABLE`. Verdict: **`NO VALIDATED ML GAIN`** | **COMPLETED EXPLORATORY** (cleanest temporal test to date; confirms no validated ML gain) |
| **Synthetic Harness S3 Prefix Check (`analysis/prefix_s3_eval.py`, `results/study/PREFIX_S3_EVAL.md`)** | Balanced LR (`lr` capped at `C*n/2`) | 12 train / 12 test synthetic harness sessions | Real `0.2222`, Shuffle `0.1111`, Random `0.1667` -> `INVALID` | **COMPLETED MECHANISM CHECK** (tiny synthetic N only) |

---

## 8. Gatekeeper Integration Assessment

Auditing `gatekeeper/decision_api.py`, `gatekeeper/feature_extractor.py`, `gatekeeper/policy.py`, `sensor/run_sensor.py`, `sensor/adaptive_server.py`, and `dashboard/templates/page_shell.html`:

1. **Model Loading & Threshold Calibration (`gatekeeper/decision_api.py:75-116`) — `VERIFIED` (Technical), `FAILED` (Operational Discrimination)**:
   - Loads `models/model_s3.json` automatically; sets `policy.thresholds_v2["S3"] = 0.045197` in `DEFAULT` mode.
   - Because `threshold_10pct_budget` was calibrated on unfiltered `val.parquet` (`825,821` rows, most of which never reached S3 and had near-zero `cnt_login_success`) rather than `val_reached`, the cutoff `0.045197` sits **below** the `model_s3.json` score of **every** normal authenticated S3 session!
   - Verified empirically in `results/exp0/lab_s3_diagnosis.json`:
     - `bot_like` (`[1,1,1,0,0,1,0,1,1]`): score = `0.045197406 >= 0.045197` (**Escalated!**)
     - `transfer_like` (`[1,1,1,0,0,1,0,1,1]`): score = `0.045197406 >= 0.045197` (**Escalated!**)
     - `interactive` (`[1,1,1,0,0,1,1,1,1]`): score = `0.045198730 >= 0.045197` (**Escalated!**)
     - Empty vector `{}` (`[0,0,0,0,0,0,0,0,0]`): score = `0.154822284 >= 0.045197` (**Escalated!**)
   - Consequently, in `DEFAULT` mode, the Gatekeeper indiscriminately escalates bots and empty S3 probes to T2 until the 10% `SessionBudget` fills.

2. **Non-S3 Stages & `LAB_DEMO` Bypass (`gatekeeper/decision_api.py:172-177, 232-264`) — `VERIFIED`**:
   - Stages `S0`, `S1`, `S2`, `S4`, `S5` execute hardcoded constant heuristics (`0.05` at S0/S1, `0.70`/`0.40`/`0.10` at S2, `0.85`/`0.20` at S4/S5), NOT trained ML or fitted rule probabilities.
   - `lab_mode=True` (`--lab-mode`) completely ignores `model_s3.json` and uses `lab_pty_mechanism` (`has_pty > 0` at S3 -> `1.0`).

3. **Feature Alias Scaling Hazard (`models/model_s3.json:54-100`, `gatekeeper/decision_api.py:194-207`) — `PARTIALLY VERIFIED` (Latent Defect)**:
   - `model_s3.json` defines `feature_aliases` mapping event **counts** to semantic metrics (`cnt_client_version -> s1_ver_len`, `cnt_client_kex -> s1_kex_count`, `cnt_client_size -> s3_term_width`). If a caller passes semantic features *without* `cnt_*` keys (for example, `AdaptiveSessionAdapter.on_kex_completed()` or direct HTTP tests passing `{"kex_algs_count": 12}`), `score_features()` divides `12` by `range=2.0`, corrupting the logit. `SessionFeatureExtractor` avoids this only because it emits both `s1_*` and `cnt_*` keys.

4. **Missing `is_exec` Extraction (`gatekeeper/feature_extractor.py:42`) — `FAILED` (Unwired Field)**:
   - `self.is_exec` is initialized to `False` and emitted as `s3_is_exec`, but no event handler in `ingest_event()` (e.g., `cowrie.session.params` or `cowrie.command.input` channel type) ever sets it.

5. **Dashboard Description Mismatch (`dashboard/templates/page_shell.html:1275`) — `FAILED` (Documentation Bug in UI)**:
   - Maps `score_source == 'ml_model_s3'` to `"Trained Decision Tree Model (Stage S3)"`, whereas the actual deployed model is `LogisticRegression(C=0.01)`.

---

## 9. Validation Readiness Assessment

| Requirement | Status | Supporting Evidence |
|---|---|---|
| **1. Technically functional** | **VERIFIED** | `models/model_s3.json` loads in `DecisionEngine`, executes `< 0.05 ms` pure inference, handles missing/NaN inputs safely, and passes `test_model_inference_parity.py`. |
| **2. Correctly integrated into Gatekeeper** | **PARTIALLY VERIFIED** | End-to-end `SessionFeatureExtractor` -> `DecisionEngine` -> `SessionBudget` wiring works with exact parity (`test_real_row_parity.py`), **but** S3 threshold calibration (`0.045197`) fails to separate bots from interactive traffic (`lab_s3_diagnosis.json`), `feature_aliases` carry scale-mismatch risk, and `page_shell.html` mislabels it as a Decision Tree. |
| **3. Free from identified leakage** | **FAILED** | Whole-session `cnt_session_params` (up to 62.6% post-command) and `cnt_client_size` (up to 33.0% post-command) create severe temporal look-ahead leakage at Stage S3 (`EVENT_PREFIX_STUDY.md`), and ablating them eliminates all ML lift (`0.0987` recall). |
| **4. Properly evaluated on held-out data** | **FAILED** | `exp0_evaluation_metrics.py` uses hardcoded metrics and synthetic curves (`curves.png`); `HistGradientBoosting` in `grid.json` was never evaluated (`family_comparison.json`); `group` configuration stratification was omitted; `val` threshold calibration used unfiltered data; Exp 0 fails permutation null (`0.649` vs `0.292`). |
| **5. Better than rule-based baselines** | **FAILED** | Once post-decision volume columns are removed (`POSTHOC_ML_EVAL.md`), converged balanced LR (`0.1118`) matches shuffled control (`0.1118`) and underperforms `R7` (`0.1128`). On strict event prefixes (`EXPERIMENT1_RESULT.md`), verdict is `NO VALIDATED ML GAIN`. Even on unfiltered S3, `model_s3.json` scores `0.0%` on `direct-tcpip` (`66.8%` of positives) and `5.7%` on `commands`-only. |
| **6. Suitable for adaptive escalation decisions** | **FAILED** | Unsuitable for production `DEFAULT` escalation: cannot separate `bot_like` (`0.0451974`) from `interactive` (`0.0451987`) at runtime, escalating bots until budget exhaustion, and offers no verified causal gain over simple rules (`R6`/`R7`/PTY). |

---

## 10. Prioritized List of Remaining Work

1. **P0 — Fix Live Default Policy Safety (Rule-Based Gating Fallback)**: Because `model_s3.json` does not discriminate in `DEFAULT` mode and lacks scientific validity, `DEFAULT` policy should not rely on `model_s3.json` (`0.045197`) for live S3 triage until a clean prefix-validated model passes Gate 0/Experiment 1 controls.
2. **P1 — Generate Real Empirical Multi-Budget Metrics & PR Curves**: Replace hardcoded recalls and synthetic arrays in `analysis/exp0_evaluation_metrics.py` with direct scoring over `test.parquet` using `pr_auc_score()` and `metrics_at_budget()`.
3. **P2 — Strict Timestamp-Bounded Prefix Dataset for S1 & S3**: Instrument live/lab captures (and any future dataset ingestion) with monotonic per-session event sequence numbers and explicit S1/S3 decision-boundary snapshots (`PRECOMMAND_NOT_VERIFIABLE.md`), eliminating `cnt_session_params` and `cnt_client_size` post-command look-ahead.
4. **P3 — Complete Pre-Registered Candidate Family & Convergence Fixes**: Run `HistGradientBoostingClassifier` (plus `max_leaf_nodes` and `min_samples_leaf` grid dimensions) and converged balanced `LogisticRegression` (`tol=1e-8`) in a pinned environment containing `scikit-learn`.
5. **P4 — Stratify by Configuration `group` and Fix Cluster/Returning-Visitor Splits**: Evaluate per-configuration (`group` field in `data_all.zip`) and analyze returning vs. new visitor performance without extreme survivorship distortion.
6. **P5 — Harden Inference Schema & UI Provenance**: Remove scale-incompatible aliases (`s1_ver_len`, `s1_kex_count`, `s3_term_width`) from `model_s3.json`/`decision_api.py`, wire `is_exec`, and fix the `"Trained Decision Tree Model"` text in `dashboard/templates/page_shell.html:1275`.

---

## 11. Exact File Paths & Code References

- **Model & Schemas**: `models/model_s3.json`, `results/exp0/model_s3.json`, `gatekeeper/features.py` (`STAGE_ALLOWED_FEATURES`, `EVENT_COUNTERS`, `stage_vector`), `config/stages.yaml`, `config/policy.yaml`, `config/policy_lab.yaml`.
- **Feature Extraction & Gatekeeper**: `gatekeeper/feature_extractor.py` (`SessionFeatureExtractor.ingest_event`, `extract_stage_features`), `gatekeeper/decision_api.py` (`DecisionEngine._load_model`, `score_features`, `decide`), `gatekeeper/policy.py` (`SessionBudget`, `EscalationPolicy`), `gatekeeper/diagnose_lab_s3.py`, `gatekeeper/test_model_inference_parity.py`, `gatekeeper/test_real_row_parity.py`.
- **Sensor Integration**: `sensor/run_sensor.py` (`LifecycleBridge.event`), `sensor/adaptive_server.py` (`AdaptiveSessionAdapter`, `CowrieSSHSessionAdapter`).
- **Training & Experiment 0 Pipeline**: `analysis/exp0_train.py`, `analysis/export_s3_model.py`, `analysis/exp0_rules.py` (`PurePythonLogisticRegression`, `metrics_at_budget`, `pr_auc_score`), `analysis/exp0_splits.py`, `analysis/exp0_evaluation_metrics.py`, `analysis/exp0_family_comparison.py`.
- **Leakage & Null Diagnostics**: `analysis/exp0_permutation_null.py`, `analysis/null_diagnosis.py`, `analysis/null_root_cause.py`, `analysis/posthoc_ml_eval.py`, `analysis/event_prefix_study.py`, `analysis/exp0_artifact_checks.py`, `analysis/exp0_robustness.py`, `analysis/exp0_bootstrap_diag.py`.
- **Experiment 1 Event-Prefix Pipeline**: `analysis/experiment1_feasibility.py`, `analysis/experiment1_dataset.py`, `analysis/experiment1_eval.py`, `analysis/experiment1_root_cause.py`.
- **Saved Results & Docs Audited**: `DATA.md`, `SPEC.md`, `EXPERIMENT0.md`, `EVAL.md`, `EXP0_RESULT.md`, `CLAIMS.md`, `results/base_rates.json`, `results/s3_event_schema.json`, `results/exp0/splits.json`, `results/exp0/grid.json`, `results/exp0/rules_summary.json`, `results/exp0/evaluation_metrics.json`, `results/exp0/ROBUSTNESS.md`, `results/exp0/NULL_DIAGNOSIS.md`, `results/exp0/NULL_ROOT_CAUSE.md`, `results/exp0/POSTHOC_ML_EVAL.md`, `results/exp0/POSTHOC_CORRECTED.md`, `results/exp0/PERMUTATION_NULL.md`, `results/exp0/EVENT_PREFIX_STUDY.md`, `results/exp0/PRECOMMAND_NOT_VERIFIABLE.md`, `results/exp0/lab_s3_diagnosis.json`, `results/exp1/EXPERIMENT1_RESULT.md`, `results/exp1/ROOT_CAUSE.md`, `results/exp1/cohorts.json`, `results/exp1/metrics.json`, `results/study/PREFIX_S3_EVAL.md`, `dashboard/templates/page_shell.html`.
