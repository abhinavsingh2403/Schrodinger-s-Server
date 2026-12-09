# Sprint 13: `s3_precmd_v2` Candidate Model Report

**Date:** 2026-12-09  
**Branch:** `exp-1`  
**Schema:** `s3_precmd_v2` (12 strictly pre-command features; zero post-command counters)  
**Original Model Untouched:** `models/model_s3.json` (`SHA-256: 7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd`)

---

## 1. Distribution Shift Investigation (33.95% → 28.63% → 3.08%)

Independent verification across `train_s3_precmd_v2.parquet` (`2025-07-07`, `55,039`), `validation_s3_precmd_v2.parquet` (`2025-08-03`, `52,184`), and `test_s3_precmd_v2.parquet` (`2025-08-09`, `64,219`) confirmed:
- `schema_version == "s3_precmd_v2"` on 100% of rows, `label_definition_consistent = True` (`v_full == (distinct_cmd_count >= 5 OR has_transfer > 0 OR has_tcpip > 0)`), zero cross-split session or visitor overlaps, and identical `160` active Cowrie sensors / honeypot IPs across all three dates.
- **Root causes of the prevalence drop:**
  1. **Real SSH client-population & Go-botnet behavioral shift:** Pre-purge raw S3 sessions show `SSH-2.0-Go` positive rate fell from `25.77%` (`12,017 / 46,639`) on `2025-07-07` to `4.80%` (`1,773 / 36,924`) on `2025-08-03` and `2.46%` (`1,776 / 72,324`) on `2025-08-09`, while single-command `SSH-2.0-Go` scanning surged on `2025-08-09` (`91.54%` of fresh-IP test S3 sessions, only `0.23%` positive `137 / 58,788`).
  2. **Sequential IP-disjoint purging:** Purging `2025-08-09` against IPs seen in `2025-07-07 | 2025-08-03` removed `39,816` recurring S3 sessions (`104,035 → 64,219`) containing `17,383` of `19,360` (`89.8%`) of the day's positives, leaving primarily single-command fresh-IP scanners alongside rare high-value `libssh` attackers (`62.13%` positive, `1,621 / 2,609`, representing `82.0%` of test positives).

---

## 2. Validation Comparison & Selection (`2025-08-03`, N = 52,184, P = 14,938, Base Rate = 0.286256)

Selection rule (locked strictly on validation before touching test): **PR-AUC → Recall@10% → min Brier**.

| Model / Baseline | PR-AUC | Recall @ 10% | Precision @ 10% | F1 @ 10% | Brier | ECE |
|---|---:|---:|---:|---:|---:|---:|
| **`GBDT_50t_d3_lr0.08_unbal` (Selected)** | **`0.713445`** | **`0.295028`** | **`0.844434`** | **`0.4373`** | **`0.14450`** | `0.16062` |
| `LR_C0.1_unbalanced` | `0.695030` | `0.2908` | `0.8323` | `0.4310` | `0.14725` | **`0.13871`** |
| `LR_C1.0_unbalanced` | `0.694582` | `0.2909` | `0.8325` | `0.4311` | `0.14690` | `0.13985` |
| `LR_C1.0_balanced` | `0.693090` | `0.2908` | `0.8324` | `0.4311` | `0.20584` | `0.27114` |
| `GBDT_60t_d4_lr0.08_unbal` | `0.669903` | `0.2518` | `0.7206` | `0.3732` | `0.15425` | `0.17375` |
| `GBDT_60t_d4_lr0.08_bal` | `0.668984` | `0.2397` | `0.6862` | `0.3553` | `0.21360` | `0.27582` |
| `RF_40t_d5_unbalanced` | `0.660136` | `0.2552` | `0.7306` | `0.3783` | `0.14775` | `0.13414` |
| `RF_40t_d6_balanced` | `0.641386` | `0.2390` | `0.6842` | `0.3543` | `0.20364` | `0.26776` |
| `Rule_S1_kex_count` (best baseline) | `0.662937` | `0.2717` | `0.7775` | `0.4026` | — | — |
| `Rule_composite_libssh_or_failed` | `0.616829` | `0.2267` | `0.6490` | `0.3361` | `0.18061` | `0.11805` |
| `Baseline_R0_random` | `0.289401` | `0.1014` | `0.2901` | `0.1502` | — | — |
| `Baseline_constant_prevalence` / `majority_zero` | `0.286256` | `0.1000` | `0.2863` | `0.1482` | — | — |

