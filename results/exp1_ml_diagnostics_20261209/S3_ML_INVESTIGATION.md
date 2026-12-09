# Sprint 11: Stage S3 ML Performance Investigation Report

**Date:** 2026-12-09  
**Branch:** `exp-1`  
**Saved Model Inspected:** `models/model_s3.json` (SHA-256: `7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd`, unchanged)  
**Reproducible Diagnostic Artifact:** `results/exp1_ml_diagnostics_20261209/s3_diagnostics.json` (generated via `python -m analysis.exp0_evaluation_metrics --diagnose --output-dir results/exp1_ml_diagnostics_20261209`)

---

## 1. Baseline Reproduction (Held-Out `test.parquet` S3-Reached, N = 100,793)

Evaluated using the empirical pipeline (`analysis/exp0_evaluation_metrics.py`) on identical held-out S3-reached test sessions (`N = 100,793`, positives `= 8,619`, negatives `= 92,174`, base rate `= 0.085512`):

| Scorer | PR-AUC | Recall @ 10% | Precision @ 10% | F1 @ 10% |
|---|---:|---:|---:|---:|
| `LogisticRegression(C=0.01)` (`models/model_s3.json`) | `0.348318` | `0.291966` | `0.249648` | `0.269154` |
| `NegativeActivity_label_free` | `0.398257` | `0.648992` | `0.554927` | `0.598285` |
| `TrainShuffleControl_LR` (from Sprint 5 artifact) | `0.398340` | `0.649042` | `0.554970` | `0.598331` |
| `LogisticRegression_ablate_session_params` | `0.085453` | `0.099643` | `0.085201` | — |
| `LogisticRegression_ablate_volume_counters` | `0.084401` | `0.098696` | — | — |
| `R7_decision_tree` | `0.095807` | `0.111845` | `0.095634` | `0.103106` |
| `R6_failed_logins` | `0.093652` | `0.111804` | `0.095599` | `0.103069` |
| `R2_pty_requested` | `0.086305` | `0.100935` | `0.086306` | `0.093049` |
| `R1_login_success` / `R5_rarity` | `0.085512` | `0.100007` | `0.085512` | `0.092193` |
| `R0_random` | `0.085280` | `0.096763` | `0.082738` | `0.089203` |

Calibration metrics of `models/model_s3.json` on `test_s3`:
- **Brier score:** `0.079825`
- **ECE (10 bins):** `0.040315` (all `100,793` scores fall inside `[0.0, 0.1)`)
- **Mean predicted probability:** `0.045197` vs **empirical base rate:** `0.085512` (calibration bias `-0.040315`)
- **Score concentration:** `min=0.042478`, `p10=0.045193`, `p50=p75=p90=0.045197`, `p99=0.045202`, `max=0.045268` (`p99 - p10 = 8e-6`; only `46` unique rounded scores; `87,679` sessions tie in the 10% cutoff bin at `0.04519741`).

---

## 2. Root Causes Diagnosed

### A. Training-Population Mismatch & Feature Sign Reversal
`models/model_s3.json` was trained by `exp0_train.py` on a `50,000`-row unfiltered sample of `train.parquet` (`2.73%` positive rate, dominated by `85.75%` pre-auth scanners) instead of S3-reached sessions (`18.48%` positive rate across `554,196` S3 train rows):
- In S3-reached sessions across **all** splits (`train_s3`, `val_s3`, `test_s3`), **4 of the 9** `STAGE_ALLOWED_FEATURES["S3"]` features have **exact zero variance (`std = 0.0`, always `1.0`)**: `cnt_session_connect`, `cnt_client_version`, `cnt_client_kex`, `cnt_login_success`.
- Yet `model_s3.json` carries large non-zero weights on them (`cnt_client_version=-1.429471`, `cnt_client_kex=-0.669419`, `cnt_login_success=+0.410888`), shifting all S3 probabilities down near `0.0452`.
- Conditional on reaching S3, `cnt_login_failed > 0` is **positively** associated with valuable sessions (`pos_rate = 0.7191` on `test_s3`, `0.9642` on `val_s3`, `0.9589` on `train_s3`; Pearson `r = +0.0450` on `test_s3`, `+0.4807` on `val_s3`). Because pre-auth brute-forcers dominate the unfiltered sample (`r = -0.0698`), `model_s3.json` learned the **wrong sign** (`w = -0.071617`).

