"""Check report numbers and verdicts against the cited repository lines."""
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRACKET = re.compile(r"\[source: ([^\]]+)\]")
NUMBER = re.compile(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?(?!\w)")
VERDICT = re.compile(r"\b(?:INVALID|INCONCLUSIVE|PASS|REJECTED)\b", re.I)


def tokens(text):
    versions = set(re.findall(r"\d+(?:\.\d+){2,}", text))
    for version in versions:
        text = text.replace(version, " ")
    return versions | {Decimal(n.rstrip("%")) for n in NUMBER.findall(text)} | {
        v.upper() for v in VERDICT.findall(text)
    }


def failures(root, draft):
    for n, line in enumerate(draft.splitlines(), 1):
        if line.lstrip().startswith(("#", "![")):
            continue
        start = 0
        for match in BRACKET.finditer(line):
            claim = line[start:match.start()]
            start = match.end()
            evidence = []
            for ref in match[1].split(","):
                try:
                    path, span = ref.strip().rsplit(":", 1)
                    bounds = re.fullmatch(r"(\d+)(?:-(\d+))?", span)
                    if not bounds:
                        raise ValueError("invalid range")
                    lo, hi = int(bounds[1]), int(bounds[2] or bounds[1])
                    file = (root / path).resolve()
                    if not file.is_relative_to(root.resolve()):
                        raise ValueError("outside repository")
                    lines = file.read_bytes().decode("utf-8-sig", errors="replace").splitlines()
                    if not 1 <= lo <= hi <= len(lines):
                        raise ValueError("missing line")
                    evidence.extend(lines[lo-1:hi])
                except (OSError, ValueError) as exc:
                    yield n, f"{ref.strip()} — {exc}"
            missing = tokens(claim) - tokens(" ".join(evidence))
            if missing:
                yield n, "missing " + ", ".join(sorted(map(str, missing)))
        if tokens(line[start:]) or "[source:" in line[start:]:
            yield n, "missing or malformed citation"


def main():
    issues = list(failures(ROOT, (ROOT / "docs/paper/PAPER_DRAFT.md").read_text(encoding="utf-8-sig")))
    print("Line | Failure")
    for n, reason in issues:
        print(n, "|", reason)
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
