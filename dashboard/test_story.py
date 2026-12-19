"""Comprehensive tests for the 5-page dashboard visual storytelling, contract and claims."""
import re
from io import BytesIO
from pathlib import Path
import pytest
from dashboard.app import DashboardServer, make_dashboard_handler, PRIMARY, SECONDARY

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = ROOT / "dashboard" / "templates"
TARGET_TEMPLATES = ["live.html", "page_shell.html", "index.html", "observatory.html"]

PRIMARY_ROUTES = ["/", "/mission", "/session", "/visitors", "/deception", "/ml"]
FOOTER_ROUTES = ["/evidence", "/cost", "/replay", "/detector", "/lab", "/research"]

FORBIDDEN_PHRASES = [
    "ML works",
    "cost savings",
    "saves money",
    "reduces load",
    "blocks attacks",
    "filters attacks",
    "real attackers",
    "safety PASS",
    "₹",
    "rupee",
    "better than",
]

EXTERNAL_URL_PATTERNS = [
    "cdn.tailwindcss.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "unpkg.com",
    "cdnjs.cloudflare.com",
]


def render_route(path: str) -> tuple[int, str]:
    cls = make_dashboard_handler(DashboardServer())
    req = object.__new__(cls)
    req.path = path
    req.wfile = BytesIO()
    status_codes = []
    req.send_response = status_codes.append
    req.send_header = lambda *_: None
    req.end_headers = lambda: None
    req.do_GET()
    return status_codes[0], req.wfile.getvalue().decode("utf-8")


@pytest.mark.parametrize("route", PRIMARY_ROUTES)
def test_primary_routes_render_200_with_six_nav_items(route: str):
    code, html = render_route(route)
    assert code == 200
    assert 'id="banner"' in html
    assert "<nav" in html
    assert "<footer" in html

    # Exactly 6 items in primary navigation
    nav_match = re.search(r'<nav class="topnav"[^>]*>(.*?)</nav>', html, re.S)
    assert nav_match is not None, f"Top navigation missing in {route}"
    nav_html = nav_match.group(1)
    links = re.findall(r'<a href="([^"]+)"', nav_html)
    assert len(links) == 6, f"Expected exactly 6 primary nav links, found {len(links)}: {links}"
    assert links == list(PRIMARY)


@pytest.mark.parametrize("route", PRIMARY_ROUTES)
def test_footer_evidence_and_proof_navigation(route: str):
    code, html = render_route(route)
    assert code == 200
    footer_match = re.search(r'<footer[^>]*>.*?<nav aria-label="Evidence &amp; Proof">(.*?)</nav>', html, re.S)
    assert footer_match is not None, f"Evidence & Proof footer missing in {route}"
    footer_links = re.findall(r'href="([^"]+)"', footer_match.group(1))
    assert footer_links == list(SECONDARY)


def test_no_forbidden_phrases_or_external_urls():
    for name in TARGET_TEMPLATES:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        for phrase in FORBIDDEN_PHRASES:
            assert phrase.lower() not in content.lower(), f"Forbidden phrase '{phrase}' in {name}"
        for url in EXTERNAL_URL_PATTERNS:
            assert url not in content, f"External url '{url}' in {name}"


def test_no_inner_html_or_dom_injection():
    for name in TARGET_TEMPLATES:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        for disallowed in [".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write"]:
            assert disallowed not in content, f"Disallowed DOM method '{disallowed}' in {name}"


def test_no_code_slop_or_todo():
    for name in TARGET_TEMPLATES:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        for slop in ["TODO", "FIXME", "console.log", "lorem ipsum"]:
            assert slop.lower() not in content.lower(), f"Code slop token '{slop}' in {name}"


def test_accessibility_aria_labels_and_text_alternatives():
    for name in ["live.html", "page_shell.html"]:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "aria-label" in content
        assert "role=" in content
        # Check text alternatives for visualizations
        if name == "live.html":
            assert "galaxy-alt-list" in content
            assert "Illustration" in content
            assert "Replay of recorded decisions" in content


def test_motion_and_print_modes():
    for name in ["live.html", "page_shell.html"]:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "prefers-reduced-motion" in content
        assert "@media print" in content
        assert "presentation-mode" in content
        assert "initPresentationMode" in content