### B. Optimization Underfitting & Outlier Min-Max Scaling Compression
`PurePythonLogisticRegression` used `max_iter=60` gradient descent steps from zero (`lr=0.5`, `C=0.01`, unweighted) and Min-Max normalization where `cnt_session_params` was scaled by `range=146.0` (single max outlier in S3 train vs mean `1.08`). Together with `w_params = +0.014059`, each additional `session.params` count moves the logit by only `+0.000096` (`model_std_logit_impact = 0.000165`).

### C. Why `NegativeActivity_label_free` Beats `model_s3.json` (U-Shaped Post-Command Leakage)
On whole-session `test_s3`, `cnt_session_params` has a strongly non-monotonic **U-shaped** positive rate:
- `cnt_session_params == 0`: `10,466` sessions (`10.38%`), **`5,797` positives (`55.39%`)** — dominated by `direct-tcpip` port-forwarding tunnels (`any_tcpip = 0.5503`, `mean_cmds = 0.00`).
- `cnt_session_params == 1`: `87,753` sessions (`87.06%`), **`252` positives (`0.29%`)** — predominantly single-command scanners.
- `cnt_session_params >= 2`: `2,574` sessions (`2.55%`), **`2,570` positives (`99.84%`)** — multi-channel/exec & file-transfer sessions (`any_transfer = 0.9689`).

Because ANY linear model is monotonic in `cnt_session_params`:
- `model_s3.json` (`+0.014059`) captures the `2.55%` `params >= 2` tail (`~2,570` TP) and then fills the remaining ~7,500 slots of the 10% budget from the `0.29%`-positive `params == 1` tie bin (`R@10% = 0.2920`).
- `NegativeActivity_label_free` and `TrainShuffleControl_LR` accidentally assign a negative coefficient to `cnt_session_params` (from `(0.5 - y_mean) * x` GD updates starting at `0`), ranking `params == 0` (`55.39%` precision!) first and achieving `R@10% = 0.6490`.
- Removing `cnt_session_params` collapses `model_s3.json` from `PR-AUC = 0.348318` to `0.085453` (`R@10% = 0.099643`, indistinguishable from random).

---

## 3. Diagnostic Experiments (Parquet Splits & 3-Day Raw Event Archives)

### A. Held-Out `test_s3` (N = 100,793) In-Memory Diagnostic Models (Fit on S3-Reached `train.parquet` Only)

| Diagnostic Model / Control | Feature Set | PR-AUC | Recall @ 10% | Precision @ 10% | Brier Score |
|---|---|---:|---:|---:|---:|
| `conv_lr_train_s3` (`C=0.01`, unbal, std) | All 9 S3 aggregate | `0.353932` | `0.306653` | `0.262207` | `0.075239` |
| `conv_lr_train_s3` (`C=1.0`, unbal, std) | All 9 S3 aggregate | `0.353932` | `0.306653` | `0.262207` | `0.075239` |
| `conv_lr_train_s3` (`C=1.0` / `10.0`, balanced, std) | All 9 S3 aggregate | `0.352613` | `0.306653` | `0.262207` | `0.183091` |
| `depth3_tree_train_s3_all9_leaky` | All 9 S3 aggregate (leaky) | `0.731288` | `0.779770` | `0.666750` | — |
| `conv_lr_train_s3` (`C=1.0`, balanced, std) | Safe 6 (no size/var/params) | `0.093685` | `0.111804` | `0.095599` | `0.214418` |
| `depth3_tree_train_s3_safe6` | Safe 6 (no size/var/params) | `0.095281` | `0.111845` | `0.095634` | — |

**Conclusion:** Hyperparameter tuning (`C`), convergence (`Newton-IRLS`), `StandardScaler`, `class_weight="balanced"`, and training-set S3 filtering only add `+0.0056` PR-AUC (`0.3539` vs `0.3483`). Once leaky whole-session channel/volume counters (`cnt_session_params`, `cnt_client_size`, `cnt_client_var`) are excluded, **both LR and non-linear Depth-3 trees collapse to `~0.094–0.095` PR-AUC (`R@10% = 0.1118`)** because `STAGE_ALLOWED_FEATURES["S3"]` collapsed rich pre-auth SSH handshake attributes into `1.0`-constant event-presence counts (`cnt_client_version`, `cnt_client_kex`).

