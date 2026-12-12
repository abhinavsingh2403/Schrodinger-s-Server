"""Keep recurring API reads bounded and make truncated session history visible."""
from pathlib import Path

TEMPLATES = Path(__file__).parent / "templates"


def test_polling_pauses_and_backs_off():
    for template in ("index.html", "live.html"):
        source = (TEMPLATES / template).read_text(encoding="utf-8")
        refresh = source.split("async function refresh()", 1)[1].split("// Presentation Mode", 1)[0]
        assert "document.hidden" in refresh
        assert "await " in refresh
        assert "Math.min(60000" in refresh
        assert "setTimeout(refresh," in refresh
        assert "setInterval(syncWithApi" not in source


def test_session_window_disclosed():
    live = (TEMPLATES / "live.html").read_text(encoding="utf-8")
    shell = (TEMPLATES / "page_shell.html").read_text(encoding="utf-8")
    assert "latest ${data.recent_decision_limit} decisions" in live
    assert shell.count("latest ${sData.recent_decision_limit} decisions") >= 2
