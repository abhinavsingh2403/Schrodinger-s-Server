"""Exercise the audit CLI with synthetic values independent of archived results."""

import json
import sys

from analysis import v3_audit_summary as audit


def test_report(tmp_path, monkeypatch, capsys):
    model = {
        "pr_auc": 0.7,
        "largest_tie_group": {"count": 15},
        "budgets": {"1%": {"recall": 0.1}, "5%": {"recall": 0.3}, "10%": {"recall": 0.4}},
    }
    family = {
        "heldout_test_family_rows": 20,
        "heldout_test_family_positives": 5,
        "heldout_family_base_rate": 0.25,
        "within_heldout_family_pr_auc": dict(zip(audit.LOFO, [0.2, 0.3, 0.4])),
        "global_test_pr_auc": dict(zip(audit.LOFO, [0.6, 0.7, 0.8])),
    }
    data = {
        "section1_evaluation_correctness": {
            "train_prevalence": 0.1, "validation_prevalence": 0.2, "test_prevalence": 0.3,
        },
        "section2_pw_len_and_fold_stability": {
            "five_fold_visitor_importance_stability": {
                name: {"mean": i / 10} for i, name in enumerate("abcdef")
            },
        },
        "section3_client_families_and_lofo": {"leave_one_client_family_out": {"holdout_X": family}},
        "section4_operational_budgets": {
            "Frozen_V2": model,
            "Selected_V3_Calibrated": dict(model, pr_auc=0.8),
            "V3_Safe_NoPwLen_Calibrated": dict(model, pr_auc=0.6),
        },
    }
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["audit", str(path)])
    audit.main()
    output = capsys.readouterr().out
    assert "0.1 / 0.2 / 0.3" in output
    assert "V2 | 0.7 | 0.1 | 0.3 | 0.4 | 15" in output
    assert "V3 calibrated | 0.8" in output
    assert "V3 safe (no pw_len) | 0.6" in output
    assert "X | 20 | 5 | 0.25 | 0.2/0.3/0.4 | 0.6/0.7/0.8" in output
    assert "f=0.5, e=0.4, d=0.3, c=0.2, b=0.1\n" in output
    assert "Prospective eligible: not in file" in output
    data["prospective_eligible_count"] = 0
    assert audit.summarize(data).endswith("Prospective eligible: 0")
