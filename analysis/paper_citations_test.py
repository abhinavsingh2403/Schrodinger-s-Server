"""Exercise evidence ranges, numeric equivalence and missing evidence."""
from analysis.paper_citations import failures


def test_citations(tmp_path):
    (tmp_path / "a").write_text("10.00\nINVALID")
    assert not list(failures(tmp_path, "10% INVALID. [source: a:1-2]"))
    for claim in ("11 [source: a:1]", "PASS [source: a:2]", "3 alone", "Claim [source: a:3]", "Claim [source: absent:1]"):
        assert list(failures(tmp_path, claim))