At `1%` validation budget (`522` sessions), `GBDT_50t_d3_lr0.08_unbal` achieves **`1.0000` precision (`522 / 522`)**, and at `10%` reaches `4,407.1 / 5,219` (`29.50%` recall out of a `34.93%` oracle ceiling).

---

## 3. Untouched Held-Out Test Evaluation (`2025-08-09`, N = 64,219, P = 1,977, Base Rate = 0.030785)

| Model / Baseline | PR-AUC | Recall @ 10% | Precision @ 10% | F1 @ 10% | Brier | ECE |
|---|---:|---:|---:|---:|---:|---:|
| **`GBDT_50t_d3_lr0.08_unbal` (Selected)** | **`0.686037`** | **`0.9946`** | **`0.3062`** | **`0.4682`** | `0.04186` | `0.07993` |
| `LR_C0.1_unbalanced` | `0.635831` | `0.9683` | `0.2981` | `0.4559` | **`0.04016`** | **`0.07647`** |
| `RF_40t_d5_unbalanced` | `0.409373` | `0.9946` | `0.3062` | `0.4682` | `0.04574` | `0.09416` |
| `Rule_S1_kex_count` (strongest baseline) | `0.611621` | `0.9385` | `0.2889` | `0.4418` | — | — |
| `Rule_composite_libssh_or_failed` | `0.525218` | `0.8461` | `0.2605` | `0.3983` | — | — |
| `Rule_S1_is_libssh` | `0.514974` | `0.8311` | `0.2558` | `0.3912` | — | — |
| `Rule_S2_failed_logins` | `0.065227` | `0.1408` | `0.0434` | `0.0663` | — | — |
| `Rule_S3_pre_pty` | `0.031320` | `0.1023` | `0.0315` | `0.0482` | — | — |
| `Baseline_constant_prevalence` | `0.030785` | `0.1000` | `0.0308` | `0.0471` | — | — |
| `Baseline_R0_random` | `0.030253` | `0.0961` | `0.0296` | `0.0452` | — | — |

Selected model (`GBDT_50t_d3_lr0.08_unbal`) across budgets on held-out test (`64,219` sessions):
- **`1%` (`643` escalated):** `TP=469.8`, `FP=173.2`, `Precision=0.7307` (`23.74x` lift), `Recall=0.2377`
- **`5%` (`3,211` escalated):** `TP=1,932.0`, `FP=1,279.0`, `Precision=0.6017` (`19.54x` lift), `Recall=0.9772`, `F1=0.7448`
- **`10%` (`6,422` escalated):** `TP=1,966.3`, `FP=4,455.7`, `Precision=0.3062` (`9.95x` lift vs `0.30785` oracle max), `Recall=0.9946`, `F1=0.4682`
- **`20%` (`12,844` escalated):** `TP=1,970.1`, `FP=10,873.9`, `Precision=0.1534` (`4.98x` lift), `Recall=0.9965`

Top GBDT split-gain feature importances: `s1_ver_len` (`0.458291`), `s1_kex_count` (`0.317706`), `s1_cipher_count` (`0.130685`), `s1_mac_count` (`0.044654`), `pre_pty` (`0.041452`), `s1_is_openssh` (`0.005589`), `s1_comp_count` (`0.001333`), `s1_is_libssh` (`0.000288`).

---

## 4. Candidate Artifacts & Limitations

- **Saved Candidate Models (`models/candidates/s3_precmd_v2/`):**
  - `selected_candidate.json` (`GBDT_50t_d3_lr0.08_unbal`)
  - `gradient_boosting_candidate.json`
  - `logistic_regression_candidate.json` (`LR_C0.1_unbalanced`)
  - `random_forest_candidate.json` (`RF_40t_d5_unbalanced`)
- **Limitations:**
  - `GBDT_50t_d3_lr0.08_unbal` probability estimates reflect the July 7 training prior (`33.95%` → `mean_pred=0.1106` vs `0.0308` empirical test base rate, `calibration_bias=+0.0798`), so deployment should rank via budget quota or apply prior-odds / Platt recalibration on prospective/validation windows rather than using raw probability thresholds.
  - Because client handshake signatures dominate prediction (`s1_ver_len`, `s1_kex_count`, `s1_cipher_count`, `s1_mac_count`), adversarial attackers spoofing Go/scanner KEX banners remain a potential evasion vector to monitor in prospective Gatekeeper telemetry.
