# Hybrid Decision Engine Evaluation Report

Generated: `2026-12-14T14:13:21.400359+00:00`

## 1. Baseline Diagnosis (Unmodified DEFAULT Mode)

- Synthetic auth+setup sessions: `120`
- 10% discretionary upgrade slots: `12`
- Discretionary upgrades triggered at S2: `10`
- Discretionary upgrades triggered at S3 ML: `0`
- Returning visitor memory obligations: `2`
- ML recommendations blocked/superseded: `60` S3 ML recs, `168` stage budget blocks

## 2. Operational Replay Mode Comparison (SYNTHETIC, Temp SQLite DBs)

> Caveat: Synthetic replay measures operational budget allocation, stage transition timing, counterfactual divergence, and compute latency; it does not establish real-world predictive accuracy.

| Mode | S2 Upgrades | S3 ML Upgrades | S4/S5 Upgrades | Memory Floor | Budget Util (%) | ML Tier Influence (%) | p50 (ms) | p95 (ms) | p99 (ms) | Fallbacks |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `DEFAULT` | 10 | 0 | 0 | 2 | 8.33% | 43.33% | 12.735 | 19.042 | 25.558 | 0 |
| `RULE_ONLY` | 10 | 0 | 0 | 2 | 8.33% | 0.00% | 12.840 | 20.275 | 29.173 | 0 |
| `ML_ONLY` | 0 | 11 | 0 | 0 | 9.17% | 41.33% | 12.484 | 19.037 | 29.458 | 0 |
| `HYBRID` | 0 | 11 | 0 | 0 | 9.17% | 41.33% | 12.243 | 20.169 | 33.976 | 0 |

## 3. Held-Out Historical S3 Evaluation

- Source: `results/exp0/test.parquet` (`N=100,793`, positives=`8,619`, base rate=`8.5512%`)
- Caveat: Held-out S3 counters (results/exp0/test.parquet) are whole-session aggregates including cnt_session_params and cnt_client_size; see Sprint 5/11 leakage findings.

| Method / Control | PR-AUC | Recall@1% | Recall@5% | Recall@10% | Precision@10% | Recall@20% | F1@Threshold |
|---|---:|---:|---:|---:|---:|---:|---:|
| `HYBRID` | 0.3483 | 0.1166 | 0.2906 | 0.2920 | 0.2496 | 0.2947 | 0.0547 |
| `ML_ONLY` | 0.3483 | 0.1166 | 0.2906 | 0.2920 | 0.2496 | 0.2947 | 0.0547 |
| `RULE_ONLY` | 0.0959 | 0.0240 | 0.0635 | 0.1128 | 0.0964 | 0.2113 | 0.0023 |
| `DEFAULT` | 0.0855 | 0.0100 | 0.0500 | 0.1000 | 0.0855 | 0.2000 | 0.1576 |
| `R0_random` | 0.0864 | 0.0104 | 0.0523 | 0.1030 | 0.0881 | 0.2068 | 0.0952 |
| `ConstantScoreControl` | 0.0855 | 0.0100 | 0.0500 | 0.1000 | 0.0855 | 0.2000 | 0.1576 |
| `ShuffledLabelControl` | 0.0857 | 0.0107 | 0.0526 | 0.1024 | 0.0876 | 0.2021 | 0.1561 |

## 4. Prospective Pre-Command Event-Prefix Boundary Verification

- Status: **NOT RUN** — EXPERIMENT1.md documents that historical event-prefix S3 lacks verified boundary logs; live prospective S3 collection requires deployment collection runs.

## 5. `exp-1` V4 Shadow Compatibility Assessment

- Live compatible: `False` (shadow-only analysis)
- Notes: exp-1 V4 candidate MultiComponentV4Ensemble requires 34 protocol/capability/password-class features and Sprint 18/19 model loaders that exist only on exp-1 and are not merged into landing-page/ai-engine. Live Gatekeeper remains pinned to models/model_s3.json.
