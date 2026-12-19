"""Keep recurring API reads bounded and make truncated session history visible."""
from pathlib import Path

TEMPLATES = Path(__file__).parent / "templates"


def test_newest_sessions_lead_both_views_without_reversing_decisions():
    live = (TEMPLATES / "live.html").read_text(encoding="utf-8")
    shell = (TEMPLATES / "page_shell.html").read_text(encoding="utf-8")
    assert "data.sessions.reverse()" in live
    assert "body.insertBefore(row, body.children[position]" in live
    assert "sessions = sData.sessions.slice().reverse()" in shell
    assert "follow.checked = !urlParamId" in shell
    assert "pinReplay(); loadTimeline(s.session_id)" in shell
    assert "setTimeout(refreshSessions, delay)" in shell
    assert "newest = follow.checked && matchingSessions()[0]" in shell


def test_refresh_preserves_charts_and_pinned_sessions():
    live = (TEMPLATES / "live.html").read_text(encoding="utf-8")
    shell = (TEMPLATES / "page_shell.html").read_text(encoding="utf-8")
    assert "if(nextCharts !== chartSnapshot)" in live
    assert "el('status-cowrie').textContent = 'Health unknown'" in live
    assert "sessions.find(s => s.session_id === activeSessionId)" in shell
    assert "pendingRefresh && !isPlaying" in shell
    assert "revealActivePage()" in (TEMPLATES / "observatory.html").read_text(encoding="utf-8")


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
