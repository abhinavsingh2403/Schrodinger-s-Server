"""Check the hosted story and its boundaries without opening a socket."""
from io import BytesIO
import re

from dashboard.app import DashboardServer, PAGE_TITLES, make_dashboard_handler


def request(path, tmp_path):
    cls = make_dashboard_handler(DashboardServer(db_path=tmp_path / "empty.db"))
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


def test_story_round_trip(tmp_path):
    status, headers, _ = request("/landing", tmp_path)
    assert status == 302 and headers["Location"] == "/landing/"
    status, headers, body = request("/landing/", tmp_path)
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert body.count(b'href="/"') == 2
    assert b'127.0.0.1:8080' not in body
    for page in ("/", "/mission", "/research", *PAGE_TITLES):
        assert b'href="/landing/"' in request(page, tmp_path)[2]


def test_story_assets(tmp_path):
    html = request("/landing/", tmp_path)[2].decode()
    files = re.findall(r'(?:src|href)="([^"]+\.(?:css|js))"', html)
    assert "assets/scene.bundle.js" in files
    for name in files + ["assets/manrope.woff2"]:
        status, headers, body = request("/landing/" + name, tmp_path)
        assert status == 200 and len(body) == int(headers["Content-Length"]) > 0
        expected = {"css": "text/css", "js": "text/javascript", "woff2": "font/woff2"}
        assert headers["Content-Type"].startswith(expected[name.split(".")[-1]])


def test_story_is_not_a_file_server(tmp_path):
    for path in ("../README.md", "%2e%2e/dashboard/app.py", "test_landing.py",
                 "src/scene.js", "assets/../../config/policy.yaml", "assets/other.js"):
        assert request("/landing/" + path, tmp_path)[0] == 404


def test_browser_disconnect_closes_only_that_request(tmp_path):
    cls = make_dashboard_handler(DashboardServer(db_path=tmp_path / "empty.db"))
    handler = object.__new__(cls)

    def cancelled():
        raise ConnectionAbortedError()

    handler.handle_one_request = cancelled
    handler.handle()
    assert handler.close_connection
    assert request("/landing/", tmp_path)[0] == 200


def test_webp_cache_and_strict_frame_names(tmp_path, monkeypatch):
    from dashboard import app

    root = tmp_path / "story"
    monkeypatch.setattr(app, "_STORY_ROOT", root)
    for folder in ("seq", "seq-m"):
        directory = root / "assets" / folder
        directory.mkdir(parents=True)
        for name in ("0001.webp", "001.webp", "00001.webp", "0001.jpg", "0001.webp.bak"):
            (directory / name).write_bytes(b"fixture")
        status, headers, body = request(f"/landing/assets/{folder}/0001.webp", tmp_path)
        assert status == 200 and body == b"fixture"
        assert headers["Content-Type"] == "image/webp"
        assert headers["Cache-Control"] == "public, max-age=3600"
        assert headers["X-Content-Type-Options"] == "nosniff"

    for name in ("001.webp", "00001.webp", "0001.jpg", "0001.webp.bak", "0002.webp",
                 "../seq/0001.webp", "%2e%2e/seq/0001.webp", "..%2Fseq%2F0001.webp",
                 "0001.webp;extra", "0001.webp/../0001.webp", "0001%2ewebp"):
        status, headers, _ = request("/landing/assets/seq/" + name, tmp_path)
        assert status == 404, name
        assert headers["Cache-Control"] == "no-store"


def test_non_frame_routes_are_not_cached(tmp_path):
    for path in ("/", "/landing/", "/landing/main.js", "/landing/assets/gsap.min.js",
                 "/landing/style.css", "/api/sessions"):
        status, headers, _ = request(path, tmp_path)
        assert status == 200
        assert headers["Cache-Control"] == "no-store"


def test_dashboard_artwork_and_explore_routes(tmp_path):
    html = request("/", tmp_path)[2].decode()
    cards = html.split('<div class="overview-links">')[1].split("</div>")[0]
    assert re.findall(r'href="([^"]+)"', cards) == ["/mission", "/session", "/visitors", "/deception"]
    for name in ("server", "mission", "session", "visitors", "deception"):
        url = f"/landing/assets/dashboard/{name}.webp"
        assert url in html
        status, headers, body = request(url, tmp_path)
        assert status == 200 and headers["Content-Type"] == "image/webp"
        assert body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    assert request("/landing/assets/dashboard/other.webp", tmp_path)[0] == 404
