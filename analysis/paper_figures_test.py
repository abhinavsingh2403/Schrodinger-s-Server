"""Check plotted recall and range endpoints against independent source reads."""
from analysis import paper_figures as f


def test_figure_values():
    stages = f.read_json(f.STAGES)
    for label, _, value in f.stage_rows():
        stage, _, _, scorer = label.split()
        assert value == stages[stage]["metrics"][scorer]["budgets"]["0.1"]["recall"]
    text = (f.ROOT / f.POST).read_text(encoding="utf8")
    for (_, _, value), prefix in zip(f.post_rows(), ("| Negative activity |", "| All | Real | 5532 |",
            "| All | Shuffle |", "| Volume removed | Real |", "| Random (expected ties) |"), strict=True):
        line = next(line for line in text.splitlines() if line.startswith(prefix))
        assert float(line.split("|")[5 if " | Real |" in line or " | Shuffle |" in line else 2]) == value
    for key in ("mean_cpu_pct", "mean_memory_mb"):
        for label, low, high in f.cost_rows(key):
            tier = label.split("-")[0]
            runs = f.read_json(f"results/cost/cost_{tier}_only.json")["runs"]
            assert (low, high) == (min(r["stats"][key] for r in runs), max(r["stats"][key] for r in runs))
