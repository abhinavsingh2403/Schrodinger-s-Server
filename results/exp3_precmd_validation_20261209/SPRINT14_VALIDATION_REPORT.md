# Sprint 14 — Independent Validation, Robustness & Generalization Report

- Generated UTC: `2026-12-09T19:20:04.489314+00:00`
- Selected Candidate: `GBDT_50t_d3_lr0.08_unbal` (`GradientBoostingClassifier`)
- Selected Candidate SHA-256: `0e31cb2e9122783996f27b3ee6ccaabd5cd9ca60de5ad726492d8bcfe70905c1`
- Original `models/model_s3.json` SHA-256: `7128b0abbe5e25b5b524a184da5ad702c57ca158bb7ad6a502134426df0306cd` (unchanged=True)
- Schema: `s3_precmd_v2` (12 features)

## Phase 2 — Ranking & Tie-Handling Audit (10% Budget)

- Validation (`N=52,184`, `k=5,219`): `unique_scores=44`, grouped step PR-AUC=`0.713445` (repo diff=`0.00e+00`)
- Test (`N=64,219`, `k=6,422`): `unique_scores=32`, grouped step PR-AUC=`0.686037`, deterministic sample AP=`0.704208`
- Test 10% boundary tie bin: score=`0.33631334`, count=`8,385`, positives=`5` (rate=`0.0006`), slots needed=`434`, TP from tie bin=`0.0001`
- Test Recall@10% regimes: fractional=`0.9946`, optimistic=`0.9970`, pessimistic=`0.9944`, input_order=`0.9944`, session_key_order=`0.9944`

## Phase 3 — Feature Ablations (Test & Validation)

| Variant | Val PR-AUC | Val R@10% | Test PR-AUC | Test P@10% | Test R@10% |
| --- | ---: | ---: | ---: | ---: | ---: |
| `Full_frozen_candidate` | 0.7134 | 0.2950 | 0.6860 | 0.3062 | 0.9946 |
| `Ablation_no_client_family` | 0.6945 | 0.2923 | 0.4452 | 0.3062 | 0.9946 |
| `Ablation_no_ver_len` | 0.6928 | 0.2913 | 0.4423 | 0.3062 | 0.9946 |
| `Ablation_no_handshake_counts` | 0.5965 | 0.2310 | 0.2812 | 0.2860 | 0.9289 |
| `Ablation_behavioral_only` | 0.2987 | 0.1106 | 0.0708 | 0.0433 | 0.1406 |
| `Ablation_behavioral_plus_hassh` | 0.2987 | 0.1106 | 0.0708 | 0.0433 | 0.1406 |
| `Ablation_only_ver_len` | 0.6648 | 0.2677 | 0.6062 | 0.2869 | 0.9319 |
| `Ablation_only_kex_count` | 0.5994 | 0.1744 | 0.3374 | 0.2891 | 0.9390 |

## Phase 5 — Probability Calibration Audit

- Raw Validation: prev=`0.2863`, mean_pred=`0.4119`, Brier=`0.144497` (const=`0.204314`), ECE=`0.160622`, slope=`1.9630`, intercept=`-0.9686`
- Raw Test: prev=`0.0308`, mean_pred=`0.1106`, Brier=`0.041863` (const=`0.029838`), ECE=`0.079931`, slope=`3.3202`, intercept=`-2.5893`

## Phase 6 & 7 — Held-Out Test Baselines & Visitor-Cluster 95% CIs

| Scorer | Test PR-AUC [95% CI] | Test P@10% [95% CI] | Test R@10% [95% CI] | Delta PR-AUC vs GBDT [95% CI] |
| --- | --- | --- | --- | --- |
| `GBDT_50t_d3_lr0.08_unbal` | 0.6860 [0.6486, 0.7236] | 0.3062 [0.1381, 0.6847] | 0.9946 [0.4909, 1.0000] | — |
| `LR_C0.1_unbalanced` | 0.6358 [0.5984, 0.6736] | 0.2981 [0.1366, 0.6617] | 0.9683 [0.4756, 0.9990] | +0.0502 [+0.0331, +0.0683] |
| `RF_40t_d5_unbalanced` | 0.4094 [0.3101, 0.5540] | 0.3062 [0.0764, 0.4156] | 0.9946 [0.0996, 1.0000] | +0.2767 [+0.1441, +0.3631] |
| `Rule_S1_kex_count` | 0.6116 [0.5726, 0.6487] | 0.2889 [0.1303, 0.6458] | 0.9385 [0.4625, 0.9519] | +0.0744 [+0.0557, +0.0943] |
| `Rule_composite_libssh_or_failed` | 0.5252 [0.4805, 0.5699] | 0.2605 [0.1183, 0.6325] | 0.8461 [0.4597, 0.9032] | +0.1608 [+0.0949, +0.2264] |
| `Baseline_constant_prevalence` | 0.0308 [0.0139, 0.1353] | 0.0308 [0.0139, 0.1353] | 0.1000 [0.1000, 0.1000] | +0.6553 [+0.5435, +0.6973] |
| `Baseline_R0_random` | 0.0303 [0.0137, 0.1353] | 0.0296 [0.0130, 0.1320] | 0.0961 [0.0834, 0.1074] | +0.6558 [+0.5433, +0.6972] |
| `Ablation_no_client_family` | 0.4452 [0.3514, 0.5751] | 0.3062 [0.1381, 0.5185] | 0.9946 [0.3466, 1.0000] | +0.2408 [+0.1180, +0.3188] |
| `Ablation_no_ver_len` | 0.4423 [0.3502, 0.5716] | 0.3062 [0.1381, 0.5156] | 0.9946 [0.3450, 1.0000] | +0.2437 [+0.1225, +0.3227] |
| `Ablation_no_handshake_counts` | 0.2812 [0.2016, 0.4246] | 0.2860 [0.0358, 0.4008] | 0.9289 [0.0371, 0.9498] | +0.4048 [+0.2592, +0.4909] |
| `Ablation_behavioral_plus_hassh` | 0.0708 [0.0494, 0.1713] | 0.0433 [0.0194, 0.1840] | 0.1406 [0.1276, 0.1544] | +0.6152 [+0.5085, +0.6552] |
| `Ablation_behavioral_only` | 0.0708 [0.0494, 0.1713] | 0.0433 [0.0194, 0.1840] | 0.1406 [0.1276, 0.1544] | +0.6152 [+0.5085, +0.6552] |

## Phase 8 — Prospective Validation Readiness

- Ready: `False`
- DB Checked: `gatekeeper/gatekeeper.db` (exists=`True`, total_snapshots=`0`, eligible_v2=`0`)
- Blockers: `["prospective_s3_pipeline.py export currently restricts output to legacy 9 REQUIRED_S3_FEATURE_NAMES (drops ['s1_ver_len', 's1_has_hassh', 's1_is_openssh', 's1_is_libssh', 's1_is_paramiko', 's1_is_go', 's1_kex_count', 's1_cipher_count', 's1_mac_count', 's1_comp_count', 's2_failed_logins', 'pre_pty'])", 'sqlite_missing_prospective_tables (only legacy schema present)']`
