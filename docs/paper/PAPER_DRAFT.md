# Budgeted SSH session triage with an adaptive lab sensor



## Abstract

The study asks whether early session evidence can guide escalation under a fixed budget. [source: README.md:17] At S3 the apparent early gain disappeared under controls: label-free activity ranked above the converged scorer and removing volume gave equal real-label and shuffle recall. [source: results/exp0/POSTHOC_ML_EVAL.md:10, results/exp0/POSTHOC_ML_EVAL.md:22, results/exp0/POSTHOC_ML_EVAL.md:26, results/exp0/POSTHOC_ML_EVAL.md:28] The archive could not certify pre-command validity. [source: results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:2, results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:12]

Experiment 1 returned INVALID at S2, INVALID at S4 and INCONCLUSIVE at S5. [source: results/exp1/EXPERIMENT1_RESULT.md:1-8] Native lab escalation demonstrates a deterministic policy rule. [source: docs/VIVA_QA.md:125]

## 1 Introduction

Selective escalation allocates a richer interaction to sessions admitted under the triage budget. [source: README.md:3] Risk R6 records overlap with published adaptive-honeypot work. [source: SPEC.md:305] The related-work survey remains incomplete because the claims ledger relies on snippets for a relevant adaptive system. [CITATION NEEDED] [source: CLAIMS.md:26]

There are two decisions to distinguish when considering deployment: whether a richer interaction can be supplied on demand, and whether the information available at admission identifies sessions that warrant that interaction. [source: README.md:17, README.md:23] A policy can answer the operational part of this question by reserving a richer persona for a specified event, even when the event has no demonstrated relationship to subsequent behaviour. [source: docs/VIVA_QA.md:125] The prediction question instead requires comparison with alternatives that have access to the same observations and face the same limit on the number of selected sessions. [source: results/exp0/POSTHOC_ML_EVAL.md:5-13]

## 2 System

The sensor uses Cowrie pinned to release 3.1.6. [source: README.md:272] The gatekeeper applies a durable per-session admission budget and recommends upward-only tier changes. [source: README.md:27, gatekeeper/policy.py:179] If the gatekeeper fails, the policy defaults to T1. [source: SPEC.md:117]

The native system can switch an established session from T1 to T2 while preserving the connection. [source: README.md:23] The dashboard masks identifiers and displays policy provenance. [source: README.md:28] The T3 guest remains unimplemented. [source: results/detector/DETECTOR_RESULT.md:2]

For the operator, the unit of admission matters because a single visitor may return and a single connection may generate several decisions as more evidence becomes available. [source: docs/DEMO_RUNBOOK.md:8-11] A useful reading of the native demonstration is therefore to follow an individual connection through the decision history, then separately examine what the service remembers when a visitor reconnects. [source: docs/DEMO_RUNBOOK.md:8-11] Monotonicity constrains what the policy may do after admission: a later observation should not make the same visitor see a lower tier or an inconsistent host identity. [source: SPEC.md:122]

The failure path answers a different operational question, namely what interaction the service should provide while it cannot obtain a decision from the gatekeeper. [source: SPEC.md:117]

## 3 Evaluation design

The tags eval-v1 and exp0-v1 identify the evaluation rules and Experiment 0 design, with later revisions recorded under eval-v2 and exp0-v2. [source: README.md:119, README.md:120, DECISIONS.md:144] The exploratory analysis compared learned and shuffled rankings against label-free activity and repeated the comparison after removing volume features. [source: results/exp0/POSTHOC_ML_EVAL.md:10, results/exp0/POSTHOC_ML_EVAL.md:22, results/exp0/POSTHOC_ML_EVAL.md:24, results/exp0/POSTHOC_ML_EVAL.md:26, results/exp0/POSTHOC_ML_EVAL.md:28] The shuffle diagnostic used a random recall reference with a fixed tolerance. [source: results/exp0/POSTHOC_ML_EVAL.md:5]

The event-prefix study used events before the anchor to predict subsequent activity, excluding sessions already positive at the anchor. [source: docs/EXPERIMENT1.md:6] Recall at a budget measures the share of positive sessions captured when the evaluator can select only a prescribed share of the cohort. [source: results/exp1/EXPERIMENT1_RESULT.md:4-12] This makes the ordering near the cutoff particularly consequential: different scores on sessions well inside or outside the selected group need not change the reported result. [source: results/exp1/ROOT_CAUSE.md:9]

