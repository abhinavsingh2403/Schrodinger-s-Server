"""Check report numbers and verdicts against the cited repository lines."""
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRACKET = re.compile(r"\[source: ([^\]]+)\]")
NUMBER = re.compile(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?(?!\w)")
VERDICT = re.compile(r"\b(?:INVALID|INCONCLUSIVE|PASS|REJECTED)\b", re.I)


REFERENCE = re.compile(r"([^:]+):(\d+)(?:-(\d+))?")
QUOTE = re.compile(r'["“`]([^"”`]+)["”`]')


def tokens(text):
    versions = set(re.findall(r"\d+(?:\.\d+){2,}", text))
    for version in versions:
        text = text.replace(version, " ")
    return versions | {Decimal(n.rstrip("%")) for n in NUMBER.findall(text)} | {
        v.upper() for v in VERDICT.findall(text)
    }


def failures(root, draft, margin=0):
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
                    evidence.append(source_window(root, ref.strip(), margin))
                except (OSError, ValueError) as exc:
                    yield n, f"{ref.strip()} — {exc}"
            missing = tokens(claim) - tokens(" ".join(evidence))
            if missing:
                yield n, "missing " + ", ".join(sorted(map(str, missing)))
        if tokens(line[start:]) or "[source:" in line[start:]:
            yield n, "missing or malformed citation"


def source_window(root, reference, margin=0):
    match = REFERENCE.fullmatch(reference)
    if not match:
        raise ValueError(f"invalid reference {reference}")
    name, start, end = match.groups()
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("source outside repository")
    # Some historic files have mixed encodings outside the cited lines.
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    first_line, last_line = int(start), int(end or start)
    if not 1 <= first_line <= last_line <= len(lines):
        raise ValueError(f"missing line {reference}")
    return "\n".join(lines[max(0, first_line - 1 - margin):last_line + margin])


def check_row(root, sentence, references, excerpts):
    sources = references.split(", ")
    quotes = excerpts.split("<br>")
    if len(sources) != len(quotes):
        raise ValueError("need one excerpt per source")
    windows = []
    for ref, quote in zip(sources, quotes):
        window = source_window(root, ref, margin=2)
        phrase = quote.strip().replace("&#124;", "|")
        if NUMBER.fullmatch(phrase):
            found = tokens(phrase) <= tokens(window)
        else:
            found = bool(phrase) and phrase.casefold() in window.casefold()
        if not found:
            raise ValueError(f"missing excerpt at {ref}: {phrase}")
        windows.append(window)
    evidence = "\n".join(windows)
    missing = tokens(sentence) - tokens(evidence)
    if missing:
        raise ValueError(f"missing numbers {sorted(map(str, missing))}")
    for phrase in QUOTE.findall(sentence):
        if phrase not in evidence:
            raise ValueError(f"missing quotation: {phrase}")


def main(root=ROOT):
    paper = root / "docs/paper"
    ledger = (paper / "CLAIM_SOURCES.md").read_text(encoding="utf-8")
    draft = (paper / "PAPER_DRAFT.md").read_text(encoding="utf-8")
    passed = failed = 0
    for line in ledger.splitlines():
        if not re.match(r"^\|\s*\d+\s*\|", line):
            continue
        fields = [cell.strip() for cell in line.strip("|").split("|")]
        try:
            number, sentence, references, _, excerpts = fields
            check_row(root, sentence, references, excerpts)
            if f"{sentence} [source: {references}]" not in draft:
                raise ValueError("draft and ledger disagree")
        except (OSError, ValueError) as error:
            failed += 1
            print(f"FAIL {fields[0]}: {error}")
        else:
            passed += 1
            print(f"PASS {number}")
    draft_issues = list(failures(root, draft, margin=2))
    for line_number, reason in draft_issues:
        print(f"FAIL draft line {line_number}: {reason}")
    print(f"PASS {passed} FAIL {failed}")
    return int(not passed or failed > 0 or bool(draft_issues))


if __name__ == "__main__":
    raise SystemExit(main())