### B. Full 3-Day Strict Pre-Command Event-Prefix Experiment (`2025-07-07` Train → `2025-08-09` IP-Disjoint Test)

Using all complete S3 sessions from the restored daily Cowrie logs with strict temporal truncation before the first command/transfer/`direct-tcpip` event (`train = 55,041` sessions / `18,671` pos; `val = 54,497` / `15,860` pos; `IP-disjoint test = 65,843` / `2,609` pos, test base rate `= 0.0396`):

| Strict Pre-Command Model / Signal (`2025-08-09` Test) | PR-AUC | Recall @ 10% | Precision @ 10% |
|---|---:|---:|---:|
| Collapsed pre-cmd counters (`R6_failed_logins` alone) | `0.06887` | `0.1346` | `0.0533` |
| Strict pre-command `pre_params` (`+` / `-`) | `0.03622` / `0.05578` | `0.0898` / `0.1885` | `0.0356` / `0.0747` |
| Single S1 feature: `kex_len` (`s1_kex_count`) | `0.60939` | `0.9364` | `0.3710` |
| Converged LR on `SessionFeatureExtractor` S1/S2+PTY | `0.42705` | `0.9295` | `0.3683` |
| Balanced LR on `SessionFeatureExtractor` S1/S2+PTY | `0.42813` | `0.9314` | `0.3690` |
| Depth-3 Tree on `SessionFeatureExtractor` S1/S2+PTY | `0.38188` | `0.8951` | `0.3546` |
| **Bagged Ensemble (15× depth-4 trees) on S1/S2+PTY** | **`0.58715`** | **`0.9889`** | **`0.3918`** |

**Conclusion:** Truncating `cowrie.session.params` strictly before the first post-auth command eliminates its predictive value (`PR-AUC = 0.036–0.056`), confirming that the aggregate U-shape was post-decision leakage. Conversely, rich pre-command S1/S2 handshake features *already implemented in live* `gatekeeper/feature_extractor.py` (`s1_kex_count`, `s1_cipher_count`, `s1_mac_count`, `s1_comp_count`, `s1_ver_len`, `s1_has_hassh`, `s1_is_openssh`/`libssh`/`paramiko`, plus `s2_failed_logins` and pre-command `pre_pty`) provide genuine pre-command separation (`PR-AUC = 0.428–0.587`, `Recall@10% = 0.93–0.99`, `Brier = 0.0342` for the ensemble vs `0.0831` balanced LR).

---

## 4. Limitations & Evidence-Backed Sprint 12 Recommendation

- **Limitations:** Strictly prefix-bounded S3 records across the full 38M dataset are unavailable historically; strict pre-command testing here covers the 3 restored full-log days (`2025-07-07`, `2025-08-03`, `2025-08-09`), whereas long-horizon `LIVE` evaluation relies on the Sprint 6–9 prospective snapshot pipeline (`s3_decision_snapshots`).
- **Recommended Sprint 12 Direction (Ranked by Evidence):**
  1. **Feature Representation Redesign (Highest Priority):** Replace the degenerate 9-counter `STAGE_ALLOWED_FEATURES["S3"]` training vector (especially leaky `cnt_session_params` and constant `cnt_client_version=1`, `cnt_client_kex=1`) with the genuine leakage-free S1/S2 pre-command features already computed in `SessionFeatureExtractor` (`s1_kex_count`, `s1_cipher_count`, `s1_mac_count`, `s1_comp_count`, `s1_ver_len`, `s1_has_hassh`, client family flags including `go`, `s2_failed_logins`, and strictly pre-command `pre_pty`), trained **exclusively on S3-reached sessions**.
  2. **Non-Linear Tree Ensemble Candidate (`HistGradientBoostingClassifier` / Random Forest):** Pair the redesigned S1/S2 pre-command feature schema with a tree ensemble evaluated against `kex_len`, `R6`, and converged LR on held-out multi-day event-prefix splits AND prospective snapshots.
  3. **Preserve Probability Calibration for Budgeting vs Guard Thresholding:** Do **not** optimize fixed budget recall via unweighted threshold tweaks alone; use unweighted/calibrated probabilities (`Brier = 0.0342` vs balanced `0.0831`) and validate ranking (`PR-AUC`, `Recall@10%`) before updating Gatekeeper `model_s3.json`.