The event-prefix design asks about subsequent activity among sessions that remain eligible at the anchor, so commands already visible to the scorer cannot also count toward the future command threshold. [source: docs/EXPERIMENT1.md:6] This definition excludes an easy but misleading success in which a session has already satisfied the target before the model is asked to predict it. [source: docs/EXPERIMENT1.md:6] The shuffled-target comparison retains the feature representation while disturbing the correspondence between observations and training outcomes, allowing the evaluation to ask whether useful ordering survives that disturbance. [source: results/exp0/NULL_DIAGNOSIS.md:5, results/exp0/NULL_DIAGNOSIS.md:11]

The constant-target fit goes further by removing session-specific target differences altogether, while the label-free comparison asks how much selection can be explained directly by the measured activity. [source: results/exp0/NULL_DIAGNOSIS.md:11, results/exp0/POSTHOC_ML_EVAL.md:10]

The interpretation of recall depends on what is held fixed in each comparison. [source: results/exp0/POSTHOC_ML_EVAL.md:5-13] Holding the reached cohort fixed allows the activity ranking, the trained ranking and the random reference to be compared against the same set of positive sessions. [source: results/exp0/POSTHOC_ML_EVAL.md:5-13, results/exp0/POSTHOC_ML_EVAL.md:22] The fitted rule belongs in a separate category from the activity sum because the rule itself used labels during training. [source: results/exp0/POSTHOC_ML_EVAL.md:13] Precision and recall describe the composition of the selected group, whereas the area under the precision–recall curve describes performance across operating points. [source: results/exp0/POSTHOC_ML_EVAL.md:7-16]

## 4 Results

The registered gate recorded a mechanical PASS-ML outcome. [source: results/exp0/EXP0_RESULT.md:4] The observed model had recall 0.291966, while the session permutation gave 0.649042. [source: results/exp0/NULL_DIAGNOSIS.md:5] In the post-hoc fit, negative activity alone reached recall 0.648992 and the converged learned scorer reached 0.306654. [source: results/exp0/POSTHOC_ML_EVAL.md:10, results/exp0/POSTHOC_ML_EVAL.md:22]

Removing volume columns gave identical recall of 0.111804 for the learned and shuffled controls. [source: results/exp0/POSTHOC_ML_EVAL.md:26, results/exp0/POSTHOC_ML_EVAL.md:28] The archived events could not certify a pre-command S3 feature set. [source: results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:12] At the 10% budget, S2 learned recall was 0.063583 against 0.099913 for negative activity and the verdict was INVALID. [source: results/exp1/EXPERIMENT1_RESULT.md:6, results/exp1/EXPERIMENT1_RESULT.md:12, results/exp1/metrics.json:438]

At S4 the learned and shuffled scorers both reached 0.35634 recall and the verdict was INVALID. [source: results/exp1/EXPERIMENT1_RESULT.md:7, results/exp1/metrics.json:1186] S5 learned recall was zero and the verdict was INCONCLUSIVE given the small positive cohort. [source: results/exp1/EXPERIMENT1_RESULT.md:8, results/exp1/EXPERIMENT1_RESULT.md:12] The original gate answer and the subsequent diagnosis address different questions: a comparison can meet a declared numerical threshold even when further controls reveal that the apparent ordering does not depend on the intended learning signal. [source: results/exp0/EXP0_RESULT.md:4, results/exp0/NULL_DIAGNOSIS.md:5, results/exp0/NULL_DIAGNOSIS.md:11]

Randomising the order of test rows left the permutation estimate unchanged, consistent with an estimator that gives tied observations at the boundary their average selection weight. [source: results/exp0/NULL_DIAGNOSIS.md:7] Constant scores at evaluation and constant targets during fitting are distinct interventions, because the fitting procedure can still assign different scores to feature vectors even when it receives identical training targets. [source: results/exp0/NULL_DIAGNOSIS.md:11] The fitted coefficients began at zero, and the finite sequence of updates left activity-dependent slopes while the intercept was still moving toward the optimum for a constant target. [source: results/exp0/NULL_ROOT_CAUSE.md:9]