def test_keyboard_controls_implemented():
    for name in ["live.html", "page_shell.html"]:
        content = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "keydown" in content
        assert "ArrowRight" in content
        assert "ArrowLeft" in content
        assert "Escape" in content


def test_named_constants_and_caps():
    live_content = (TEMPLATES_DIR / "live.html").read_text(encoding="utf-8")
    assert "const MAX_GALAXY_PARTICLES = 50;" in live_content
    assert "const TIME_BUCKET_MINUTES = 60;" in live_content
    assert "const TOUR_STEPS = 5;" in live_content
    assert "const MAX_RECENT_SESSIONS = 50;" in live_content

    shell_content = (TEMPLATES_DIR / "page_shell.html").read_text(encoding="utf-8")
    assert "const MAX_GRAPH_NODES = 30;" in shell_content


def test_story_sentences_exist_in_templates():
    story_file = ROOT / "docs" / "FRONTEND_STORY.md"
    assert story_file.exists(), "docs/FRONTEND_STORY.md must exist"
    story_text = story_file.read_text(encoding="utf-8")

    all_templates = "\n".join((TEMPLATES_DIR / name).read_text(encoding="utf-8") for name in TARGET_TEMPLATES)

    # Core conceptual takeaway sentences
    takeaways = [
        "A cheap gatekeeper decides from initial events which sessions receive higher-fidelity deception.",
        "Individual session progression reveals the exact moment and mechanism of tier escalation.",
        "Visitor memory tracks past interactions across sessions while Docker bridge limitations merge lab identities.",
        "In-process session adaptation switches personas dynamically between T1 Lite and T2 Hardened.",
    ]
    assert ' + overallVerdict' in all_templates
    assert 'Rigorous empirical evaluation against null controls showed' not in all_templates
    for s in takeaways:
        assert s in all_templates, f"Takeaway sentence missing from templates: {s}"


def test_all_new_css_classes_referenced():
    live_content = (TEMPLATES_DIR / "live.html").read_text(encoding="utf-8")
    new_live_classes = [
        "tour-box", "tour-header", "tour-stepper", "tour-step-btn", "tour-caption",
        "tour-actions", "pipeline-card", "pipeline-svg", "galaxy-card", "galaxy-canvas",
        "galaxy-legend", "galaxy-alt-list", "latency-strip", "checklist-grid", "check-item",
        "sparkline-box", "sparkline-svg", "funnel-container", "funnel-row", "funnel-label",
        "funnel-bar-track", "funnel-bar-t1", "funnel-bar-t2", "takeaway-banner", "presentation-mode",
    ]
    for c in new_live_classes:
        assert c in live_content, f"New CSS class '{c}' not referenced in live.html"

    shell_content = (TEMPLATES_DIR / "page_shell.html").read_text(encoding="utf-8")
    new_shell_classes = [
        "scrubber-card", "scrubber-track-horiz", "scrubber-track-line", "scrubber-stage-node",
        "scrubber-node-dot", "escalation-moment-badge", "highlight-300ms", "takeaway-banner",
        "presentation-mode", "context-inspector-panel", "chart-bar",
    ]
    for c in new_shell_classes:
        assert c in shell_content, f"New CSS class '{c}' not referenced in page_shell.html"


@pytest.mark.parametrize("name", TARGET_TEMPLATES)
def test_static_research_claims_and_tier_colors(name):
    html = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
    for term in ("validated", "saves", "cost saving", "reduces load", "blocks attacks",
                 "real attackers", "safety pass", "rupee", "attacker", "guarantee"):
        assert term not in html.lower()
    assert not re.search(r"(?i)(?:--t3-|\.T3\s*\{[^}]*color)", html)
    content = re.sub(r"<style\b[^>]*>.*?</style>", "", html, flags=re.S | re.I)
    assert not re.search(r"(?<![\d.])(?:0\.10|10%)(?![\d.])", content)

def test_populated_transition_uses_recorded_stage_and_decision_label():
    live = (TEMPLATES_DIR / "live.html").read_text(encoding="utf-8")
    shell = (TEMPLATES_DIR / "page_shell.html").read_text(encoding="utf-8")
    assert "stages.indexOf(transition.stage)" in live and "p.x >= p.switchX" in live
    assert "demoLabel: d.demo_label" in shell and "if (escalationEvent.demoLabel)" in shell
    assert "tr.profile === 'LAB_DEMO'" in live
    assert "Harness exit codes" in shell

