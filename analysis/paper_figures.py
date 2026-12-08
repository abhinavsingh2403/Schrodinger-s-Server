"""Render the report figures directly from recorded metrics and workload repeats."""
import json
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
STAGES = "results/exp1/metrics.json"
POST = "results/exp0/POSTHOC_ML_EVAL.md"


def read_json(path):
    return json.loads((ROOT / path).read_text(encoding="utf8"))


def stage_rows():
    rows = []
    for stage, data in read_json(STAGES).items():
        for scorer in ("learned", "shuffle", data["baseline"], "random"):
            value = data["metrics"][scorer]["budgets"]["0.1"]["recall"]
            rows.append((f"{stage} {data['verdict']} / {scorer}", value, value))
    return rows


def post_rows():
    table = [[c.strip() for c in line.strip("|").split("|")]
             for line in (ROOT / POST).read_text(encoding="utf8").splitlines() if line.startswith("|")]
    rows = []
    for label, columns, target in (("Negative activity", "Negative activity", None),
                                   ("Converged learned", "All", "Real"),
                                   ("Shuffled", "All", "Shuffle"),
                                   ("Volume removed, learned", "Volume removed", "Real"),
                                   ("Random", "Random (expected ties)", None)):
        matches = [r for r in table if r[0] == columns and (target is None or r[1] == target)]
        if not matches:
            raise ValueError(f"Missing post-hoc result for {label}")
        row = max(matches, key=lambda r: int(r[2]) if target else 0)
        value = float(row[4] if target else row[1])
        rows.append((label, value, value))
    return rows


def cost_rows(key):
    rows = []
    for tier in ("T1", "T2"):
        data = read_json(f"results/cost/cost_{tier}_only.json")
        if not data["pure"]:
            raise ValueError(f"Impure workload: {tier}")
        values = [run["stats"][key] for run in data["runs"]]
        rows.append((tier + "-final", min(values), max(values)))
    return rows


def render(name, title, source, panels):
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg")
    ET.SubElement(svg, "title").text = title
    def label(x, y, value):
        ET.SubElement(svg, "text", x=str(x), y=str(y), fill="#263341",
                      attrib={"font-family": "sans-serif", "font-size": "15"}).text = value
    label(12, 28, title)
    y = 48
    for axis, rows, ranges in panels:
        limit = max(r[2] for r in rows) if ranges else 1
        label(12, y+10, axis + f"   (scale 0 to {limit})")
        y += 40
        for category, low, high in rows:
            label(12, y, category)
            start = low if ranges else 0
            ET.SubElement(svg, "rect", x=str(300+360*start/limit), y=str(y-12),
                          width=str(max(1, 360*(high-start)/limit)), height="12", fill="#626d77")
            label(680, y, f"{low} – {high}" if ranges else str(high))
            y += 26
        y += 18
    label(12, y, "source: " + source)
    svg.set("viewBox", f"0 0 850 {y+18}")
    dest = ROOT / "docs/paper/figures"
    dest.mkdir(exist_ok=True)
    ET.ElementTree(svg).write(dest / name, encoding="utf-8", xml_declaration=True)


def main():
    render("stage.svg", "Experiment 1: selection at a 10% budget", STAGES,
           [("Stage and scorer / recall", stage_rows(), False)])
    render("activity.svg", "Post-hoc S3 comparison", POST,
           [("Scorer / recall", post_rows(), False)])
    render("cost.svg", "Matched workloads: range of repeat means",
           "results/cost/cost_T1_only.json, results/cost/cost_T2_only.json",
           [("Workload / mean CPU (%)", cost_rows("mean_cpu_pct"), True),
            ("Workload / mean memory (MB)", cost_rows("mean_memory_mb"), True)])


if __name__ == "__main__":
    main()