In the refit, the discrepancy between the ranking from retained activity and the ranking from real targets is visible even after the learned fit has reached its loss stopping criterion. [source: results/exp0/POSTHOC_ML_EVAL.md:5, results/exp0/POSTHOC_ML_EVAL.md:10, results/exp0/POSTHOC_ML_EVAL.md:22] Removing the volume columns changes the question again: the comparison now asks how much the remaining representation can select after the most direct activity indicators are withheld. [source: results/exp0/POSTHOC_ML_EVAL.md:25] The equality between real-target and shuffle recall in that comparison limits attribution to learning, even though both figures can be calculated precisely for the frozen split. [source: results/exp0/POSTHOC_ML_EVAL.md:26, results/exp0/POSTHOC_ML_EVAL.md:28]

The later prefix study exposes a similar problem at the level of individual selections: the real and shuffled scorers differ in their ordering overall, yet assign identical selection weights at the operating cutoff. [source: results/exp1/ROOT_CAUSE.md:4, results/exp1/ROOT_CAUSE.md:9] An unweighted activity sum also reproduces those selection weights, so agreement in recall at this budget can be explained without reproducing every fitted coefficient or every rank in the cohort. [source: results/exp1/ROOT_CAUSE.md:7, results/exp1/ROOT_CAUSE.md:10] For the later command anchor, the scarcity of positive test sessions prevents a firm conclusion about predictive performance, which is a different limitation from matching the shuffle control. [source: results/exp1/EXPERIMENT1_RESULT.md:8, results/exp1/EXPERIMENT1_RESULT.md:12]

![S3 recall by scorer](figures/activity.svg)

The activity comparison uses the same frozen test cohort throughout, but the volume-removed row changes the input columns, so it should be read as a diagnostic intervention in the scoring procedure. [source: results/exp0/POSTHOC_ML_EVAL.md:5, results/exp0/POSTHOC_ML_EVAL.md:25]

![Stage recall and shuffled controls](figures/stage.svg)

The stage comparison shows how much of the positive cohort each ranking reaches at the specified budget, and the grey verdict labels retain the uncertainty associated with each stage. [source: results/exp1/EXPERIMENT1_RESULT.md:4-12] When the shuffled and learned bars coincide, it is the selection process at this budget that needs explaining before the learned ranking can be credited with an advantage. [source: results/exp1/ROOT_CAUSE.md:9]

## 5 Lab demonstration

The native demo escalates through the deterministic LAB_DEMO_NOT_ML policy rule. [source: docs/VIVA_QA.md:125] The live S5 adapter dispatches at command two, while the offline audit anchors at command three. [source: docs/EXPERIMENT1.md:4] The operator can run a scripted terminal session, inspect the stored decision at the terminal request and follow the associated tier chips for that connection. [source: docs/DEMO_RUNBOOK.md:8-11]

A slower scripted session exercises the declared command-count transition, while a reconnect from the same loopback address provides a separate opportunity to inspect visitor memory. [source: docs/DEMO_RUNBOOK.md:9-11] These observations answer whether the mechanism executed the declared policy in the lab, while the offline label controls address whether a learned ranking predicts future activity. [source: README.md:23, docs/DEMO_RUNBOOK.md:20]

## 6 Resource measurement

T1-final and T2-final sessions were matched on count and pacing, but shared one sensor process and differed in terminal allocation. [source: results/cost/COST_PER_TIER.md:74] Sampling included pauses and early T1 time in the T2-final workload. [source: results/cost/COST_PER_TIER.md:74] Across paired repeats the difference in mean CPU ranged from -0.25 to +0.66 percentage points, and the difference in mean memory ranged from +0.48 to +1.14 MB. [source: results/cost/COST_PER_TIER.md:75, results/cost/COST_PER_TIER.md:76]

Final tier identifies the outcome of a session rather than describing every instant during which the sensor worked on that session. [source: results/cost/COST_PER_TIER.md:3] The measured time shares credit each interval between consecutive decisions to the earlier tier, leaving the portions before the opening decision and after the closing decision unobserved. [source: results/cost/COST_PER_TIER.md:3] The repeat differences therefore describe two paced workloads as run, including their terminal allocation and pauses, and cannot isolate the resource effect of changing the persona alone. [source: results/cost/COST_PER_TIER.md:74]

![Ranges of repeat means by final tier](figures/cost.svg)

