"""Check source windows and claim failures using only temporary documents."""

import pytest

from analysis.paper_citations import main


@pytest.mark.parametrize("ref,quote,expected", [
    ("result.md:1", "sample score", 0),
    ("result.md:4", "sample score", 0),
    ("result.md:1-3", "sample score", 0),
    ("result.md:6", "sample score", 1),
    ("result.md:3-7", "sample score", 1),
    ("result.md:3", "wrong score", 1),
    ("result.md:3", "0.27", 1),
])
def test_citations(tmp_path, capsys, ref, quote, expected):
    paper = tmp_path / "docs/paper"
    paper.mkdir(parents=True)
    source = tmp_path / "result.md"
    source.write_text("one\ntwo\nsample score 0.275\nfour\nfive\nsix\n", encoding="utf-8")
    sentence = 'The "sample score" was 0.275.'
    ledger = paper / "CLAIM_SOURCES.md"
    ledger.write_text(f"| 1 | {sentence} | {ref} | TRUE | {quote} |", encoding="utf-8")
    draft = paper / "PAPER_DRAFT.md"
    draft.write_text(f"{sentence} [source: {ref}]", encoding="utf-8")
    assert main(tmp_path) == expected
    assert f"PASS {1-expected} FAIL {expected}" in capsys.readouterr().out
    source.write_text("one\ntwo\nsample score 0.2759\nfour\nfive\nsix\n", encoding="utf-8")
    assert main(tmp_path) == 1
