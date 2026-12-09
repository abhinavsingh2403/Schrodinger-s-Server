"""Check local-only binds and the explicit container override."""
from inspect import signature

from gatekeeper.decision_api import build_parser, run_server
from router.sticky_router import StickyRouter


def test_local_binds_and_container_override():
    assert signature(run_server).parameters["host"].default == "127.0.0.1"
    assert signature(StickyRouter).parameters["listen_host"].default == "127.0.0.1"
    parser = build_parser()
    assert parser.parse_args([]).host == "127.0.0.1"
    assert parser.parse_args(["--host", "0.0.0.0"]).host == "0.0.0.0"