Each interval spans the observed repeat means for a workload, so its endpoints describe variation between runs and should not be interpreted as a confidence interval for an isolated persona effect. [source: results/cost/COST_PER_TIER.md:74, results/cost/COST_PER_TIER.md:75, results/cost/COST_PER_TIER.md:76] Matching the schedule helps make those workloads comparable, but does not remove the contribution of pauses or separate terminal allocation from the change of persona. [source: results/cost/COST_PER_TIER.md:74]

## 7 Replay and detector checks

Replay measured receipt of selected allowlisted inputs from one archive and could not establish response fidelity. [source: results/replay/REPLAY_RESULT.md:14] The detector comparison remains INCONCLUSIVE because handshake observations cannot distinguish authenticated personas and controlled deep scores are unavailable. [source: results/detector/DETECTOR_RESULT.md:2] For replay, the evidence is deliberately narrow: the service received a selected sequence of recorded inputs, but receipt provides no comparison between the responses a visitor saw in the archive and in the lab. [source: results/replay/REPLAY_RESULT.md:14]

For detection, an SSH handshake ends before the shell interaction whose persona is at issue, so an observation from that phase cannot establish whether the two authenticated environments are distinguishable. [source: results/detector/DETECTOR_RESULT.md:2] The inspected command-line help distinguishes handshake and deep modes but gives no controlled account selector, further limiting what a future comparison could attribute to an assigned persona. [source: results/detector/DETECTOR_RESULT.md:8]

## 8 Threats to validity and limitations

Historical S1 and S3 boundaries could not be identified. [source: README.md:29] The later offline test covered three audited days from one archive. [source: results/exp1/EXPERIMENT1_RESULT.md:2] Docker ingress merges client addresses, limiting visitor-memory comparisons. [source: README.md:41]

The populated dashboard uses scripted SYNTHETIC inputs and the marker checks use LAB sessions. [source: docs/DEMO_RUNBOOK.md:51, README.md:56] Human-study results and a live internet trial remain outstanding. [source: README.md:31] A boundary is more than a timestamp on some command: the evaluation needs to know which observations had reached the decision maker when the particular decision was requested. [source: results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:11, results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:12]

Consequently, evidence that commands can be ordered in an archive does not by itself certify a pre-command feature set for the historical decision. [source: results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:11, results/exp0/PRECOMMAND_NOT_VERIFIABLE.md:12] The difference between the live and offline command anchors also changes the information available at the decision, so the offline score cannot be transferred directly to the corresponding live stage. [source: docs/EXPERIMENT1.md:4, docs/EXPERIMENT1.md:6] The address limitation matters specifically for repeated visits: if distinct clients receive the same masked identifier, a later connection may inherit history that belongs to another client. [source: README.md:41]

The native loopback demonstration is the documented setting for showing distinct and returning visitors, whereas the Docker observation concerns isolation and the service path through the edge. [source: README.md:59]

These limitations affect different parts of the argument. The archive audit concerns whether an observation was available in time for historical prediction, while the native switching demonstration concerns what an executing sensor can do with an explicit decision. [source: README.md:23, README.md:29] Evidence about receipt of commands can inform the latter engineering discussion without resolving the separate questions of response fidelity, detector behaviour or participant experience. [source: results/replay/REPLAY_RESULT.md:14, results/detector/DETECTOR_RESULT.md:2, README.md:31]

## 9 Conclusion

The lab demonstrates connection-preserving escalation under a declared policy. [source: README.md:23, README.md:49] The controls leave the predictive triage question open. [source: README.md:17] The strongest evidence for the system concerns a concrete action that can be inspected in a stored session history: the native adapter can supply a different persona on an existing connection. [source: README.md:23, README.md:27]

The most informative negative result concerns the operating cutoff, where a feature-only ranking or a shuffled fit can account for apparent success even if a learned score looks promising in isolation. [source: results/exp1/ROOT_CAUSE.md:7, results/exp1/ROOT_CAUSE.md:9, results/exp1/ROOT_CAUSE.md:10] A subsequent predictive comparison would require a fresh holdout and identifiable historical boundaries for the proposed decision, alongside controls that can distinguish fitting to targets from ranking by activity. [source: README.md:29, results/exp0/POSTHOC_ML_EVAL.md:26, results/exp0/POSTHOC_ML_EVAL.md:28]

## Reproducibility

Run the prefix dataset and evaluation tests with `python -m pytest -q analysis/experiment1_dataset_test.py analysis/experiment1_eval_test.py`. [source: README.md:215]
