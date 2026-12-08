"""Check what the operator sees at dashboard startup."""
from dashboard.app import warn_if_unsalted


def test_masking_warning(monkeypatch, capsys):
    monkeypatch.delenv("DASHBOARD_MASKING_SALT", raising=False)
    warn_if_unsalted()
    assert capsys.readouterr().err.strip() == (
        "Visitor masks are unsalted hashes; set DASHBOARD_MASKING_SALT for any demo that shows visitor ids."
    )
    monkeypatch.setenv("DASHBOARD_MASKING_SALT", "test")
    warn_if_unsalted()
    assert capsys.readouterr().err == ""
