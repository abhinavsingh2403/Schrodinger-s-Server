"""Check the production server retains threaded handling with the configured backlog."""
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from gatekeeper import decision_api as api


def test_listen_backlog(tmp_path):
    assert api.GatekeeperHTTPServer.request_queue_size == api.LISTEN_BACKLOG
    assert api.GatekeeperHTTPServer.daemon_threads == ThreadingHTTPServer.daemon_threads
    with patch.object(api.GatekeeperHTTPServer, "serve_forever") as serve:
        api.run_server(port=0, db_path=tmp_path / "queue.db")
    serve.assert_called_once()
