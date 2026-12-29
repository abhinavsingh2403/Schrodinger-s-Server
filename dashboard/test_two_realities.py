"""Tests for the Two Realities static asset handler, modular JS isolation, and /deception wiring."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import pytest

from dashboard.app import DashboardServer, PAGE_TITLES, make_dashboard_handler

STATIC_ROOT = Path(__file__).resolve().parent / "static" / "two-realities"
JS_MODULES = [
    "mission-routing.js",
    "scene.js",
    "session-replay.js",
    "server-model.js",
    "comparison.js",
    "effects.js",
    "replay.js",
]


def _render(path: str):
    cls = make_dashboard_handler(DashboardServer())
    handler = object.__new__(cls)
    handler.path = path
    handler.wfile = BytesIO()
    status, headers = [], {}
    handler.send_response = status.append
    handler.send_header = headers.__setitem__
    handler.request_version = "HTTP/1.1"
    handler._headers_buffer = []
    handler.flush_headers = lambda: None
    handler.do_GET()
    return status[0], headers, handler.wfile.getvalue()


@pytest.mark.parametrize("rel_path,expected_mime", [
    ("two-realities.css", "text/css"),
    ("mission-routing.js", "text/javascript"),
    ("mission-routing.css", "text/css"),
    ("scene.js", "text/javascript"),
    ("session-replay.js", "text/javascript"),
    ("server-model.js", "text/javascript"),
    ("comparison.js", "text/javascript"),
    ("effects.js", "text/javascript"),
    ("replay.js", "text/javascript"),
    ("assets/three.esm.min.js", "text/javascript"),
    ("assets/three-LICENSE.txt", "text/plain"),
])
def test_two_realities_assets_served_safely(rel_path, expected_mime):
    status, headers, body = _render(f"/static/two-realities/{rel_path}")
    assert status == 200
    assert headers["Content-Type"].startswith(expected_mime)
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert len(body) > 0


@pytest.mark.parametrize("bad_path", [
    "/static/two-realities/",
    "/static/two-realities/../app.py",
    "/static/two-realities/../../config/policy.yaml",
    "/static/two-realities/%2e%2e/app.py",
    "/static/two-realities/missing.js",
])
def test_two_realities_blocks_traversal_and_missing_files(bad_path):
    status, _, _ = _render(bad_path)
    assert status == 404


def test_two_realities_modules_have_no_cdns_or_unsafe_dom_writes():
    for name in JS_MODULES:
        src = (STATIC_ROOT / name).read_text(encoding="utf-8")
        for forbidden in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "https://", "http://", "unpkg.com", "cdnjs"):
            assert forbidden not in src, f"Disallowed pattern {forbidden} in {name}"


@pytest.mark.parametrize("name", JS_MODULES)
def test_two_realities_module_syntax(name):
    if not shutil.which("node"):
        pytest.skip("node unavailable")
    res = subprocess.run(["node", "--check", str(STATIC_ROOT / name)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_deception_page_wires_two_realities_and_preserves_other_sections():
    status, _, body = _render("/deception")
    html = body.decode("utf-8")
    assert status == 200
    assert "Two Realities" in html
    assert "/static/two-realities/scene.js" in html
    assert "/static/two-realities/two-realities.css" in html
    assert "Explore the SSH connection" in html
    assert "Which rules fired?" in html
    assert "Same Server, Two Personalities: T1 Lite vs T2 Hardened" in html
    assert "Recorded demonstration evidence" in html
    assert html.index("Which rules fired?") < html.index("Two Realities")
    assert html.index("Two Realities") < html.index("Same Server, Two Personalities: T1 Lite vs T2 Hardened")
    assert html.index("Same Server, Two Personalities: T1 Lite vs T2 Hardened") < html.index("Recorded demonstration evidence")
    assert 'id="vanta-fog-bg"' in html


def test_unrelated_routes_remain_isolated_from_two_realities():
    for route in ("/", "/mission", "/ml", *(p for p in PAGE_TITLES if p != "/deception")):
        status, _, body = _render(route)
        assert status == 200
        # Other shells should not eagerly inject the stylesheet tag outside initDeception
        assert '<link id="two-realities-css"' not in body.decode("utf-8")


def test_decorative_rendering_yields_to_scroll():
    _, _, body = _render("/deception")
    html = body.decode("utf-8")
    assert "480 / Math.max(innerWidth, innerHeight, 1)" in html
    assert "setTimeout(scheduleFog, 160)" in html
    assert "if (document.hidden) return" in html
    assert "navTimer" not in html
    _, _, scene = _render("/static/two-realities/scene.js")
    assert b"now < scrollUntil && !needsRender" in scene
    assert b"removeEventListener('scroll', pauseDuringScroll)" in scene
