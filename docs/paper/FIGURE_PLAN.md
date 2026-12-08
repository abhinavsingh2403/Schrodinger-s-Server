# Proposed figures

| Name | Data | Display and caption |
|---|---|---|
| Activity sensitivity | results/exp0/POSTHOC_ML_EVAL.md | Pair trained and shuffled recall before and after volume removal. Both fits respond to activity on the same split. |
| Stage controls | results/exp1/metrics.json | Show held-out learned, baseline and shuffled recall with the verdict beside each stage. The S4 shuffle matches the learned score. |
| Paired resource repeats | results/cost/COST_PER_TIER.md | Plot final-tier means by repeat in separate CPU and memory panels. Terminal allocation differs within this shared process. |
| Replay receipt | results/replay/REPLAY_RESULT.md | Compare attempts and complete receipts by arm and repeat. Repeats reuse selected inputs and cannot assess response fidelity. |
| Marker coverage | results/study/marker_consistency.json | Compare sessions and markers by scripted scenario. Distinguish early closes from missing markers after a decision. |
