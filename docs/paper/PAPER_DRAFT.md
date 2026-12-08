# Budgeted SSH session triage with an adaptive lab sensor

## Abstract

The study asks whether early session evidence can guide escalation under a fixed budget. [source: README.md:17]

The native lab can change the persona during an SSH connection. [source: README.md:23]

On the audited archive the command-stage scorer retained its recall under label shuffling, leaving no validated gain. [source: results/exp1/EXPERIMENT1_RESULT.md:7]

## 1 Introduction

Selective escalation allocates a richer interaction to sessions admitted under the triage budget. [source: README.md:3]

Risk R6 records overlap with published adaptive-honeypot work. [source: SPEC.md:305]

The related-work survey remains incomplete because the claims ledger relies on snippets for a relevant adaptive system. [CITATION NEEDED] [source: CLAIMS.md:26]

## 2 System

The sensor uses Cowrie pinned to release 3.1.6. [source: README.md:272]

The gatekeeper applies a durable per-session admission budget and recommends upward-only tier changes. [source: README.md:27, gatekeeper/policy.py:179]

If the gatekeeper fails, the policy defaults to T1. [source: SPEC.md:117]

The native system can switch an established session from T1 to T2 while preserving the connection. [source: README.md:23]

The dashboard masks identifiers and displays policy provenance. [source: README.md:28]

The T3 guest remains unimplemented. [source: results/detector/DETECTOR_RESULT.md:2]

## 3 Evaluation design

The tags eval-v1 and exp0-v1 identify the evaluation rules and Experiment 0 design, with later revisions recorded under eval-v2 and exp0-v2. [source: README.md:119, README.md:120, DECISIONS.md:144]

The exploratory analysis compared learned and shuffled rankings against label-free activity and repeated the comparison after removing volume features. [source: README.md:55]

The shuffle diagnostic used a random recall reference with a fixed tolerance. [source: results/exp0/POSTHOC_ML_EVAL.md:5]

The event-prefix study used events before the anchor to predict subsequent activity, excluding sessions already positive at the anchor. [source: docs/EXPERIMENT1.md:6]

## 4 Results

The registered gate recorded a mechanical PASS-ML outcome. [source: results/exp0/EXP0_RESULT.md:4]

The observed model had recall 0.291966, while the session permutation gave 0.649042. [source: results/exp0/NULL_DIAGNOSIS.md:5]

In the post-hoc fit, negative activity alone reached recall 0.648992 and the converged learned scorer reached 0.306654. [source: results/exp0/POSTHOC_ML_EVAL.md:10, results/exp0/POSTHOC_ML_EVAL.md:22]

Removing volume columns gave identical recall of 0.111804 for the learned and shuffled controls. [source: README.md:55]

The archived events could not certify a pre-command S3 feature set. [source: results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:2]

At the 10% budget, S2 learned recall was 0.063583 against 0.099913 for negative activity and the verdict was INVALID. [source: results/exp1/EXPERIMENT1_RESULT.md:6, results/exp1/EXPERIMENT1_RESULT.md:12, results/exp1/metrics.json:438]

At S4 the learned and shuffled scorers both reached 0.35634 recall and the verdict was INVALID. [source: results/exp1/EXPERIMENT1_RESULT.md:7, results/exp1/metrics.json:1186]

S5 learned recall was zero and the verdict was INCONCLUSIVE given the small positive cohort. [source: results/exp1/EXPERIMENT1_RESULT.md:8, results/exp1/EXPERIMENT1_RESULT.md:12]

## 5 Lab demonstration

The native demo escalates through the deterministic LAB_DEMO_NOT_ML policy rule. [source: docs/VIVA_QA.md:125]

The live S5 adapter dispatches at command two, while the offline audit anchors at command three. [source: docs/EXPERIMENT1.md:4]

## 6 Resource measurement

T1-final and T2-final sessions were matched on count and pacing, but shared one sensor process and differed in terminal allocation. [source: results/cost/COST_PER_TIER.md:74]

Sampling included pauses and early T1 time in the T2-final workload. [source: results/cost/COST_PER_TIER.md:74]

Across paired repeats the difference in mean CPU ranged from -0.25 to +0.66 percentage points, and the difference in mean memory ranged from +0.48 to +1.14 MB. [source: results/cost/COST_PER_TIER.md:75, results/cost/COST_PER_TIER.md:76]

## 7 Replay and detector checks

Replay measured receipt of selected allowlisted inputs from one archive and could not establish response fidelity. [source: results/replay/REPLAY_RESULT.md:14]

The detector comparison remains INCONCLUSIVE because handshake observations cannot distinguish authenticated personas and controlled deep scores are unavailable. [source: results/detector/DETECTOR_RESULT.md:2]

## 8 Threats to validity and limitations

Historical S1 and S3 boundaries could not be identified. [source: README.md:29]

The later offline test covered three audited days from one archive. [source: results/exp1/EXPERIMENT1_RESULT.md:2]

Docker ingress merges client addresses, limiting visitor-memory comparisons. [source: README.md:41]

The populated dashboard uses scripted SYNTHETIC inputs and the marker checks use LAB sessions. [source: docs/DEMO_RUNBOOK.md:51, README.md:56]

Human-study results and a live internet trial remain outstanding. [source: README.md:31]

## 9 Conclusion

The lab demonstrates connection-preserving escalation under a declared policy. [source: README.md:23, README.md:49]

The controls leave the predictive triage question open. [source: README.md:17]

## Reproducibility

Run the prefix dataset and evaluation tests with `python -m pytest -q analysis/experiment1_dataset_test.py analysis/experiment1_eval_test.py`. [source: README.md:215]
