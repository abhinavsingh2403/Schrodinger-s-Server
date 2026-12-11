"""Report archived sprint verification metrics without fitting or loading models."""

import argparse
import json
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "results/exp4_precmd_recovery_20261210/sprint18_verification.json"
MODELS = {
    "Frozen_V2": "V2",
    "Selected_V3_Calibrated": "V3 calibrated",
    "V3_Safe_NoPwLen_Calibrated": "V3 safe (no pw_len)",
}
LOFO = ("v2_lofo", "v3_full_lofo", "v3_safe_no_pwlen_lofo")


def summarize(data):
    """Keep the reported budget recalls separate from the alternative tie policies."""
    evaluation = data["section1_evaluation_correctness"]
    prevalence = [evaluation[f"{split}_prevalence"] for split in ("train", "validation", "test")]
    lines = ["Prevalence train / validation / test: " + " / ".join(map(str, prevalence))]
    lines.append("Model | PR-AUC | Recall 1% | 5% | 10% | Largest tie")
    for key, label in MODELS.items():
        row = data["section4_operational_budgets"][key]
        recalls = [row["budgets"][budget]["recall"] for budget in ("1%", "5%", "10%")]
        values = [label, row["pr_auc"], *recalls, row["largest_tie_group"]["count"]]
        lines.append(" | ".join(map(str, values)))

    lines.append("Holdout | Rows | Positives | Rate | Within PR-AUC | Global PR-AUC (both V2/V3 full/V3 safe)")
    families = data["section3_client_families_and_lofo"]["leave_one_client_family_out"]
    for family, row in families.items():
        values = [family.removeprefix("holdout_"), row["heldout_test_family_rows"],
                  row["heldout_test_family_positives"], row["heldout_family_base_rate"]]
        for metric in ("within_heldout_family_pr_auc", "global_test_pr_auc"):
            values.append("/".join(str(row[metric][model]) for model in LOFO))
        lines.append(" | ".join(map(str, values)))

    stability = data["section2_pw_len_and_fold_stability"]["five_fold_visitor_importance_stability"]
    top = sorted(stability, key=lambda name: stability[name]["mean"], reverse=True)[:5]
    lines.append("Mean importance: " + ", ".join(f"{name}={stability[name]['mean']}" for name in top))
    lines.append("Prospective eligible: " + str(data.get("prospective_eligible_count", "not in file")))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=DEFAULT)
    args = parser.parse_args()
    print(summarize(json.loads(args.path.read_text(encoding="utf-8"))))


if __name__ == "__main__":
    main()
