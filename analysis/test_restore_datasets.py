"""Offline unit tests for analysis/restore_datasets.py verification and guardrails."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import urllib.error
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest

from analysis.restore_datasets import (
    _bounded_range_checked,
    _verify_existing_prefix_member,
    stream_hashes_and_gzip_jsonl_check,
)


class _FakeResponse:
    def __init__(self, status: int, body: bytes, content_range: str) -> None:
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Range": content_range}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_bounded_range_checked_validates_status_content_range_and_length() -> None:
    payload = b"abcdefghij"
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(206, payload, "bytes 0-9/100"),
    ):
        assert _bounded_range_checked("https://example.org/file", 0, 9, retries=1) == payload

    # Reject HTTP 200 instead of 206
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(200, payload, "bytes 0-9/100"),
    ):
        with pytest.raises(RuntimeError, match="Expected HTTP 206"):
            _bounded_range_checked("https://example.org/file", 0, 9, retries=1)

    # Reject mismatched Content-Range offset
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(206, payload, "bytes 5-14/100"),
    ):
        with pytest.raises(RuntimeError, match="Unexpected Content-Range"):
            _bounded_range_checked("https://example.org/file", 0, 9, retries=1)

    # Reject truncated response body
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(206, b"short", "bytes 0-9/100"),
    ):
        with pytest.raises(RuntimeError, match="Truncated HTTP Range response"):
            _bounded_range_checked("https://example.org/file", 0, 9, retries=1)


def test_stream_hashes_and_manifest_verification(tmp_path: Path) -> None:
    gz_path = tmp_path / "2025-07-07.json.gz"
    lines = [json.dumps({"ts": "2025-07-07T00:00:00Z", "session": f"s{i}"}) for i in range(3)]
    raw_bytes = ("\n".join(lines) + "\n").encode("utf-8")

    with gzip.open(gz_path, "wb") as fh:
        fh.write(raw_bytes)

    disk_bytes = gz_path.read_bytes()
    expected_crc = zlib.crc32(disk_bytes)
    expected_sha = hashlib.sha256(disk_bytes).hexdigest()

    info = stream_hashes_and_gzip_jsonl_check(gz_path)
    assert info["compressed_bytes"] == len(disk_bytes)
    assert info["uncompressed_bytes"] == len(raw_bytes)
    assert info["crc32"] == expected_crc
    assert info["sha256"] == expected_sha
    assert info["jsonl_lines"] == 3
    assert info["gzip_stream_ok"] is True

    verified = _verify_existing_prefix_member(
        gz_path,
        {"zip_crc32": expected_crc, "sha256": expected_sha, "events": 3},
    )
    assert verified is not None
    assert verified["manifest_match"] is True

    # Reject corrupted checksum
    with pytest.raises(ValueError, match="failed manifest verification"):
        _verify_existing_prefix_member(
            gz_path,
            {"zip_crc32": expected_crc ^ 1, "sha256": expected_sha, "events": 3},
        )