def test_focus_replay_and_embedded_expand():
    live = (TEMPLATES_DIR / "live.html").read_text(encoding="utf-8")
    shell = (TEMPLATES_DIR / "page_shell.html").read_text(encoding="utf-8")
    assert 'id="flight-compare" type="checkbox"' in live
    assert "fraction<1 ? turn" in live and "p.x >= p.switchX" in live
    assert "No switch recorded" in live
    assert "figureView.showModal()" in shell and "marker.replaceWith(panel)" in shell
    assert "document.fullscreenEnabled" not in shell

def test_dashboard_labels_profile_per_decision_and_handles_missing_values():
    html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    assert "if (d.policy_profile === 'LAB_DEMO') tdTier.append(' LAB_DEMO_NOT_ML')" in html
    assert "Number.isFinite(d.latency_ms)" in html and "Number.isFinite(d.score)" in html
    assert "d.tier || 'T1'" not in html

def test_missing_median_and_fraction_are_unavailable():
    live = (TEMPLATES_DIR / "live.html").read_text(encoding="utf-8")
    assert "Number.isFinite(k.median_compute_ms)" in live
    assert "Number.isFinite(k.escalation_fraction)" in live
    assert "k.mean_latency_ms" not in live and ": '0.0%'" not in live

def test_source_badges_wrap_inside_the_card():
    shell = (TEMPLATES_DIR / "page_shell.html").read_text(encoding="utf-8")
    rule = re.search(r"\.badge\.mono \{([^}]+)", shell)[1]
    assert "overflow-wrap: anywhere" in rule and "max-width:" in rule


@pytest.mark.parametrize("route", PRIMARY_ROUTES + FOOTER_ROUTES)
def test_dashboard_uses_local_scene_and_jump_menu(route):
    status, html = render_route(route)
    assert status == 200
    frame = re.search(r"--scene:url\('/landing/(assets/seq/[0-9]{4}\.webp)'\)", html)
    assert frame and (ROOT / "landing" / frame[1]).is_file()
    assert html.count("dialog.showModal()") == 1
    assert 'id="btn-presentation-mode"' in html


def test_trace_links_to_masked_session_and_handles_missing_rows():
    _, html = render_route("/")
    assert "encodeURIComponent(pickSession.value)" in html
    assert "updateTrace([])" in html
    assert "LAB_DEMO_NOT_ML" in html
    assert "pickSession.disabled = !traces.size" in html
    assert 'id="trace-prev"' in html and 'id="trace-title"' in html
    assert "back.disabled = !index" in html
    assert "row.latency_ms.toFixed(2)" in html


def test_report_reader_preserves_source_and_uses_text_nodes():
    _, html = render_route("/replay")
    assert "reportView(body.data.text)" in html
    assert "el('pre',text)" in html
    assert "el(header ? 'th' : 'td',value)" in html


def test_replay_and_stage_breakdown_use_observed_decisions():
    _, html = render_route("/mission")
    assert "t2[d.stage]" in html and "t1[d.stage]" in html
    assert "t2Total / sumTiers" not in html
    assert "devicePixelRatio" in html and "flight-replay" in html
    assert 'id="activity-empty" hidden' in html
    assert 'Number.isFinite(d.latency_ms)' in html


def test_decision_replay_guards_session_switches():
    _, html = render_route("/session")
    assert "if (request !== loadNumber) return" in html
    assert "setScrubberIndex(escalationEvent ? escalationEvent.idx : 0)" in html
    assert "Inspect score, rule and timestamp" in html
    assert "bindMark(whisker,cpuDetail,tip)" in html
    assert "bindMark(circle,readout,tipText)" in html


def test_deception_tree_preserves_repeated_decisions_and_raw_evidence():
    status, html = render_route('/deception')
    assert status == 200
    tree = html.split('function demoTree(', 1)[1].split('async function initDeception', 1)[0]
    assert 'leaves:decisions.map(' in tree
    assert "decisions[i-1]?.tier==='T1'" in tree
    assert 'leaves:visitors.map(' in tree and 'leaves:scenes.map(' in tree
    assert 'raw.ontoggle' in tree and 'renderJsonTree(check.body.data)' in tree
    assert 'makeBadgeRow(check.body)' in tree
    assert "'/evidence?id='+check.id" in tree
    assert 'items.find(item=>item.id===requested)' in html
