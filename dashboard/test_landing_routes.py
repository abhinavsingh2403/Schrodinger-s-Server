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
    handler.end_headers = lambda: None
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
