# Hybrid Decision Engine — Viva Q&A Guide

## 1. Where is AI used in this project?
AI (specifically L2-regularized Logistic Regression in [`models/model_s3.json`](../models/model_s3.json)) is used at **Stage S3 (Post-Auth Channel Setup)** inside Gatekeeper ([`gatekeeper/decision_api.py`](../gatekeeper/decision_api.py), [`gatekeeper/hybrid_engine.py`](../gatekeeper/hybrid_engine.py)) to rank incoming SSH sessions using 9 canonical session counters and decide whether to recommend escalation from `T1` Lite to `T2` Hardened within the 10% discretionary budget.

## 2. Why is machine learning necessary?
Static rule thresholds cannot easily rank multi-feature combinations under a tight 10% escalation cap. In particular, simple authentication rules like `R1_login_success` fire indiscriminately on automated credential-guessing bots, wasting scarce `T2` capacity (`0%` discretionary budget left for `S3` in the unmodified `DEFAULT` baseline).

## 3. Why was Logistic Regression selected?
Logistic Regression (`C=0.01`) was selected in Experiment 0 because it runs in pure Python with zero external runtime dependencies, evaluates in microseconds on CPU, provides deterministic calibrated cutoffs (`threshold_10pct_budget = 0.045197`), and admits exact additive log-odds feature attributions for explainability.

## 4. What is the hybrid decision engine?
The Hybrid Decision Engine ([`gatekeeper/hybrid_engine.py`](../gatekeeper/hybrid_engine.py)) coordinates stage-aware policies across `S1–S5`: it preserves visitor-memory floors (`S1`), evaluates authentication rules as evidence without consuming discretionary slots on login success alone (`S2`), delegates discretionary `T2` selection to the trained `S3` ML model at `0.045197` (`S3`), retains behavioral command-chaining rules (`S4`), and aligns `S5` to the 3rd command (`S5`), all governed by `SessionBudget`.

## 5. How does it differ from rule-based decisions?
In `RULE_ONLY` (and `DEFAULT` at `S2`), fixed heuristic thresholds (`0.70` for login success, `0.80` for PTY) trigger upgrades immediately, spending all 10% slots before `S3` ML runs. In `HYBRID`, `S2` defers discretionary upgrades to `S3`, allowing ML scores over 9 handshake/setup counters to prioritize discretionary `T2` allocation (`11` `S3` upgrades vs. `0` in `DEFAULT` on the 120-session operational suite).

## 6. How is ML influence measured?
[`analysis/ml_influence.py`](../analysis/ml_influence.py) performs **read-only paired counterfactual evaluation**: every eligible `S3` decision is evaluated both with ML enabled (`HYBRID`) and with ML disabled (`RULE_ONLY` fallback) under identical session features, visitor history, current tier, and remaining budget headroom. `ML Influence Rate = Decisions changed by ML / Eligible S3 decisions * 100`. Divergence measures operational impact, not predictive accuracy by itself.

## 7. How is the escalation budget enforced?
All modes share the single durable SQLite-backed `SessionBudget` ([`gatekeeper/policy.py`](../gatekeeper/policy.py)) serialized via `BEGIN IMMEDIATE`. Discretionary upgrades are admitted only while `escalated_sessions < floor(0.10 * total_unique_sessions)`, each `session_id` counts at most once across stages, and returning-visitor memory / existing `T2` tiers act as mandatory upward-only floors tracked separately (`mandatory_over_cap`).

## 8. What happens when the model fails?
Before inference, `validate_s3_model_artifact` verifies stage, exact 9-feature schema order, finite parameters, and threshold bounds. If [`models/model_s3.json`](../models/model_s3.json) is missing, corrupted, or schema-mismatched, Gatekeeper never crashes: it records `MODEL_UNAVAILABLE` or `MODEL_SCHEMA_MISMATCH` + `FALLBACK`, safely falls back to documented rules (`HYBRID`) or retains the mandatory `T1`/`memory` floor (`ML_ONLY`), and maintains SSH session continuity.

## 9. How does the system prevent data leakage?
1. `extract_canonical_s3_vector` projects strictly onto the 9 `STAGE_ALLOWED_FEATURES["S3"]` counters and ignores post-decision command/file-transfer/TCPIP fields.
2. In `HYBRID` `S5`, [`sensor/adaptive_server.py`](../sensor/adaptive_server.py) evaluates only at command `3` using `commands[:3]`, ignoring commands `4+`.
3. Historical held-out evaluation preserves source-disjoint chronological splits (`results/exp0/test.parquet`) and reports known whole-session counter caveats transparently.

## 10. Why is recall important?
The honeypot base rate of valuable sessions (`value = 1`, e.g., >=5 distinct commands or file transfers/direct-TCPIP) is only ~`3.23%` overall (`8.55%` among `S3`-reached test sessions). Accuracy on an imbalanced dataset is misleading (`ConstantScore` trivial baseline gets high accuracy while catching few positives); **Recall at fixed escalation budgets (1%/5%/10%/20%)** and **PR-AUC** measure how many valuable attacker sessions we actually capture inside scarce `T2` budget slots.

## 11. How are decisions explained?
Every decision produces structured reason codes (e.g. `ML_ABOVE_THRESHOLD`, `S2_AUTH_DEFERRED_TO_S3`, `BUDGET_BLOCKED`, `VISITOR_MEMORY_RETAINED`), a concise reason summary, budget status, and — when Logistic Regression runs at `S3` — exact additive linear log-odds contributions `weight * (x - min) / range` per feature, clearly noted as associative rather than causal.

## 12. What are the limitations of the current model?
The frozen [`models/model_s3.json`](../models/model_s3.json) model uses 9 aggregate session counters where `cnt_session_params` and `cnt_client_size` include whole-session counts (`POSTHOC_ML_EVAL.md` caveats), so whole-session historical metrics (`PR-AUC = 0.3483`) do not by themselves establish prospective pre-command superiority. Additionally, the `exp-1` `s3_precmd_v4` candidate requires 25 features not extracted on this branch.

## 13. How is the project ethically controlled?
Per [`SAFETY.md`](../SAFETY.md): loopback-only default bindings, no third-party scanning, no payload execution, `transferred_files.zip` banned, `T3` real-VM execution disabled, raw attacker IPs masked via salted HMAC-SHA256 (`vis_...` / `ses_...`), no secrets stored in SQLite or Git, and strict provenance labeling (`SYNTHETIC` / `LAB` / `LIVE` / `RECORDED` / `UNKNOWN`).
